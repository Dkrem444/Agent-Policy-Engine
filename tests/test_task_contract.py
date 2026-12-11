import unittest

from policy_engine import Policy, PolicyEngine, TaskContract


class TaskContractTests(unittest.TestCase):
    def setUp(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "task-policy",
                "version": "1.0",
                "rules": [
                    {
                        "id": "deny-suspended",
                        "outcome": "deny",
                        "reason": "user_is_suspended",
                        "when": {"user.suspended": True},
                    },
                    {
                        "id": "allow-reading",
                        "outcome": "allow",
                        "reason": "reader_can_read",
                        "when": {"user.role": "reader", "action": "read"},
                    },
                ],
            }
        )
        self.engine = PolicyEngine(policy)

    def test_allowed_task_returns_authorized_status_and_evidence(self) -> None:
        task = TaskContract(
            task_id="task-allow",
            action="read",
            action_details={"user": {"role": "reader", "suspended": False}},
        )

        result = task.evaluate(self.engine).to_dict()

        self.assertEqual(result["decision"], "allow")
        self.assertEqual(result["status"], "authorized")
        self.assertEqual(result["matched_rule_ids"], ["allow-reading"])
        self.assertEqual(result["policy_version"], "1.0")
        self.assertIn("evaluated_rules", result["evidence"])

    def test_denied_task_returns_blocked_status(self) -> None:
        task = TaskContract(
            task_id="task-deny",
            action="read",
            action_details={"user": {"role": "reader", "suspended": True}},
        )

        result = task.evaluate(self.engine).to_dict()

        self.assertEqual(result["decision"], "deny")
        self.assertEqual(result["status"], "blocked")

    def test_unmatched_task_returns_review_required_status(self) -> None:
        task = TaskContract(
            task_id="task-review",
            action="delete",
            action_details={"user": {"role": "guest", "suspended": False}},
        )

        result = task.evaluate(self.engine).to_dict()

        self.assertEqual(result["decision"], "escalate")
        self.assertEqual(result["status"], "review_required")
        self.assertEqual(result["reason"], "no_matching_rule")
        self.assertEqual(result["matched_rule_ids"], [])

    def test_contract_action_overrides_action_details(self) -> None:
        task = TaskContract(
            task_id="task-action",
            action="read",
            action_details={
                "action": "delete",
                "user": {"role": "reader", "suspended": False},
            },
        )

        result = task.evaluate(self.engine).to_dict()

        self.assertEqual(result["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
