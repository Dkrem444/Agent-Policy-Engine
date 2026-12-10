# policy-engine

A small, embeddable **three-state policy engine** for controlling AI agent actions.
Every decision is **`allow`**, **`deny`** or **`escalate`**, and every decision comes with
**evidence**: the matched rule IDs, the policy version, and a trace of every rule checked.
**Unmatched requests always escalate** — there is no silent allow.

It also ships a **review queue** and a **rule-proposal loop**: a human reviews an escalated
task, can propose a formal rule from that review, and only an explicit *apply* step turns the
proposal into a **new policy version**. Reviews never change the active policy on their own.

- Pure Python 3.11+, **zero runtime dependencies**
- Immutable, versioned policies loaded from JSON and validated
- Deterministic conflict handling: `deny > escalate > allow`
- JSON-serialisable requests, results and evidence
- CLI: `policy-engine` and `python -m policy_engine`

## Install

```bash
git clone https://github.com/Dkrem444/Agent-Policy-Engine
cd Agent-Policy-Engine
pip install -e .          # optional: examples and tests also run straight from a clone
```

## Quick start

```python
from policy_engine import PolicyEngine, TaskContract, ReviewQueue

engine = PolicyEngine.from_file("examples/sample-policy.json")
queue = ReviewQueue()

contract = TaskContract(
    requester="agent:billing-bot",
    action_type="payment.send",
    action_parameters={"amount": 500, "currency": "USD"},
)
result = queue.evaluate_and_submit(engine, contract)   # queues it only if it escalates

print(result.status)     # review_required
print(result.decision)   # escalate
print(result.reason)     # Escalated by rule(s) escalate-large-payments: ...
print(result.evidence.policy_version, result.evidence.matched_rule_ids)
```

| Engine decision | Task status        | Meaning                              |
|-----------------|--------------------|--------------------------------------|
| `allow`         | `authorized`       | Agent may proceed                    |
| `deny`          | `blocked`          | Agent must not proceed               |
| `escalate`      | `review_required`  | A human must decide (also: no match) |

### Policy format

```json
{
  "version": 1,
  "name": "my-policy",
  "rules": [
    {"id": "deny-prod-delete", "effect": "deny", "description": "No prod deletes",
     "match": {"action_type": "db.delete", "context": {"environment": "production"}}}
  ]
}
```

`match` may contain `requester`, `action_type` (glob string or list of globs),
`action_parameters` and `context` (key → literal, or operator object with `eq ne in not_in gt
gte lt lte contains startswith endswith glob exists`). Dotted keys reach into nested objects.
All clauses in a rule must hold. See `examples/sample-policy.json`.

### Command line

```bash
policy-engine evaluate --policy examples/sample-policy.json \
                       --request examples/universal_task_contract.example.json
policy-engine evaluate --policy ... --request ... --exit-code   # 0 allow, 2 deny, 3 escalate
policy-engine validate --policy examples/sample-policy.json
python -m policy_engine evaluate --policy ... --request -        # request from stdin
```

Errors go to stderr with exit status 1.

## Run the examples

```bash
python examples/run_examples.py            # decisions for a handful of requests
python examples/task_contract_example.py   # TaskContract / TaskResult and JSON round-trip
python examples/review_queue_example.py    # escalate -> review -> propose -> accept -> apply
python examples/agent_action_example.py    # gating an agent's tool calls
```

`examples/universal_task_contract.json` is a JSON Schema that external agents can use to
submit task contracts; `universal_task_contract.example.json` is a valid instance.

## Run the tests

```bash
python -m unittest discover -s tests       # no dependencies needed
# or, if you have pytest:
pytest
```

The tests cover allow / deny / escalate, unmatched escalation, evidence and trace, versioning,
conflicts, invalid input, the CLI, the queue rejecting non-escalated tasks, and proposals not
mutating the active policy.

## Project layout

```
src/policy_engine/   engine.py  task_contract.py  review_queue.py  cli.py  __init__.py  __main__.py
examples/            sample-policy.json, runnable examples, universal task contract schema + example
tests/               test_engine.py  test_task_contract.py  test_review_queue.py
PROJECT_SUMMARY.md   plain-language overview
DESIGN_NOTES.md      design decisions
```

## Current status

Version 0.1.0 — early but complete for its scope: engine, task contract, in-memory review queue,
proposal loop, CLI, examples and tests all work together.

Known limitations (deliberate for now):
- The review queue and proposals are **in-memory only**; persistence is up to the embedding app.
- Policies are append-only through proposals (no rule edit/removal workflow yet).
- No authentication of requesters or reviewers; `requester` / `reviewer` are caller-supplied labels.
- Rule matching is intentionally simple (no regexes, no cross-field expressions).

## License

MIT — see [LICENSE](LICENSE).
