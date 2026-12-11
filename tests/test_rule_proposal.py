import unittest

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


if __name__ == "__main__":
    unittest.main()
