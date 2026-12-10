"""Evaluate a handful of requests against sample-policy.json and print each decision."""

import _paths  # noqa: F401  (adds src/ to sys.path)

from policy_engine import PolicyEngine

CASES = [
    ("read a doc", {"requester": "agent:a", "action_type": "file.read",
                    "action_parameters": {"path": "/docs/readme.md"}}),
    ("read a secret", {"requester": "agent:a", "action_type": "file.read",
                       "action_parameters": {"path": "/secrets/key.pem"}}),
    ("pay $20", {"requester": "agent:a", "action_type": "payment.send",
                 "action_parameters": {"amount": 20, "currency": "USD"}}),
    ("pay $500", {"requester": "agent:a", "action_type": "payment.send",
                  "action_parameters": {"amount": 500, "currency": "USD"}}),
    ("delete in prod", {"requester": "agent:a", "action_type": "db.delete",
                        "context": {"environment": "production"}}),
    ("unknown action", {"requester": "agent:a", "action_type": "calendar.invite"}),
]


def main() -> None:
    from _paths import SAMPLE_POLICY

    engine = PolicyEngine.from_file(SAMPLE_POLICY)
    print(f"Policy {engine.policy.name!r} v{engine.version}, {len(engine.policy.rules)} rules\n")
    for label, request in CASES:
        d = engine.evaluate(request)
        print(f"{label:<16} -> {d.decision.upper():<8} rules={list(d.evidence.deciding_rule_ids)}")
        print(f"{'':<16}    {d.reason}")
    # Safety property: the unknown action must escalate, never silently allow.
    assert engine.evaluate(CASES[-1][1]).decision == "escalate"
    print("\nOK: unmatched request escalated.")


if __name__ == "__main__":
    main()
