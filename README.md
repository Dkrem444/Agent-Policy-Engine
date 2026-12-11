# policy-engine

[![tests](https://github.com/Dkrem444/Agent-Policy-Engine/actions/workflows/tests.yml/badge.svg)](https://github.com/Dkrem444/Agent-Policy-Engine/actions/workflows/tests.yml)

This engine checks request details against an ordered policy and records the
decision. Rules use exact-value checks, such as whether `user.role` is
`"reader"`.

## Quick demo

Three requests against `examples/sample-policy.json`, one for each outcome.
Every decision names the rule that decided it, the policy version, and the
evidence for each condition checked. (Run from the project root.)

**Allow** — a reader reads a public document:

```console
$ PYTHONPATH=src python3 -m policy_engine evaluate examples/sample-policy.json \
    --context '{"user":{"role":"reader","suspended":false},"document":{"classification":"public"},"action":"read"}'
{
  "outcome": "allow",
  "reason": "reader_can_read",
  "matched_rule_ids": [
    "allow-readers-to-read"
  ],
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
      ...
      {
        "rule_id": "allow-readers-to-read",
        "matched": true,
        "conditions": [
          {
            "path": "user.role",
            "expected": "reader",
            "present": true,
            "actual": "reader",
            "matched": true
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

(`...` marks one non-matching rule, `escalate-restricted-documents`, omitted here.)

**Deny** — a suspended user:

```console
$ PYTHONPATH=src python3 -m policy_engine evaluate examples/sample-policy.json \
    --context '{"user":{"role":"reader","suspended":true},"document":{"classification":"public"},"action":"read"}'
{
  "outcome": "deny",
  "reason": "user_is_suspended",
  "matched_rule_ids": [
    "deny-suspended-users"
  ],
  "policy_version": "1.0",
  "policy": "sample-access-policy",
  "evidence": {
    "evaluated_rules": [
      {
        "rule_id": "deny-suspended-users",
        "matched": true,
        "conditions": [
          {
            "path": "user.suspended",
            "expected": true,
            "present": true,
            "actual": true,
            "matched": true
          }
        ]
      }
    ]
  }
}
```

**Escalate** — a restricted document needs a person to decide:

```console
$ PYTHONPATH=src python3 -m policy_engine evaluate examples/sample-policy.json \
    --context '{"user":{"role":"reader","suspended":false},"document":{"classification":"restricted"},"action":"read"}'
{
  "outcome": "escalate",
  "reason": "restricted_document_needs_review",
  "matched_rule_ids": [
    "escalate-restricted-documents"
  ],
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
        "matched": true,
        "conditions": [
          {
            "path": "document.classification",
            "expected": "restricted",
            "present": true,
            "actual": "restricted",
            "matched": true
          }
        ]
      }
    ]
  }
}
```

A request that matches no rule also escalates, with reason `no_matching_rule`
and an empty `matched_rule_ids` list. The CLI exits `0` when it produces a
decision and `2` on an input error, such as malformed JSON or a missing policy file.

## Why this matters

AI agents increasingly take real actions: reading files, changing records,
sending messages, calling APIs. Those actions need guardrails that are
auditable and keep a human in the loop for anything the policy does not
clearly cover. This project is a small, dependency-free engine for that job.

- **Three outcomes, not two.** A decision is `allow`, `deny`, or `escalate`.
  `escalate` means "a person should decide," so uncertain cases are routed to
  review instead of being forced into yes or no.
- **No silent allow.** If no rule matches, the engine escalates. A case the
  policy does not cover is never approved by default.
- **First match wins.** Rules are checked in order, and the first rule whose
  conditions all hold decides. The order of rules is part of the policy, so a
  stricter rule can be placed ahead of a broader one.
- **Evidence for audit.** Each decision records the policy version, the matched
  rule, and the rules checked, with each condition's expected value, actual
  value, and whether it matched. A reviewer can see why a decision was made.
- **Humans adopt rules.** Escalated tasks go to a `ReviewQueue`. A person can
  write a `RuleProposal` from a reviewed task, but a proposal never changes the
  active policy by itself. Policy updates stay a separate human decision; the
  system does not learn or add rules on its own.

## Current Status

- **Policy Engine** evaluates ordered rules and returns `allow`, `deny`, or
  `escalate`, with the reason and evidence.
- **TaskContract** packages a task ID, requested action, and details, then asks
  the Policy Engine to evaluate them. It returns the decision with a task
  status: `authorized`, `blocked`, or `review_required`.
- **ReviewQueue** stores `TaskResult` items whose status is `review_required`.
- **RuleProposal** records a human's suggested policy rule from a queued item;
  it does not apply the suggestion.

**How they connect:** A `TaskContract` sends its action and details to the
Policy Engine. The engine’s decision becomes a `TaskResult`. If its status is
`review_required`, that result can be added to the `ReviewQueue`.
A human can create a `RuleProposal` from the queued item and review it
separately.

The **AgentAction example** demonstrates this flow: an agent proceeds only
when authorized, sends escalated tasks to the `ReviewQueue`, and stops denied
tasks.

## Outcomes

- **allow** — a matching rule permits the request.
- **deny** — a matching rule blocks it.
- **escalate** — a matching rule requests review, or no rule matches.

When no rule matches, the engine escalates instead of guessing. An uncovered
case should not be silently approved or rejected.

## Decision record

Every decision includes:

- `outcome` and `reason`
- `matched_rule_ids` — one rule ID, or an empty list when no rule matched
- `policy_version` and policy name
- `evidence` — the rules checked and each condition's expected value, actual
  value, whether the field was present, and whether it matched

## Run the examples

From the `policy-engine` folder:

```bash
PYTHONPATH=src python3 examples/run_examples.py
```

The script loads `examples/sample-policy.json` and prints one allow, one deny,
and one escalate decision.

## Evaluate an agent task

`TaskContract` packages a task ID, requested action, and action details. Its
`evaluate()` method sends those details to the policy engine and returns the
decision, evidence, policy version, and task status: `authorized`, `blocked`,
or `review_required`.

Run the one-task example with:

```bash
PYTHONPATH=src python3 examples/task_contract_example.py
```

## Agent action example

`agent_action_example.py` shows an agent creating and evaluating a
`TaskContract`. The agent proceeds only when authorized; an escalated task is
sent to the `ReviewQueue`, and a denied task is stopped.

Run it with:

```bash
PYTHONPATH=src python3 examples/agent_action_example.py
```

## Universal Task Contract

`examples/universal_task_contract.json` shows a portable request format with a
request ID, requester identity, action type, action parameters, and context. Its
`expected_decision_response_format` describes the response fields: task status,
decision, reason, matched rule IDs, policy version, policy name, and evidence.

The Python example defines `UniversalTaskContract` and `DecisionResponse`
dataclasses. It loads the JSON request, adapts it to the existing `TaskContract`,
and prints the decision response. An agent should proceed only for
`authorized`, stop for `blocked`, and send `review_required` results to
`ReviewQueue`.

Run the example from the `policy-engine` folder:

```bash
PYTHONPATH=src python3 examples/universal_task_contract_example.py
```

## Queue tasks for review

`ReviewQueue` stores evaluated tasks with status `review_required` and rejects
tasks with any other status. It keeps tasks in memory and preserves their
arrival order.

Run an example that escalates one task and adds it to the queue:

```bash
PYTHONPATH=src python3 examples/review_queue_example.py
```

## Propose a rule after review

A human can create a `RuleProposal` from a task in `ReviewQueue`. The proposal
keeps the original decision, exact-match conditions, a proposed effect
(`allow`, `deny`, or `escalate`), and a reason.

The proposal is only a record for review. It does not modify or reload the
active policy. A human can also reject a proposal with a reason; rejection
records the review outcome and leaves the active policy unchanged. Any policy
update must be a separate human decision.

Run the example that creates and rejects a proposal with:

```bash
PYTHONPATH=src python3 examples/rule_proposal_example.py
```

## Run the tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

The tests use only the Python standard library (`unittest`).

## Download or export

In Replit, use the three-dot menu above the file tree and select **Download as
zip** to export the project. The `policy-engine` folder is self-contained: it
includes its `pyproject.toml`, source, examples, tests, and README. It requires
Python 3.11 or newer and has no runtime dependencies.
