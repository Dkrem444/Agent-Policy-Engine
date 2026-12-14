import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from policy_engine import (
    Policy,
    PolicyEngine,
    PolicyValidationError,
    ReviewError,
    ReviewQueue,
    TaskContract,
)
from policy_engine.policy_update import bump_version, default_output_path

SAMPLE_POLICY = Path(__file__).resolve().parent.parent / "examples" / "sample-policy.json"

GUEST = {
    "user": {"role": "guest", "suspended": False},
    "document": {"classification": "public"},
    "action": "read",
}
RESTRICTED = {
    "user": {"role": "reader", "suspended": False},
    "document": {"classification": "restricted"},
    "action": "read",
}
GUEST_WHEN = {"user.role": "guest", "action": "read", "document.classification": "public"}


def utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0)
    return parsed


class WorkflowCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.policy_file = self.dir / "policy.json"
        self.policy_file.write_text(SAMPLE_POLICY.read_text(encoding="utf-8"), encoding="utf-8")
        self.original_policy_text = self.policy_file.read_text(encoding="utf-8")
        self.engine = PolicyEngine(Policy.from_json_file(self.policy_file))
        self.queue = ReviewQueue()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def enqueue(self, context, task_id="t1", with_context=True):
        action = context["action"]
        details = {k: v for k, v in context.items() if k != "action"}
        result = TaskContract(task_id, action, details).evaluate(self.engine)
        full_context = dict(details, task_id=task_id, action=action)
        return self.queue.add(
            result,
            context=full_context if with_context else None,
            policy_file=self.policy_file,
        )


class PersistenceTests(WorkflowCase):
    def test_in_memory_api_is_unchanged(self) -> None:
        item = self.enqueue(GUEST)
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(self.queue.tasks, (item.task,))
        self.assertEqual(item.item_id, "esc-1")

    def test_save_and_load_round_trip_keeps_everything(self) -> None:
        first = self.enqueue(GUEST, "t1")
        self.enqueue(RESTRICTED, "t2")
        self.queue.propose("esc-2", outcome="deny", reason="No.", proposed_by="pat")
        path = self.queue.save(self.dir / "review.json")

        loaded = ReviewQueue.load(path)
        self.assertEqual(loaded.to_dict(), self.queue.to_dict())
        self.assertEqual([i.item_id for i in loaded.items], ["esc-1", "esc-2"])
        restored = loaded.get("esc-1")
        self.assertEqual(restored.task, first.task)
        self.assertEqual(restored.task.evidence, first.task.evidence)
        self.assertEqual(restored.context["user"]["role"], "guest")
        self.assertEqual(restored.policy_file, str(self.policy_file))
        self.assertEqual(loaded.get("esc-2").pending_proposal.proposed_by, "pat")
        self.assertEqual(loaded.path, path)

    def test_ids_are_stable_and_never_reused(self) -> None:
        self.enqueue(GUEST)
        path = self.queue.save(self.dir / "review.json")
        loaded = ReviewQueue.load(path)
        item = loaded.add(self.queue.tasks[0], context=GUEST)
        self.assertEqual(item.item_id, "esc-2")
        loaded.save()
        self.assertEqual(ReviewQueue.load(path).get("esc-1").item_id, "esc-1")

    def test_load_missing_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            ReviewQueue.load(self.dir / "missing.json")
        queue = ReviewQueue.load(self.dir / "missing.json", missing_ok=True)
        self.assertEqual(len(queue), 0)
        self.assertFalse((self.dir / "missing.json").exists())

    def test_save_is_atomic_and_leaves_no_temp_files(self) -> None:
        self.enqueue(GUEST)
        path = self.queue.save(self.dir / "review.json")
        self.queue.save()
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["policy.json", "review.json"])
        self.assertEqual(json.loads(path.read_text())["format"], "policy-engine-review-queue")

    def test_save_without_a_path_is_an_error(self) -> None:
        with self.assertRaises(ReviewError):
            ReviewQueue().save()

    def test_bad_files_are_rejected(self) -> None:
        cases = {
            "not a queue": {"items": []},
            "wrong version": {"format": "policy-engine-review-queue", "format_version": 99, "items": []},
            "items not a list": {"format": "policy-engine-review-queue", "format_version": 1, "items": {}},
        }
        for label, data in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(ReviewError):
                    ReviewQueue.from_dict(data)
        self.enqueue(GUEST)
        data = self.queue.to_dict()
        data["items"].append(data["items"][0])
        with self.assertRaisesRegex(ReviewError, "duplicated"):
            ReviewQueue.from_dict(data)

    def test_context_is_copied(self) -> None:
        context = dict(GUEST)
        result = TaskContract("t1", "read", {"user": {"role": "guest"}}).evaluate(self.engine)
        item = self.queue.add(result, context=context)
        context["action"] = "delete"
        self.assertEqual(item.context["action"], "read")


class DecideTests(WorkflowCase):
    def test_decide_records_and_resolves_without_touching_policy(self) -> None:
        self.enqueue(GUEST)
        item = self.queue.decide("esc-1", "deny", reviewer=" dana ", reason=" Not now. ")
        self.assertEqual(item.status, "decided")
        self.assertEqual(item.resolution["decision"], "deny")
        self.assertEqual(item.resolution["reviewer"], "dana")
        self.assertEqual(item.resolution["reason"], "Not now.")
        utc(item.resolution["at"])
        self.assertEqual(self.policy_file.read_text(), self.original_policy_text)
        self.assertEqual(self.queue.pending(), ())

    def test_decide_errors(self) -> None:
        self.enqueue(GUEST)
        with self.assertRaisesRegex(ReviewError, "Unknown review item"):
            self.queue.decide("esc-9", "allow", reviewer="dana", reason="ok")
        with self.assertRaisesRegex(ReviewError, "allow' or 'deny"):
            self.queue.decide("esc-1", "escalate", reviewer="dana", reason="ok")
        for reviewer, reason in [("", "ok"), ("dana", "  ")]:
            with self.assertRaises(ReviewError):
                self.queue.decide("esc-1", "allow", reviewer=reviewer, reason=reason)
        self.queue.decide("esc-1", "allow", reviewer="dana", reason="ok")
        with self.assertRaisesRegex(ReviewError, "already decided"):
            self.queue.decide("esc-1", "deny", reviewer="dana", reason="again")

    def test_decide_is_blocked_while_a_proposal_is_pending(self) -> None:
        self.enqueue(GUEST)
        self.queue.propose("esc-1", outcome="allow", reason="r", conditions=GUEST_WHEN)
        with self.assertRaisesRegex(ReviewError, "pending rule proposal"):
            self.queue.decide("esc-1", "allow", reviewer="dana", reason="ok")


class RejectTests(WorkflowCase):
    def test_reject_without_proposal_dismisses_item(self) -> None:
        self.enqueue(GUEST)
        item = self.queue.reject("esc-1", reviewer="dana", reason="Duplicate request.")
        self.assertEqual(item.status, "dismissed")
        self.assertEqual(item.resolution["action"], "dismiss")
        utc(item.resolution["at"])
        with self.assertRaisesRegex(ReviewError, "already dismissed"):
            self.queue.reject("esc-1", reviewer="dana", reason="again")

    def test_reject_with_pending_proposal_rejects_it_and_keeps_item_pending(self) -> None:
        self.enqueue(GUEST)
        self.queue.propose("esc-1", outcome="allow", reason="r", conditions=GUEST_WHEN, proposed_by="pat")
        item = self.queue.reject("esc-1", reviewer="pat", reason="Withdrawn.")
        self.assertEqual(item.status, "pending")
        self.assertEqual(item.proposals[0].status, "rejected")
        self.assertEqual(item.proposals[0].reviewer, "pat")
        self.assertIsNone(item.pending_proposal)
        # The item can still be decided after the proposal was rejected.
        self.queue.decide("esc-1", "deny", reviewer="dana", reason="No.")


class AddRuleTests(WorkflowCase):
    def add_rule(self, item_id="esc-1", **kwargs):
        options = dict(
            policy_file=self.policy_file,
            reviewer="dana",
            reason="Guests may read public documents.",
            outcome="allow",
            conditions=GUEST_WHEN,
        )
        options.update(kwargs)
        return self.queue.add_rule(item_id, **options)

    def test_writes_new_versioned_policy_and_leaves_old_one_untouched(self) -> None:
        self.enqueue(GUEST)
        item = self.add_rule()
        out = self.dir / "policy.v1.1.json"
        self.assertTrue(out.exists())
        self.assertEqual(self.policy_file.read_text(), self.original_policy_text)

        new_policy = Policy.from_json_file(out)
        self.assertEqual(new_policy.version, "1.1")
        self.assertEqual(len(new_policy.rules), 4)
        # Nothing matched before, so the rule is appended after existing rules.
        self.assertEqual(new_policy.rules[-1].rule_id, "review-esc-1")
        self.assertEqual(item.resolution["position"], 3)

        self.assertEqual(item.status, "rule_added")
        self.assertEqual(item.resolution["new_decision"]["outcome"], "allow")
        self.assertEqual(item.resolution["new_decision"]["matched_rule_ids"], ["review-esc-1"])
        self.assertEqual(item.resolution["old_version"], "1.0")
        self.assertEqual(item.resolution["new_version"], "1.1")
        self.assertEqual(item.proposals[-1].status, "approved")
        self.assertEqual(item.proposals[-1].reviewer, "dana")

        # The engine on the old policy still escalates; the new one allows.
        self.assertEqual(self.engine.evaluate(item.context).outcome, "escalate")
        self.assertEqual(PolicyEngine(new_policy).evaluate(item.context).outcome, "allow")
        # Suspended guests are still denied by the earlier rule.
        suspended = dict(item.context, user={"role": "guest", "suspended": True})
        self.assertEqual(PolicyEngine(new_policy).evaluate(suspended).outcome, "deny")

    def test_default_position_is_before_the_rule_that_decided_the_request(self) -> None:
        self.enqueue(RESTRICTED)
        item = self.add_rule(
            outcome="deny",
            conditions={"user.role": "reader", "document.classification": "restricted"},
        )
        self.assertEqual(item.resolution["position"], 1)
        rules = Policy.from_json_file(self.dir / "policy.v1.1.json").rules
        self.assertEqual(
            [r.rule_id for r in rules],
            ["deny-suspended-users", "review-esc-1", "escalate-restricted-documents", "allow-readers-to-read"],
        )

    def test_default_conditions_are_the_checked_request_fields(self) -> None:
        self.enqueue(GUEST)
        item = self.add_rule(conditions=None)
        self.assertEqual(
            item.resolution["rule"]["when"],
            {"user.suspended": False, "document.classification": "public", "user.role": "guest", "action": "read"},
        )

    def test_position_override_and_out_path_and_rule_reason(self) -> None:
        self.enqueue(GUEST)
        out = self.dir / "custom" / "next.json"
        item = self.add_rule(position=0, out=out, rule_id="guest-read", rule_reason="guest_public_read", new_version="2.0")
        policy = Policy.from_json_file(out)
        self.assertEqual(policy.version, "2.0")
        self.assertEqual(policy.rules[0].rule_id, "guest-read")
        self.assertEqual(policy.rules[0].reason, "guest_public_read")
        self.assertEqual(item.resolution["new_decision"]["reason"], "guest_public_read")
        self.assertEqual(item.proposals[-1].review_reason, "Guests may read public documents.")

    def test_never_overwrites_without_explicit_permission(self) -> None:
        self.enqueue(GUEST)
        self.enqueue(GUEST, "t2")
        with self.assertRaisesRegex(ReviewError, "source policy"):
            self.add_rule(out=self.policy_file)
        self.assertEqual(self.policy_file.read_text(), self.original_policy_text)
        self.add_rule()
        with self.assertRaisesRegex(ReviewError, "already exists"):
            self.add_rule("esc-2", rule_id="other")
        self.assertEqual(self.queue.get("esc-2").status, "pending")
        # With explicit permission the source can be replaced.
        self.add_rule("esc-2", rule_id="other", out=self.policy_file, overwrite=True)
        self.assertEqual(Policy.from_json_file(self.policy_file).version, "1.1")

    def test_refuses_a_rule_that_would_not_decide_the_request(self) -> None:
        self.enqueue(RESTRICTED)
        # Appending after the escalate rule would never be reached for this request.
        with self.assertRaisesRegex(ReviewError, "would not decide this request"):
            self.add_rule(outcome="allow", conditions={"user.role": "reader"}, position=3)
        with self.assertRaisesRegex(ReviewError, "would not decide this request"):
            self.add_rule(outcome="allow", conditions={"user.role": "admin"})
        self.assertEqual(list(self.dir.iterdir()), [self.policy_file])
        self.assertEqual(self.queue.get("esc-1").status, "pending")
        self.assertEqual(self.queue.get("esc-1").proposals, [])

    def test_errors_leave_no_file_and_item_pending(self) -> None:
        self.enqueue(GUEST)
        bad_policy = self.dir / "bad.json"
        bad_policy.write_text('{"name": "sample-access-policy", "version": "1.0", "rules": [{"id": "x", "outcome": "allow", "when": {}}]}')
        other = self.dir / "other.json"
        other.write_text('{"name": "other", "version": "1.0", "rules": []}')
        cases = [
            ("empty when", dict(conditions={}), ValueError),
            ("bad policy", dict(policy_file=bad_policy), PolicyValidationError),
            ("missing policy", dict(policy_file=self.dir / "nope.json"), FileNotFoundError),
            ("other policy", dict(policy_file=other), ReviewError),
            ("no outcome", dict(outcome=None), ReviewError),
            ("bad position", dict(position=9), ValueError),
            ("same version", dict(new_version="1.0"), ValueError),
            ("duplicate id", dict(rule_id="deny-suspended-users"), ValueError),
            ("unbumpable", dict(new_version=None, policy_file=self._policy_with_version("2026-q4")), ValueError),
            ("empty reviewer", dict(reviewer=" "), ReviewError),
            ("unknown item", dict(item_id="esc-7"), ReviewError),
        ]
        before = sorted(p.name for p in self.dir.iterdir())
        for label, kwargs, error in cases:
            with self.subTest(case=label):
                with self.assertRaises(error):
                    self.add_rule(**kwargs)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)
        self.assertEqual(self.queue.get("esc-1").status, "pending")

    def _policy_with_version(self, version: str) -> Path:
        data = json.loads(self.original_policy_text)
        data["version"] = version
        path = self.dir / "odd-version.json"
        path.write_text(json.dumps(data))
        return path

    def test_empty_when_is_rejected_by_the_policy_guard_too(self) -> None:
        from policy_engine.policy_update import build_policy_with_rule
        raw = json.loads(self.original_policy_text)
        with self.assertRaisesRegex(PolicyValidationError, "at least one condition"):
            build_policy_with_rule(raw, {"id": "x", "outcome": "allow", "when": {}}, position=0, new_version="1.1")

    def test_already_resolved_item_cannot_get_a_rule(self) -> None:
        self.enqueue(GUEST)
        self.queue.decide("esc-1", "allow", reviewer="dana", reason="ok")
        with self.assertRaisesRegex(ReviewError, "already decided"):
            self.add_rule()

    def test_approving_a_pending_proposal_and_self_approval_check(self) -> None:
        self.enqueue(GUEST)
        self.queue.propose("esc-1", outcome="allow", reason="guest_public_read", conditions=GUEST_WHEN, proposed_by="Pat")
        with self.assertRaisesRegex(ReviewError, "pending proposal"):
            self.add_rule(outcome="deny")
        with self.assertRaisesRegex(ValueError, "person who proposed it"):
            self.add_rule(outcome=None, conditions=None, reviewer=" pat ")
        self.assertEqual(list(self.dir.iterdir()), [self.policy_file])
        item = self.add_rule(outcome=None, conditions=None, reviewer="dana")
        self.assertEqual(item.status, "rule_added")
        self.assertEqual(len(item.proposals), 1)
        self.assertEqual(item.proposals[0].reviewer, "dana")
        self.assertEqual(item.resolution["rule"]["reason"], "guest_public_read")

    def test_self_approval_only_checked_when_proposed_by_is_given(self) -> None:
        self.enqueue(GUEST)
        with self.assertRaisesRegex(ValueError, "person who proposed it"):
            self.add_rule(proposed_by="dana")
        item = self.add_rule()
        self.assertIsNone(item.proposals[0].proposed_by)

    def test_without_stored_context_the_rule_is_written_but_not_rechecked(self) -> None:
        self.enqueue(RESTRICTED, with_context=False)
        item = self.add_rule(outcome="deny", conditions={"document.classification": "restricted", "user.role": "reader"})
        self.assertIsNone(item.resolution["new_decision"])
        # Falls back to the rule that matched at escalation time.
        self.assertEqual(item.resolution["position"], 1)

    def test_rule_added_item_round_trips_through_the_file(self) -> None:
        self.enqueue(GUEST)
        self.add_rule()
        path = self.queue.save(self.dir / "review.json")
        loaded = ReviewQueue.load(path)
        self.assertEqual(loaded.to_dict(), self.queue.to_dict())
        self.assertEqual(loaded.get("esc-1").proposals[0].status, "approved")


class PolicyUpdateHelperTests(unittest.TestCase):
    def test_bump_version(self) -> None:
        self.assertEqual(bump_version("3"), "4")
        self.assertEqual(bump_version("1.0"), "1.1")
        self.assertEqual(bump_version("1.9"), "1.10")
        self.assertEqual(bump_version("1.2.3"), "1.3.0")
        for value in ("v1", "1.0-beta", "2026-q4", "1.2.3.4", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    bump_version(value)

    def test_default_output_path(self) -> None:
        self.assertEqual(default_output_path(Path("p/policy.json"), "1.1"), Path("p/policy.v1.1.json"))
        self.assertEqual(default_output_path(Path("policy.v1.1.json"), "1.2"), Path("policy.v1.2.json"))
        self.assertEqual(default_output_path(Path("sample-policy.json"), "4"), Path("sample-policy.v4.json"))


if __name__ == "__main__":
    unittest.main()
