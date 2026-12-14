import unittest
from pathlib import Path

from policy_engine import Policy, PolicyEngine, PolicyValidationError, Rule


class PolicyEngineTests(unittest.TestCase):
    def test_first_matching_rule_decides_and_records_evidence(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "access",
                "version": "2.1",
                "rules": [
                    {
                        "id": "block-suspended",
                        "outcome": "deny",
                        "reason": "suspended_user",
                        "when": {"user.suspended": True},
                    },
                    {
                        "id": "allow-admin",
                        "outcome": "allow",
                        "when": {"user.role": "admin"},
                    },
                ],
            }
        )

        decision = PolicyEngine(policy).evaluate(
            {"user": {"suspended": True, "role": "admin"}}
        )

        self.assertEqual(decision.outcome, "deny")
        self.assertEqual(decision.reason, "suspended_user")
        self.assertEqual(decision.matched_rule_ids, ("block-suspended",))
        result = decision.to_dict()
        self.assertEqual(result["policy_version"], "2.1")
        self.assertTrue(result["evidence"]["evaluated_rules"][0]["matched"])
        self.assertEqual(len(result["evidence"]["evaluated_rules"]), 1)

    def test_nested_context_value_can_be_allowed(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "read-access",
                "version": "1.0",
                "rules": [
                    {
                        "id": "allow-reader",
                        "outcome": "allow",
                        "reason": "reader_can_read",
                        "when": {"user.role": "reader", "action": "read"},
                    }
                ],
            }
        )

        decision = PolicyEngine(policy).evaluate(
            {"user": {"role": "reader"}, "action": "read"}
        )

        self.assertEqual(decision.outcome, "allow")
        self.assertEqual(decision.to_dict()["matched_rule_ids"], ["allow-reader"])
        self.assertEqual(
            decision.to_dict()["evidence"]["evaluated_rules"][0]["conditions"][0],
            {
                "path": "user.role",
                "expected": "reader",
                "present": True,
                "actual": "reader",
                "matched": True,
            },
        )

    def test_unmatched_context_always_escalates_with_empty_rule_list(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "access",
                "version": "3.0",
                "rules": [
                    {
                        "id": "allow-admin",
                        "outcome": "allow",
                        "when": {"role": "admin"},
                    }
                ],
            }
        )

        result = PolicyEngine(policy).evaluate({"role": "guest"}).to_dict()

        self.assertEqual(result["outcome"], "escalate")
        self.assertEqual(result["reason"], "no_matching_rule")
        self.assertEqual(result["matched_rule_ids"], [])
        self.assertEqual(result["policy_version"], "3.0")
        self.assertFalse(result["evidence"]["evaluated_rules"][0]["matched"])

    def test_escalate_is_a_valid_matched_rule_outcome(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "review",
                "version": "1.2",
                "rules": [
                    {
                        "id": "restricted-needs-review",
                        "outcome": "escalate",
                        "reason": "restricted_document",
                        "when": {"document.classification": "restricted"},
                    }
                ],
            }
        )

        decision = PolicyEngine(policy).evaluate(
            {"document": {"classification": "restricted"}}
        )

        self.assertEqual(decision.outcome, "escalate")
        self.assertEqual(decision.reason, "restricted_document")
        self.assertEqual(decision.matched_rule_ids, ("restricted-needs-review",))

    def test_empty_when_is_rejected(self) -> None:
        # An empty 'when' would match every request, so the loader refuses it.
        with self.assertRaisesRegex(PolicyValidationError, "at least one condition"):
            Policy.from_mapping(
                {
                    "name": "always-allow",
                    "version": "1",
                    "rules": [{"id": "allow-all", "outcome": "allow", "when": {}}],
                }
            )

    def test_missing_when_is_rejected(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "'when' is required"):
            Policy.from_mapping(
                {
                    "name": "no-when",
                    "version": "1",
                    "rules": [{"id": "allow-all", "outcome": "allow"}],
                }
            )

    def test_non_object_when_is_rejected(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "'when' is required"):
            Policy.from_mapping(
                {
                    "name": "bad-when",
                    "version": "1",
                    "rules": [{"id": "r", "outcome": "allow", "when": ["a"]}],
                }
            )

    def test_empty_when_error_names_the_rule_position(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "index 1.*at least one"):
            Policy.from_mapping(
                {
                    "name": "second-rule-empty",
                    "version": "1",
                    "rules": [
                        {"id": "ok", "outcome": "deny", "when": {"a": 1}},
                        {"id": "bad", "outcome": "allow", "when": {}},
                    ],
                }
            )

    def test_direct_rule_construction_rejects_empty_conditions(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "at least one condition"):
            Rule("allow-all", "allow", {}, "matches everything")

    def test_shipped_example_policies_still_load(self) -> None:
        examples = Path(__file__).resolve().parent.parent / "examples"
        for name in ("sample-policy.json", "document-access.json"):
            with self.subTest(policy=name):
                self.assertTrue(Policy.from_json_file(examples / name).rules)

    def test_duplicate_rule_ids_are_rejected(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "duplicated"):
            Policy.from_mapping(
                {
                    "name": "invalid",
                    "version": "1",
                    "rules": [
                        {"id": "same", "outcome": "allow", "when": {"a": 1}},
                        {"id": "same", "outcome": "deny", "when": {"a": 1}},
                    ],
                }
            )

    def test_outcomes_outside_the_three_supported_values_are_rejected(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "allow.*deny.*escalate"):
            Policy.from_mapping(
                {
                    "name": "invalid",
                    "version": "1",
                    "rules": [
                        {"id": "bad", "outcome": "permit", "when": {}}
                    ],
                }
            )

    def test_direct_rule_construction_rejects_unsupported_outcomes(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "allow.*deny.*escalate"):
            Rule("bad", "permit", {}, "invalid outcome")

    def test_policy_version_is_required(self) -> None:
        with self.assertRaisesRegex(PolicyValidationError, "version"):
            Policy.from_mapping({"name": "missing-version", "rules": []})

    def test_non_object_context_is_rejected(self) -> None:
        policy = Policy.from_mapping(
            {"name": "context-check", "version": "1", "rules": []}
        )

        with self.assertRaisesRegex(TypeError, "context must be a JSON object"):
            PolicyEngine(policy).evaluate(["not", "an", "object"])


if __name__ == "__main__":
    unittest.main()
