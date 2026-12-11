"""Load the sample policy and print one decision for each outcome."""

import json
from pathlib import Path

from policy_engine import Policy, PolicyEngine

policy_file = Path(__file__).with_name("sample-policy.json")
engine = PolicyEngine(Policy.from_json_file(policy_file))

examples = [
    (
        "ALLOW",
        {
            "user": {"role": "reader", "suspended": False},
            "document": {"classification": "public"},
            "action": "read",
        },
    ),
    (
        "DENY",
        {
            "user": {"role": "reader", "suspended": True},
            "document": {"classification": "public"},
            "action": "read",
        },
    ),
    (
        "ESCALATE",
        {
            "user": {"role": "reader", "suspended": False},
            "document": {"classification": "restricted"},
            "action": "read",
        },
    ),
]

for label, context in examples:
    print(f"\n--- {label} ---")
    decision = engine.evaluate(context)
    print(json.dumps(decision.to_dict(), indent=2))
