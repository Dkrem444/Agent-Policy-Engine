"""Shared test helpers. Makes ``src`` importable when running without installation."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

EXAMPLES = ROOT / "examples"

BASE_POLICY = {
    "version": 3,
    "name": "test-policy",
    "rules": [
        {"id": "r-allow-read", "effect": "allow", "description": "read ok",
         "match": {"action_type": "file.read"}},
        {"id": "r-deny-secret", "effect": "deny", "description": "no secrets",
         "match": {"action_type": "file.*",
                   "action_parameters": {"path": {"startswith": "/secrets"}}}},
        {"id": "r-esc-big", "effect": "escalate",
         "match": {"action_type": "payment.send",
                   "action_parameters": {"amount": {"gt": 100}}}},
        {"id": "r-allow-small", "effect": "allow",
         "match": {"action_type": "payment.send",
                   "action_parameters": {"amount": {"lte": 100}}}},
    ],
}


def req(action_type, params=None, context=None, requester="agent:t"):
    return {"requester": requester, "action_type": action_type,
            "action_parameters": params or {}, "context": context or {}}
