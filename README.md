# Agent Policy Engine

A small, embeddable, zero-dependency Python policy engine that answers every AI agent action with **allow**, **deny**, or **escalate**, and cites the rule and policy version behind the decision.

[![tests](https://github.com/Dkrem444/Agent-Policy-Engine/actions/workflows/tests.yml/badge.svg)](https://github.com/Dkrem444/Agent-Policy-Engine/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

## The problem

AI agents read files, change records, send messages, and call APIs, often faster than a person can check each step. A plain yes/no check forces every case into "permitted" or "blocked", including cases the policy never anticipated, and it rarely records *why* it decided. This engine adds a third outcome, `escalate`, meaning "a person should decide". It returns that outcome whenever no rule matches, and every decision carries the rule, the policy version, and the conditions that were checked, so the decision can be audited later.

## 30-second demo

```bash
git clone https://github.com/Dkrem444/Agent-Policy-Engine.git
cd Agent-Policy-Engine
pip install .
```

Or skip the install and run from the source tree with `PYTHONPATH=src python3 -m policy_engine ...`.

Four requests against [`examples/sample-policy.json`](examples/sample-policy.json):

```console
$ policy-engine evaluate examples/sample-policy.json \
    --context '{"user":{"role":"guest","suspended":false},"document":{"classification":"public"},"action":"read"}'
{
  "outcome": "escalate",
  "reason": "no_matching_rule",
  "matched_rule_ids": [],
  "policy_version": "1.0",
  "policy": "sample-access-policy",
  "evidence": {
    "evaluated_rules": [
      {
        "rule_id": "deny-suspended-users",
        "matched": false,
        "conditions": [
          {
            "path": "user.suspended",
            "expected": true,
            "present": true,
            "actual": false,
            "matched": false
          }
        ]
      },
      {
        "rule_id": "escalate-restricted-documents",
        "matched": false,
        "conditions": [
          {
            "path": "document.classification",
            "expected": "restricted",
            "present": true,
            "actual": "public",
            "matched": false
          }
        ]
      },
      {
        "rule_id": "allow-readers-to-read",
        "matched": false,
        "conditions": [
          {
            "path": "user.role",
            "expected": "reader",
            "present": true,
            "actual": "guest",
            "matched": false
          },
          {
            "path": "action",
            "expected": "read",
            "present": true,
            "actual": "read",
            "matched": true
          }
        ]
      }
    ]
  }
}
```

No rule covers a guest, so the request escalates with reason `no_matching_rule`. The evidence lists every rule checked and, for each condition, the expected value, the actual value, whether the field was present, and whether it matched.

Using the library, the same policy gives one line per request:

```python
from policy_engine import Policy, PolicyEngine

engine = PolicyEngine(Policy.from_json_file("examples/sample-policy.json"))

requests = {
    "reader reads public doc":     {"user": {"role": "reader", "suspended": False}, "document": {"classification": "public"}, "action": "read"},
    "suspended user":              {"user": {"role": "reader", "suspended": True},  "document": {"classification": "public"}, "action": "read"},
    "reader reads restricted doc": {"user": {"role": "reader", "suspended": False}, "document": {"classification": "restricted"}, "action": "read"},
    "guest (no rule covers this)": {"user": {"role": "guest",  "suspended": False}, "document": {"classification": "public"}, "action": "read"},
}

for label, context in requests.items():
    d = engine.evaluate(context)
    rule = ", ".join(d.matched_rule_ids) or "-"
    print(f"{label:<27} {d.outcome:<9} rule={rule:<30} reason={d.reason} (policy v{d.policy_version})")
```

Save it as `demo.py` in the project root and run `python3 demo.py`:

```console
reader reads public doc     allow     rule=allow-readers-to-read          reason=reader_can_read (policy v1.0)
suspended user              deny      rule=deny-suspended-users           reason=user_is_suspended (policy v1.0)
reader reads restricted doc escalate  rule=escalate-restricted-documents  reason=restricted_document_needs_review (policy v1.0)
guest (no rule covers this) escalate  rule=-                              reason=no_matching_rule (policy v1.0)
```

The CLI exits `0` when it produces a decision and `2` on an input error, such as malformed JSON or a missing policy file.

## How it works

A policy is a JSON file with a name, a version, and an ordered list of rules. Each rule has an `id`, an `outcome` (`allow`, `deny`, or `escalate`), a `reason`, and a `when` object of exact-value conditions on dot-separated fields, such as `"user.role": "reader"`.

```mermaid
flowchart LR
    A[Agent action] --> T[TaskContract]
    T --> E{PolicyEngine:<br/>check rules in order}
    E -->|first matching rule| O[allow / deny / escalate<br/>from that rule]
    E -->|no rule matches| F[escalate<br/>no_matching_rule]
    O --> D[Decision with reason,<br/>matched rule, policy version,<br/>and evidence]
    F --> D
    D -->|authorized / blocked| X[Caller proceeds or stops]
    D -->|review_required| Q[ReviewQueue]
    Q --> H[Human review]
    H --> P[RuleProposal]
    P --> R{Human approves?}
    R -->|yes| U[Separate, manual<br/>policy update]
    R -->|no| J[Rejection recorded]
```

- **Three states only.** A decision is `allow`, `deny`, or `escalate`. Policy loading and direct `Rule` construction reject any other outcome.
- **First match wins.** Rules are checked in order, and the first rule whose conditions all hold decides. Rule order is part of the policy, so a stricter rule can sit ahead of a broader one.
- **Fail-closed on no match.** If no rule matches, the result is `escalate` with reason `no_matching_rule` and an empty `matched_rule_ids` list. An uncovered case is never allowed by default.
- **Evidence on every decision.** Each decision records `outcome`, `reason`, `matched_rule_ids`, `policy_version`, the policy name, and `evidence`: the rules checked up to and including the deciding rule, with each condition's expected and actual values.
- **TaskContract** wraps a task ID, an action, and its details, evaluates them, and maps the outcome to a status: `allow` → `authorized`, `deny` → `blocked`, `escalate` → `review_required`. [`examples/universal_task_contract.json`](examples/universal_task_contract.json) shows a portable request and response shape for outside callers, adapted to `TaskContract` by [`examples/universal_task_contract_example.py`](examples/universal_task_contract_example.py).
- **ReviewQueue** is an in-memory, arrival-ordered queue. It accepts only results with status `review_required` and rejects anything else.
- **RuleProposal** records a human's suggested rule from a queued review item: the original decision, conditions, a proposed effect, and a reason. It can only be created from a `review_required` result, and it never changes the active policy. [`examples/rule_proposal_example.py`](examples/rule_proposal_example.py) shows a proposal being rejected with a reason while the active policy stays unchanged.

The engine only evaluates. The calling application decides whether to honor the result; [`examples/agent_action_example.py`](examples/agent_action_example.py) shows an agent that proceeds only when authorized, queues escalated tasks, and stops denied ones.

## Design decisions and tradeoffs

**Why three states only.** Binary allow/deny forces a default for cases the policy does not cover. A third state makes uncertainty explicit and routable: "we don't know" becomes a review item instead of a hidden allow or a silent block. Keeping the set to exactly three outcomes also keeps decisions easy to read, test, and audit.

**Why fail-closed.** An unmatched request means the policy has not said what to do. Defaulting to allow could approve an action nobody considered. Defaulting to deny is safer but hides gaps in the policy as ordinary refusals. Escalating sends the gap to a person, who can decide the case and, if it recurs, propose a rule.

**Why human-gated proposals.** If reviews updated the policy automatically, one mistaken review could change future decisions for every similar request. Proposals are separate records, so a policy change stays a deliberate, versioned decision. The cost is a manual step between a review and a new rule.

**Compared with OPA and Cedar.** [Open Policy Agent](https://www.openpolicyagent.org/) (Rego) and [AWS Cedar](https://www.cedarpolicy.com/) are general-purpose authorization engines with expressive policy languages, tooling, and ecosystems, and they are the better fit for large or complex authorization needs. This project trades that expressiveness for a narrower primitive: exact-match rules, three fixed outcomes, fail-closed escalation, evidence attached to every decision, and a built-in review-to-proposal loop. It is meant to be embedded and read in full, not to replace a general policy engine.

### Limitations and risks

| Risk | What it means here | What the code does today |
| --- | --- | --- |
| **False sense of safety** | The engine only sees the fields in the context it is given. Wrong or missing context, or a caller that ignores the decision, can still lead to a wrong outcome. `allow` means "the policy permits this", not "this is safe". | Decisions carry evidence and the policy version so a reviewer can check what was actually evaluated. Conditions use exact equality only (Python `==`, so `true` also equals `1`); there are no ranges, patterns, or set checks. |
| **Escalation fatigue** | Broad policies or noisy inputs can send too many items to review, and reviewers may start approving without reading. | Nothing yet: `ReviewQueue` is in memory with no priorities, deduplication, or persistence. The design position is that uncertain cases stay visible rather than being silently allowed to shrink the queue. |
| **Policy drift** | Rules go stale as needs change, and rule order affects outcomes. | Every decision records the policy version, and a policy must have a non-empty version. Proposals never apply themselves. There is no policy history or diffing; versioning and testing changes is left to the people maintaining the policy. |

Other current limits: policies are plain JSON with no schema beyond the loader's validation, the queue and proposals are not persisted, and there is no built-in approval workflow for proposals (the rejection in the example is recorded by the example script, not by `RuleProposal` itself).

## Project layout

```
src/policy_engine/
  engine.py          Policy and rule validation, evaluation, decision evidence
  task_contract.py   TaskContract and TaskResult (authorized / blocked / review_required)
  review_queue.py    In-memory queue for review_required tasks
  rule_proposal.py   Human-authored proposals that never change the active policy
  cli.py             Command-line interface (policy-engine / python -m policy_engine)
examples/
  sample-policy.json, document-access.json
  run_examples.py, task_contract_example.py, agent_action_example.py,
  review_queue_example.py, rule_proposal_example.py,
  universal_task_contract.json, universal_task_contract_example.py
tests/               unittest tests for the engine, CLI, task contract, review queue, and proposals
.github/workflows/tests.yml   CI on Python 3.11, 3.12, and 3.13
```

Run any example from the project root, for example:

```bash
PYTHONPATH=src python3 examples/run_examples.py
PYTHONPATH=src python3 examples/agent_action_example.py
PYTHONPATH=src python3 examples/rule_proposal_example.py
```

## Running the tests

The tests use only the standard library (`unittest`). From the project root:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

This runs 39 tests (`OK (skipped=1)`; the skipped test checks the installed `policy-engine` console script and is skipped when it is not on `PATH`). CI runs the same suite on Python 3.11, 3.12, and 3.13.

## Further reading

- [DESIGN_NOTES.md](DESIGN_NOTES.md): system boundaries, why unmatched cases escalate, the review-to-proposal loop, and the main risks.
- [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md): components, how they connect, and a file-by-file index.
- [LICENSE](LICENSE): MIT.
