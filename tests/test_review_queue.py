import unittest

from policy_engine import Policy, PolicyEngine, ReviewQueue, TaskContract


class ReviewQueueTests(unittest.TestCase):
    def test_adds_review_required_task(self) -> None:
        policy = Policy.from_mapping(
            {"name": "review-policy", "version": "1.0", "rules": []}
        )
        task = TaskContract(
            task_id="task-review",
            action="delete",
            action_details={"user": {"role": "guest"}},
        )
        result = task.evaluate(PolicyEngine(policy))
        queue = ReviewQueue()

        queue.add(result)

        self.assertEqual(queue.tasks, (result,))
        self.assertEqual(len(queue), 1)

    def test_rejects_task_without_review_required_status(self) -> None:
        policy = Policy.from_mapping(
            {
                "name": "allow-policy",
                "version": "1.0",
                "rules": [{"id": "allow-read", "outcome": "allow", "when": {"action": "read"}}],
            }
        )
        task = TaskContract(
            task_id="task-allowed",
            action="read",
            action_details={},
        )
        result = task.evaluate(PolicyEngine(policy))

        with self.assertRaisesRegex(ValueError, "review_required"):
            ReviewQueue().add(result)

    def test_rejects_values_that_are_not_task_results(self) -> None:
        with self.assertRaisesRegex(TypeError, "TaskResult"):
            ReviewQueue().add({"status": "review_required"})


if __name__ == "__main__":
    unittest.main()
