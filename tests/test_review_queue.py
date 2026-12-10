import unittest

import _helpers
from _helpers import BASE_POLICY, req

from policy_engine import (
    InvalidStateError, NotEscalatedError, Policy, PolicyEngine, PolicyValidationError,
    ProposalNotFoundError, ReviewNotFoundError, ReviewQueue, TaskContract, TaskResult,
    evaluate_contract,
)


class Base(unittest.TestCase):
    def setUp(self):
        self.policy = Policy.from_dict(BASE_POLICY)
        self.engine = PolicyEngine(self.policy)
        self.queue = ReviewQueue()

    def escalated(self, action="mystery.action", **params):
        c = TaskContract(**req(action, params))
        return c, evaluate_contract(self.engine, c)

    def queued(self, action="mystery.action"):
        c, r = self.escalated(action)
        return self.queue.submit(c, r)


class SubmitTests(Base):
    def test_accepts_escalated_task(self):
        item = self.queued()
        self.assertEqual(item.status, "pending")
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(self.queue.get(item.review_id), item)

    def test_rejects_allowed_task(self):
        c = TaskContract(**req("file.read"))
        r = evaluate_contract(self.engine, c)
        with self.assertRaises(NotEscalatedError):
            self.queue.submit(c, r)
        self.assertEqual(len(self.queue), 0)

    def test_rejects_denied_task(self):
        c = TaskContract(**req("file.read", {"path": "/secrets/x"}))
        with self.assertRaises(NotEscalatedError):
            self.queue.submit(c, evaluate_contract(self.engine, c))

    def test_accepts_rule_based_escalation(self):
        c = TaskContract(**req("payment.send", {"amount": 999}))
        self.queue.submit(c, evaluate_contract(self.engine, c))
        self.assertEqual(len(self.queue), 1)

    def test_rejects_mismatched_ids(self):
        c, _ = self.escalated()
        _, other = self.escalated()
        with self.assertRaises(Exception):
            self.queue.submit(c, other)

    def test_rejects_duplicate_task(self):
        c, r = self.escalated()
        self.queue.submit(c, r)
        with self.assertRaises(Exception):
            self.queue.submit(c, r)

    def test_rejects_wrong_types(self):
        with self.assertRaises(TypeError):
            self.queue.submit({"requester": "a"}, None)

    def test_evaluate_and_submit_only_queues_escalations(self):
        for action, params in [("file.read", {}), ("file.read", {"path": "/secrets/a"}),
                               ("mystery", {}), ("payment.send", {"amount": 500})]:
            self.queue.evaluate_and_submit(self.engine, TaskContract(**req(action, params)))
        self.assertEqual(len(self.queue), 2)
        self.assertTrue(all(i.result.status == "review_required" for i in self.queue.list()))


class ListGetResolveTests(Base):
    def test_list_filters(self):
        a, b = self.queued("m1"), self.queued("m2")
        self.queue.resolve(a.review_id, "deny", "alice")
        self.assertEqual(len(self.queue.list()), 2)
        self.assertEqual([i.review_id for i in self.queue.list("pending")], [b.review_id])
        self.assertEqual([i.review_id for i in self.queue.list("resolved")], [a.review_id])
        with self.assertRaises(ValueError):
            self.queue.list("bogus")

    def test_get_unknown(self):
        with self.assertRaises(ReviewNotFoundError):
            self.queue.get("rev-9999")

    def test_resolve_records_decision_and_note(self):
        item = self.queued()
        self.queue.resolve(item.review_id, "allow", reviewer="alice", note="looks fine")
        got = self.queue.get(item.review_id)
        self.assertEqual((got.status, got.reviewer_decision, got.reviewer, got.note),
                         ("resolved", "allow", "alice", "looks fine"))
        self.assertIsNotNone(got.resolved_at)

    def test_resolve_validation(self):
        item = self.queued()
        with self.assertRaises(ValueError):
            self.queue.resolve(item.review_id, "escalate", "alice")
        with self.assertRaises(ValueError):
            self.queue.resolve(item.review_id, "maybe", "alice")
        with self.assertRaises(ValueError):
            self.queue.resolve(item.review_id, "allow", "")
        with self.assertRaises(ReviewNotFoundError):
            self.queue.resolve("nope", "allow", "alice")
        self.assertEqual(self.queue.get(item.review_id).status, "pending")

    def test_cannot_resolve_twice(self):
        item = self.queued()
        self.queue.resolve(item.review_id, "allow", "alice")
        with self.assertRaises(InvalidStateError):
            self.queue.resolve(item.review_id, "deny", "bob")
        self.assertEqual(self.queue.get(item.review_id).reviewer_decision, "allow")

    def test_resolving_does_not_change_original_result(self):
        item = self.queued()
        self.queue.resolve(item.review_id, "allow", "alice")
        self.assertEqual(item.result.status, "review_required")

    def test_to_dict(self):
        item = self.queued()
        d = item.to_dict()
        self.assertEqual(d["status"], "pending")
        self.assertEqual(d["result"]["status"], "review_required")


class ProposalLoopTests(Base):
    def resolved(self, decision="allow"):
        item = self.queued("calendar.invite")
        self.queue.resolve(item.review_id, decision, "alice", note="fine")
        return item

    def test_proposal_requires_resolved_review(self):
        item = self.queued()
        with self.assertRaises(InvalidStateError):
            self.queue.propose_rule(item.review_id, "new-rule")
        with self.assertRaises(ReviewNotFoundError):
            self.queue.propose_rule("rev-404", "new-rule")

    def test_default_proposal_follows_review(self):
        item = self.resolved("deny")
        p = self.queue.propose_rule(item.review_id, "deny-calendar")
        self.assertEqual(p.rule.effect, "deny")
        self.assertEqual(p.rule.match["action_type"], "calendar.invite")
        self.assertEqual(p.rule.match["requester"], "agent:t")
        self.assertEqual(p.status, "pending")
        self.assertEqual(p.review_id, item.review_id)
        self.assertEqual(p.proposed_by, "alice")
        self.assertEqual(p.rationale, "fine")

    def test_custom_match_and_effect(self):
        item = self.resolved("allow")
        p = self.queue.propose_rule(item.review_id, "esc-cal", effect="escalate",
                                    match={"action_type": "calendar.*"})
        self.assertEqual((p.rule.effect, p.rule.match), ("escalate", {"action_type": "calendar.*"}))

    def test_invalid_proposed_rule_rejected_and_not_stored(self):
        item = self.resolved()
        with self.assertRaises(PolicyValidationError):
            self.queue.propose_rule(item.review_id, "bad id!")
        with self.assertRaises(PolicyValidationError):
            self.queue.propose_rule(item.review_id, "ok-id", match={"bogus": 1})
        with self.assertRaises(PolicyValidationError):
            self.queue.propose_rule(item.review_id, "ok-id", effect="maybe")
        self.assertEqual(self.queue.list_proposals(), [])

    def test_proposing_does_not_mutate_active_policy(self):
        before = self.policy.to_dict()
        c, _ = self.escalated("calendar.invite")
        item = self.resolved()
        self.queue.propose_rule(item.review_id, "allow-calendar",
                                match={"action_type": "calendar.invite"})
        self.assertEqual(self.policy.to_dict(), before)
        self.assertEqual(self.engine.version, 3)
        self.assertEqual(self.engine.evaluate(c).decision, "escalate")

    def test_accepting_does_not_mutate_policy_either(self):
        before = self.policy.to_dict()
        p = self.queue.propose_rule(self.resolved().review_id, "allow-calendar")
        self.queue.accept_proposal(p.proposal_id, "bob")
        self.assertEqual(self.policy.to_dict(), before)
        self.assertEqual(self.engine.policy, self.policy)

    def test_proposals_stored_separately_from_policy_and_queue(self):
        item = self.resolved()
        p = self.queue.propose_rule(item.review_id, "allow-calendar")
        self.assertIsNone(self.policy.get_rule("allow-calendar"))
        self.assertEqual(self.queue.list_proposals(), [p])
        self.assertEqual(len(self.queue), 1)  # queue still holds only the review item

    def test_apply_requires_acceptance(self):
        p = self.queue.propose_rule(self.resolved().review_id, "allow-calendar")
        with self.assertRaises(InvalidStateError):
            self.queue.apply_proposal(p.proposal_id, self.policy)
        self.queue.reject_proposal(p.proposal_id, "bob")
        with self.assertRaises(InvalidStateError):
            self.queue.apply_proposal(p.proposal_id, self.policy)

    def test_explicit_apply_produces_new_version(self):
        item = self.resolved("allow")
        p = self.queue.propose_rule(item.review_id, "allow-calendar",
                                    match={"action_type": "calendar.invite"})
        self.queue.accept_proposal(p.proposal_id, "bob")
        new_policy = self.queue.apply_proposal(p.proposal_id, self.policy)
        self.assertEqual(new_policy.version, 4)
        self.assertIsNotNone(new_policy.get_rule("allow-calendar"))
        self.assertEqual(self.policy.version, 3)                      # old policy untouched
        self.assertIsNone(self.policy.get_rule("allow-calendar"))
        self.assertEqual(self.queue.get_proposal(p.proposal_id).status, "applied")
        self.assertEqual(self.queue.get_proposal(p.proposal_id).applied_policy_version, 4)
        d = PolicyEngine(new_policy).evaluate(req("calendar.invite"))
        self.assertEqual(d.decision, "allow")
        self.assertEqual(d.evidence.policy_version, 4)
        self.assertEqual(d.evidence.deciding_rule_ids, ("allow-calendar",))

    def test_cannot_apply_twice(self):
        p = self.queue.propose_rule(self.resolved().review_id, "allow-calendar")
        self.queue.accept_proposal(p.proposal_id, "bob")
        self.queue.apply_proposal(p.proposal_id, self.policy)
        with self.assertRaises(InvalidStateError):
            self.queue.apply_proposal(p.proposal_id, self.policy)

    def test_apply_with_conflicting_rule_id_fails_and_stays_accepted(self):
        p = self.queue.propose_rule(self.resolved().review_id, "r-allow-read")
        self.queue.accept_proposal(p.proposal_id, "bob")
        with self.assertRaises(PolicyValidationError):
            self.queue.apply_proposal(p.proposal_id, self.policy)
        self.assertEqual(self.queue.get_proposal(p.proposal_id).status, "accepted")

    def test_state_transitions_guarded(self):
        p = self.queue.propose_rule(self.resolved().review_id, "allow-calendar")
        self.queue.accept_proposal(p.proposal_id, "bob")
        with self.assertRaises(InvalidStateError):
            self.queue.accept_proposal(p.proposal_id, "bob")
        with self.assertRaises(InvalidStateError):
            self.queue.reject_proposal(p.proposal_id, "bob")
        with self.assertRaises(ProposalNotFoundError):
            self.queue.get_proposal("prop-9999")
        p2 = self.queue.propose_rule(self.queue.list("resolved")[0].review_id, "another")
        with self.assertRaises(ValueError):
            self.queue.accept_proposal(p2.proposal_id, "")

    def test_list_proposals_filter(self):
        item = self.resolved()
        p1 = self.queue.propose_rule(item.review_id, "r1")
        p2 = self.queue.propose_rule(item.review_id, "r2")
        self.queue.accept_proposal(p1.proposal_id, "bob")
        self.assertEqual(self.queue.list_proposals("accepted"), [p1])
        self.assertEqual(self.queue.list_proposals("pending"), [p2])

    def test_full_loop_stops_future_escalation(self):
        c = TaskContract(**req("calendar.invite"))
        self.assertEqual(self.queue.evaluate_and_submit(self.engine, c).status, "review_required")
        item = self.queue.list("pending")[0]
        self.queue.resolve(item.review_id, "allow", "alice")
        p = self.queue.propose_rule(item.review_id, "allow-cal", match={"action_type": "calendar.invite"})
        self.queue.accept_proposal(p.proposal_id, "bob")
        engine2 = PolicyEngine(self.queue.apply_proposal(p.proposal_id, self.policy))
        again = TaskContract(**req("calendar.invite"))
        self.assertEqual(self.queue.evaluate_and_submit(engine2, again).status, "authorized")
        self.assertEqual(len(self.queue), 1)

    def test_proposal_to_dict(self):
        p = self.queue.propose_rule(self.resolved().review_id, "allow-calendar")
        d = p.to_dict()
        self.assertEqual(d["rule"]["id"], "allow-calendar")
        self.assertEqual(d["status"], "pending")


if __name__ == "__main__":
    unittest.main()
