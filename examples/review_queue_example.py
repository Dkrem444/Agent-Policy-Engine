"""Escalate one task and add it to the review queue."""

import json
from pathlib import Path

from policy_engine import Policy, PolicyEngine, ReviewQueue, TaskContract

examples_dir = Path(__file__).resolve().parent
policy = Policy.from_json_file(examples_dir / "sample-policy.json")
engine = PolicyEngine(policy)

task = TaskContract(
    task_id="task-review-001",
    action="read",
    action_details={
        "user": {"role": "reader", "suspended": False},
        "document": {"classification": "restricted"},
    },
)

result = task.evaluate(engine)
queue = ReviewQueue()
queue.add(result)

print(
    json.dumps(
        {
            "task_result": result.to_dict(),
            "queued_task_count": len(queue),
        },
        indent=2,
    )
)
