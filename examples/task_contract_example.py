"""Evaluate one sample agent task through the policy engine."""

import json
from pathlib import Path

from policy_engine import Policy, PolicyEngine, TaskContract

examples_dir = Path(__file__).resolve().parent
policy = Policy.from_json_file(examples_dir / "sample-policy.json")
engine = PolicyEngine(policy)

task = TaskContract(
    task_id="task-001",
    action="read",
    action_details={
        "user": {"role": "reader", "suspended": False},
        "document": {"classification": "public"},
    },
)

result = task.evaluate(engine)
print(json.dumps(result.to_dict(), indent=2))
