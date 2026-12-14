"""Review proposals from a queued item: reject one, approve another.

Neither review changes the active policy. Approving only records the decision;
a person must add the rule to the policy file themselves.
"""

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
queued_item = queue.tasks[0]

# A human reviews the queued decision and records a possible rule.
broad = RuleProposal.from_review_item(
    queued_item,
    conditions={
        "user.role": "reader",
        "document.classification": "restricted",
    },
    proposed_effect="deny",
    reason="Readers should not access restricted documents.",
)

# A reviewer rejects it and records why. This does not change any policy.
broad.reject("reviewer-1", "The proposed rule is broader than this review's evidence.")

# A narrower proposal is approved. Approving only records the decision.
narrow = RuleProposal.from_review_item(
    queued_item,
    conditions={
        "user.role": "reader",
        "document.classification": "restricted",
        "action": "read",
    },
    proposed_effect="escalate",
    reason="Readers reading restricted documents need a person to decide.",
)
narrow.approve("reviewer-2", "Matches the evidence and keeps a person in the loop.")

# The approved proposal can be shown as a policy rule for a person to add by hand.
rule_for_a_person = narrow.to_policy_rule("review-reader-restricted-reads")

policy_unchanged = policy.rules == active_rules_before
assert policy_unchanged

print(
    json.dumps(
        {
            "rejected_proposal": {
                "status": broad.status,
                "review": broad.to_dict()["review"],
            },
            "approved_proposal": {
                "status": narrow.status,
                "review": narrow.to_dict()["review"],
            },
            "approved_rule_as_policy_json": rule_for_a_person,
            "active_policy_unchanged": policy_unchanged,
            "active_policy_rule_count": len(policy.rules),
        },
        indent=2,
    )
)
