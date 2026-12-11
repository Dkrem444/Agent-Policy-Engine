"""Evaluate an agent action and proceed or send it for review."""

from pathlib import Path

from policy_engine import Policy, PolicyEngine, ReviewQueue, TaskContract

examples_dir = Path(__file__).resolve().parent
policy = Policy.from_json_file(examples_dir / "sample-policy.json")
engine = PolicyEngine(policy)
review_queue = ReviewQueue()

# The agent describes its requested action as a TaskContract.
task = TaskContract(
    task_id="agent-task-001",
    action="read",
    action_details={
        "user": {"role": "reader", "suspended": False},
        "document": {"classification": "restricted"},
    },
)

# The agent only proceeds when the policy authorizes the task.
result = task.evaluate(engine)
if result.status == "authorized":
    print("Agent may proceed with the action.")
elif result.status == "review_required":
    review_queue.add(result)
    print("Agent paused; request sent to ReviewQueue.")
else:
    print("Agent stopped; request was denied.")

print(f"Decision: {result.decision}")
print(f"Task status: {result.status}")
print(f"Tasks in ReviewQueue: {len(review_queue)}")
