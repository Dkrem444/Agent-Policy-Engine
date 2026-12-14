import json
import unittest
from datetime import datetime, timedelta, timezone

from policy_engine import Policy, PolicyEngine, RuleProposal, TaskContract


class RuleProposalTests(unittest.TestCase):
    def setUp(self) -> None:
        policy = Policy.from_mapping(
            {"name": "review-policy", "version": "1.0", "rules": []}
        )
        task = TaskContract(
            task_id="task-review",
            action="read",
            action_details={"document": {"classification": "restricted"}},
        )
        self.result = task.evaluate(PolicyEngine(policy))

    def test_creates_proposal_with_reference_to_original_decision(self) -> None:
        proposal = RuleProposal.from_review_item(
            self.result,
            conditions={"document.classification": "restricted"},
            proposed_effect="deny",
            reason="Restricted documents require a human decision.",
        )

        self.assertEqual(proposal.original_decision, self.result.to_dict())
        self.assertEqual(proposal.conditions, {"document.classification": "restricted"})
        self.assertEqual(proposal.proposed_effect, "deny")

    def test_rejects_items_not_waiting_for_review(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "allow-policy",
                "version": "1.0",
                "rules": [
                    {
                        "id": "allow-read",
                        "outcome": "allow",
                        "when": {"action": "read"},
                    }
                ],
            }
        )
        allowed = TaskContract("task-allowed", "read", {}).evaluate(
            PolicyEngine(policy)
        )

        with self.assertRaises(ValueError):
            RuleProposal.from_review_item(
                allowed,
                conditions={"action": "read"},
                proposed_effect="allow",
                reason="Allow this action.",
            )

    def test_rejects_empty_conditions_and_invalid_effects(self) -> None:
        with self.assertRaises(ValueError):
            RuleProposal.from_review_item(
                self.result,
                conditions={},
                proposed_effect="deny",
                reason="A reason.",
            )

        with self.assertRaises(ValueError):
            RuleProposal.from_review_item(
                self.result,
                conditions={"action": "read"},
                proposed_effect="queue",  # type: ignore[arg-type]
                reason="A reason.",
            )


class RuleProposalReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = Policy.from_mapping(
            {
                "name": "review-policy",
                "version": "1.0",
                "rules": [
                    {
                        "id": "allow-read",
                        "outcome": "allow",
                        "when": {"action": "read", "user.role": "reader"},
                    }
                ],
            }
        )
        self.engine = PolicyEngine(self.policy)
        self.result = TaskContract(
            "task-guest", "read", {"user": {"role": "guest"}}
        ).evaluate(self.engine)
        self.proposal = RuleProposal.from_review_item(
            self.result,
            conditions={"user.role": "guest", "action": "read"},
            proposed_effect="deny",
            reason="Guests may not read.",
        )

    def test_new_proposal_is_pending_with_no_review(self) -> None:
        self.assertEqual(self.proposal.status, "pending")
        self.assertIsNone(self.proposal.reviewer)
        self.assertIsNone(self.proposal.review_reason)
        self.assertIsNone(self.proposal.reviewed_at)

    def test_approve_records_reviewer_reason_and_timestamp(self) -> None:
        before = datetime.now(timezone.utc)
        self.proposal.approve("  alice  ", "  Matches the access policy.  ")
        after = datetime.now(timezone.utc)

        self.assertEqual(self.proposal.status, "approved")
        self.assertEqual(self.proposal.reviewer, "alice")
        self.assertEqual(self.proposal.review_reason, "Matches the access policy.")
        reviewed_at = datetime.fromisoformat(self.proposal.reviewed_at)
        self.assertEqual(reviewed_at.utcoffset(), timedelta(0))
        self.assertTrue(before <= reviewed_at <= after)

    def test_reject_records_reviewer_reason_and_timestamp(self) -> None:
        self.proposal.reject("bob", "Too broad.")

        self.assertEqual(self.proposal.status, "rejected")
        self.assertEqual(self.proposal.reviewer, "bob")
        self.assertEqual(self.proposal.review_reason, "Too broad.")
        self.assertIsNotNone(datetime.fromisoformat(self.proposal.reviewed_at))

    def test_a_reviewed_proposal_cannot_be_reviewed_again(self) -> None:
        self.proposal.approve("alice", "Looks right.")
        recorded = self.proposal.to_dict()

        with self.assertRaisesRegex(ValueError, "already approved"):
            self.proposal.approve("carol", "Second look.")
        with self.assertRaisesRegex(ValueError, "already approved"):
            self.proposal.reject("carol", "Changed my mind.")

        self.assertEqual(self.proposal.to_dict(), recorded)

        other = RuleProposal.from_review_item(
            self.result,
            conditions={"user.role": "guest"},
            proposed_effect="deny",
            reason="Guests may not read.",
        )
        other.reject("bob", "No.")
        with self.assertRaisesRegex(ValueError, "already rejected"):
            other.approve("bob", "Actually yes.")

    def test_reviewer_and_reason_are_required(self) -> None:
        for reviewer, reason in [
            ("", "reason"),
            ("   ", "reason"),
            ("alice", ""),
            ("alice", "   "),
            (None, "reason"),
            ("alice", None),
        ]:
            for method in (self.proposal.approve, self.proposal.reject):
                with self.subTest(reviewer=reviewer, reason=reason, method=method.__name__):
                    with self.assertRaises(ValueError):
                        method(reviewer, reason)  # type: ignore[arg-type]

        # Failed reviews leave the proposal pending and reviewable.
        self.assertEqual(self.proposal.status, "pending")
        self.assertIsNone(self.proposal.reviewer)
        self.proposal.approve("alice", "Now with a reason.")
        self.assertEqual(self.proposal.status, "approved")

    def test_approval_does_not_change_the_active_policy_or_decisions(self) -> None:
        rules_before = self.policy.rules
        decision_before = self.engine.evaluate({"user": {"role": "guest"}, "action": "read"})

        self.proposal.approve("alice", "Looks right.")

        self.assertIs(self.engine.policy, self.policy)
        self.assertEqual(self.policy.rules, rules_before)
        self.assertEqual(len(self.policy.rules), 1)
        decision_after = self.engine.evaluate({"user": {"role": "guest"}, "action": "read"})
        self.assertEqual(decision_after, decision_before)
        self.assertEqual(decision_after.outcome, "escalate")
        self.assertEqual(decision_after.reason, "no_matching_rule")

    def test_to_dict_includes_review_outcome(self) -> None:
        pending = self.proposal.to_dict()
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["review"])
        for key in ("original_decision", "conditions", "proposed_effect", "reason"):
            self.assertIn(key, pending)

        self.proposal.reject("bob", "Too broad.")
        rejected = self.proposal.to_dict()
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(
            rejected["review"],
            {
                "reviewer": "bob",
                "reason": "Too broad.",
                "reviewed_at": self.proposal.reviewed_at,
            },
        )
        # The record is JSON-ready.
        self.assertEqual(json.loads(json.dumps(rejected)), rejected)

    def test_review_state_cannot_be_set_through_the_constructor(self) -> None:
        with self.assertRaises(TypeError):
            RuleProposal(  # type: ignore[call-arg]
                original_decision=self.result.to_dict(),
                conditions={"action": "read"},
                proposed_effect="deny",
                reason="reason",
                status="approved",
            )

    def test_to_policy_rule_returns_a_rule_only_after_approval(self) -> None:
        with self.assertRaisesRegex(ValueError, "approved"):
            self.proposal.to_policy_rule("deny-guests")
        self.proposal.reject("bob", "No.")
        with self.assertRaisesRegex(ValueError, "approved"):
            self.proposal.to_policy_rule("deny-guests")

    def test_to_policy_rule_is_a_loadable_rule_dict_and_applies_nothing(self) -> None:
        self.proposal.approve("alice", "Looks right.")

        with self.assertRaisesRegex(ValueError, "Rule ID"):
            self.proposal.to_policy_rule("  ")
        rule = self.proposal.to_policy_rule("deny-guests")

        self.assertEqual(
            rule,
            {
                "id": "deny-guests",
                "outcome": "deny",
                "reason": "Guests may not read.",
                "when": {"user.role": "guest", "action": "read"},
            },
        )
        # The active policy is untouched until a person builds a new policy.
        self.assertEqual(len(self.policy.rules), 1)
        updated = Policy.from_mapping(
            {"name": "review-policy", "version": "1.1", "rules": [rule]}
        )
        decision = PolicyEngine(updated).evaluate(
            {"user": {"role": "guest"}, "action": "read"}
        )
        self.assertEqual(decision.outcome, "deny")
        self.assertEqual(decision.matched_rule_ids, ("deny-guests",))
        # Changing the returned dict does not change the proposal.
        rule["when"]["extra"] = 1
        self.assertNotIn("extra", self.proposal.conditions)


if __name__ == "__main__":
    unittest.main()
