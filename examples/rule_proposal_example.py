"""Create and reject a human-authored proposal from a queued review item."""

import json
from pathlib import Path

from policy_engine import (
    Policy,
    PolicyEngine,
    ReviewQueue,
    RuleProposal,
    TaskContract,
)

examples_dir = Path(__file__).resolve().parent
policy = Policy.from_json_file(examples_dir / "sample-policy.json")
engine = PolicyEngine(policy)
active_rules_before = policy.rules

# This request is escalated by the sample policy and placed in the queue.
task = TaskContract(
    task_id="task-proposal-001",
    action="read",
    action_details={
        "user": {"role": "reader", "suspended": False},
        "document": {"classification": "restricted"},
    },
)
queue = ReviewQueue()
queue.add(task.evaluate(engine))

# A human reviews the queued decision and records a possible rule.
proposal = RuleProposal.from_review_item(
    queue.tasks[0],
    conditions={
        "user.role": "reader",
        "document.classification": "restricted",
    },
    proposed_effect="deny",
    reason="Readers should not access restricted documents.",
)

# A human rejects the proposal and records why; this does not apply any rule.
review = {
    "status": "rejected",
    "reason": "The proposed rule is broader than this review's evidence.",
}
policy_unchanged = policy.rules == active_rules_before
assert policy_unchanged

print(
    json.dumps(
        {
            "proposal": proposal.to_dict(),
            "review": review,
            "active_policy_unchanged": policy_unchanged,
            "active_policy_rule_count": len(policy.rules),
        },
        indent=2,
    )
)
