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

Check one request from the command line. A guest asks to read a public document; no rule covers guests, so the engine escalates instead of allowing it:

```bash
policy-engine evaluate examples/sample-policy.json \
    --context '{"user":{"role":"guest","suspended":false},"document":{"classification":"public"},"action":"read"}'
```

It prints the full decision as JSON, including `"outcome": "escalate"`, `"reason": "no_matching_rule"`, and the evidence for every rule checked. The full output format is shown under [Evaluating a policy](#evaluating-a-policy-cli-and-library).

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

## Writing a policy

A policy is a JSON object with a `name`, a `version`, and an ordered `rules` list. Here is [`examples/sample-policy.json`](examples/sample-policy.json):

```json
{
  "name": "sample-access-policy",
  "version": "1.0",
  "rules": [
    {
      "id": "deny-suspended-users",
      "outcome": "deny",
      "reason": "user_is_suspended",
      "when": { "user.suspended": true }
    },
    {
      "id": "escalate-restricted-documents",
      "outcome": "escalate",
      "reason": "restricted_document_needs_review",
      "when": { "document.classification": "restricted" }
    },
    {
      "id": "allow-readers-to-read",
      "outcome": "allow",
      "reason": "reader_can_read",
      "when": { "user.role": "reader", "action": "read" }
    }
  ]
}
```

- **`rules` and ordering.** Rules are checked from top to bottom, and the first rule whose conditions all hold decides. Put stricter rules first: here `deny-suspended-users` comes before the allow rule, so a suspended reader is denied rather than allowed.
- **`when`.** Required, with at least one exact-value condition. Every condition must hold for the rule to match. Keys are dot-separated paths into the request, so `"user.role"` reads `{"user": {"role": ...}}`. A missing field does not match.
- **`outcome`.** Must be `allow`, `deny`, or `escalate`.
- **`reason`.** A short label copied into the decision. If omitted, it defaults to `matched_rule:<id>`.
- **`id`.** Must be unique within the policy. It is what `matched_rule_ids` cites.
- **`version`.** Required and non-empty. Every decision records it, so an audit can tell which policy version was used.

The loader rejects unknown fields, duplicate rule IDs, missing names or versions, outcomes outside the three allowed values, and any rule whose `when` is missing, not an object, or empty. An empty `when` would match every request, so a rule like `"when": {}` could allow everything; the loader refuses it with a `PolicyValidationError`. Building a `Rule` directly with no conditions is refused the same way.

## How it works

The policy format is described in [Writing a policy](#writing-a-policy). The flow through the components:

```mermaid
flowchart LR
    A[Agent action] --> T[TaskContract]
    T --> E{PolicyEngine:<br/>check rules in order}
    E -->|first matching rule| O[allow / deny / escalate<br/>from that rule]
    E -->|no rule matches| F[escalate<br/>no_matching_rule]
    O --> D[Decision with reason,<br/>matched rule, policy version,<br/>and evidence]
    F --> D
    D -->|authorized / blocked| X[Caller proceeds or stops]
    D -->|review_required| Q[ReviewQueue<br/>in memory or review.json]
    Q --> H{Reviewer}
    H -->|decide| K[Allow or deny this request only,<br/>policy unchanged]
    H -->|add-rule| P[RuleProposal approved,<br/>new policy file written,<br/>old file untouched]
    H -->|reject| J[Proposal rejected<br/>or item dismissed]
```

- **Three states only.** A decision is `allow`, `deny`, or `escalate`. Policy loading and direct `Rule` construction reject any other outcome.
- **First match wins.** Rules are checked in order, and the first rule whose conditions all hold decides. Rule order is part of the policy, so a stricter rule can sit ahead of a broader one.
- **Fail-closed on no match.** If no rule matches, the result is `escalate` with reason `no_matching_rule` and an empty `matched_rule_ids` list. An uncovered case is never allowed by default.
- **Evidence on every decision.** Each decision records `outcome`, `reason`, `matched_rule_ids`, `policy_version`, the policy name, and `evidence`: the rules checked up to and including the deciding rule, with each condition's expected and actual values.
- **TaskContract** wraps a task ID, an action, and its details, evaluates them, and maps the outcome to a status: `allow` → `authorized`, `deny` → `blocked`, `escalate` → `review_required`. [`UniversalTaskContract`](#universal-task-contract) is a portable request shape for outside callers, adapted to `TaskContract`.
- **ReviewQueue** is an arrival-ordered queue, in memory or saved to a JSON file. It accepts only results with status `review_required` and rejects anything else. Each item can be decided once, given a rule, or rejected, and every action records the reviewer, reason, and time.
- **RuleProposal** records a human's suggested rule from a queued review item: the original decision, conditions, a proposed effect, and a reason. It can only be created from a `review_required` result. A reviewer approves or rejects it once with `approve()` or `reject()`, which record the reviewer, reason, and time. A proposer named in `proposed_by` cannot approve their own proposal. Neither call changes the active policy. `review add-rule` writes an approved rule to a new policy file when a reviewer runs it. [`examples/rule_proposal_example.py`](examples/rule_proposal_example.py) shows both.

The engine only evaluates. The calling application decides whether to honor the result; [`examples/agent_action_example.py`](examples/agent_action_example.py) shows an agent that proceeds only when authorized, queues escalated tasks, and stops denied ones.

### Decision record

Every decision includes:

- `outcome`: `allow`, `deny`, or `escalate`
- `reason`: the matching rule's reason, or `no_matching_rule`
- `matched_rule_ids`: the ID of the deciding rule, or an empty list when no rule matched
- `policy_version` and `policy` (the policy name)
- `evidence`: `evaluated_rules`, the rules checked up to and including the deciding rule. Each entry has `rule_id`, `matched`, and a `conditions` list where each condition records `path`, `expected`, `present`, `actual`, and `matched`.

A `TaskResult` from `TaskContract` contains the same fields, plus `task_id` and `status`.

## Usage

The commands below run from the project root. After `pip install .`, use the `policy-engine` command or plain `python3`. Without installing, prefix commands with `PYTHONPATH=src` and run the CLI as `python3 -m policy_engine`.

### Evaluating a policy (CLI and library)

The CLI takes a policy file and a request, given as inline JSON with `--context` or as a file with `--context-file` (the two cannot be combined). It prints the decision as JSON.

```bash
policy-engine evaluate examples/sample-policy.json \
    --context '{"user":{"role":"reader","suspended":true},"document":{"classification":"public"},"action":"read"}'
```

```console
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

With `--queue FILE`, an escalated decision is also added to a review queue file and the output gains a `review_item_id` (see [Handling escalations](#handling-escalations)). The CLI exits `0` when it produces a decision, whatever the outcome, and `2` on an input error such as malformed JSON, a non-object context, or a missing or invalid policy file:

```console
$ policy-engine evaluate examples/sample-policy.json --context '{bad'
policy-engine: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)
$ echo $?
2
```

From Python, load the policy once and evaluate as many requests as needed:

```python
from policy_engine import Policy, PolicyEngine

engine = PolicyEngine(Policy.from_json_file("examples/sample-policy.json"))
d = engine.evaluate({"user": {"role": "reader", "suspended": True}, "action": "read"})
print(d.outcome, d.reason, d.matched_rule_ids, d.policy_version)
```

```console
deny user_is_suspended ('deny-suspended-users',) 1.0
```

[`examples/run_examples.py`](examples/run_examples.py) prints one full decision for each outcome: `PYTHONPATH=src python3 examples/run_examples.py`.

### TaskContract

`TaskContract` packages a task ID, the requested action, and action details, then asks the engine to evaluate them. The result is a `TaskResult` with the decision, reason, matched rules, policy version, and evidence, plus a `status`: `allow` becomes `authorized`, `deny` becomes `blocked`, and `escalate` becomes `review_required`. The contract's own `task_id` and `action` override any fields with those names in `action_details`.

```python
from policy_engine import Policy, PolicyEngine, TaskContract

engine = PolicyEngine(Policy.from_json_file("examples/sample-policy.json"))
for task_id, details in [
    ("t1", {"user": {"role": "reader", "suspended": False}, "document": {"classification": "public"}}),
    ("t2", {"user": {"role": "reader", "suspended": True}}),
    ("t3", {"user": {"role": "guest", "suspended": False}}),
]:
    r = TaskContract(task_id=task_id, action="read", action_details=details).evaluate(engine)
    print(r.task_id, r.decision, "->", r.status)
```

```console
t1 allow -> authorized
t2 deny -> blocked
t3 escalate -> review_required
```

Full example: `PYTHONPATH=src python3 examples/task_contract_example.py`.

### Agent action flow

[`examples/agent_action_example.py`](examples/agent_action_example.py) shows how a calling agent can use the status: it proceeds only when the task is `authorized`, adds `review_required` tasks to a `ReviewQueue` and pauses, and stops `blocked` tasks. The engine does not enforce this; the caller does.

```bash
PYTHONPATH=src python3 examples/agent_action_example.py
```

```console
Agent paused; request sent to ReviewQueue.
Decision: escalate
Task status: review_required
Tasks in ReviewQueue: 1
```

### ReviewQueue

`ReviewQueue` holds evaluated tasks that need a person. It accepts only `TaskResult` items with status `review_required` and raises `ValueError` for any other status. It keeps tasks in the order they were added and exposes them as `queue.tasks`. By default it lives in memory; `save(path)` and `ReviewQueue.load(path)` keep it in a JSON file. See [Handling escalations](#handling-escalations) for the file format and the review commands.

```python
from policy_engine import Policy, PolicyEngine, ReviewQueue, TaskContract

engine = PolicyEngine(Policy.from_json_file("examples/sample-policy.json"))
queue = ReviewQueue()
queue.add(TaskContract("t3", "read", {"user": {"role": "guest"}}).evaluate(engine))

allowed = TaskContract("t1", "read", {"user": {"role": "reader"}}).evaluate(engine)
try:
    queue.add(allowed)
except ValueError as e:
    print("rejected:", e)
print([t.task_id for t in queue.tasks], len(queue))
```

```console
rejected: Only tasks with status 'review_required' can be queued.
['t3'] 1
```

Full example: `PYTHONPATH=src python3 examples/review_queue_example.py`.

Saved to a file, each queued item gets a stable ID, and review actions are recorded on it. Pass the request's `context` when adding, so a rule added later can be checked against the original request:

```python
import tempfile
from pathlib import Path

from policy_engine import Policy, PolicyEngine, ReviewQueue, TaskContract

engine = PolicyEngine(Policy.from_json_file("examples/sample-policy.json"))
details = {"user": {"role": "guest"}}
result = TaskContract("t3", "read", details).evaluate(engine)

path = Path(tempfile.mkdtemp()) / "review.json"
queue = ReviewQueue.load(path, missing_ok=True)
item = queue.add(result, context={**details, "task_id": "t3", "action": "read"})
queue.decide(item.item_id, "deny", reviewer="dana", reason="Guests need an account.")
queue.save()

saved = ReviewQueue.load(path).get(item.item_id)
print(saved.item_id, saved.status, saved.resolution["decision"], saved.resolution["reviewer"])
```

```console
esc-1 decided deny dana
```

### RuleProposal

A person reviewing a queued task can record a suggested rule with `RuleProposal.from_review_item()`. It takes a `review_required` result and keeps the original decision, the proposed conditions, a proposed effect (`allow`, `deny`, or `escalate`), and a reason. A new proposal has `status` `"pending"`. The optional `proposed_by` argument records who suggested the rule.

A reviewer then calls `approve(reviewer, reason)` or `reject(reviewer, reason)`. Either call records the reviewer, the reason, and a UTC timestamp (`reviewed_at`), and sets `status` to `"approved"` or `"rejected"`. Both arguments are required and must be non-empty. A proposal can be reviewed once: a second `approve` or `reject` raises `ValueError`, and so does an empty reviewer or reason, which leaves the proposal pending. If `proposed_by` is set, `approve()` also raises `ValueError` when the reviewer is the same person, compared ignoring case and surrounding or repeated whitespace. The proposer may still `reject()` their own proposal, which withdraws it and cannot put a rule into use. `to_dict()` includes `proposed_by` (`null` when not given).

Reviewing only records a decision. **Approving does not add the rule to any policy**, and nothing reloads the active policy. For an approved proposal, `to_policy_rule(rule_id)` returns the rule as a plain dict in the policy file format, so a person can paste it into the policy file, choose a new policy version, and test it. It raises `ValueError` for a proposal that is not approved. `to_dict()` includes `status` and a `review` object (`null` while pending).

```python
from policy_engine import Policy, PolicyEngine, ReviewQueue, RuleProposal, TaskContract

policy = Policy.from_json_file("examples/sample-policy.json")
queue = ReviewQueue()
queue.add(TaskContract("t3", "read", {"user": {"role": "guest"}}).evaluate(PolicyEngine(policy)))

proposal = RuleProposal.from_review_item(
    queue.tasks[0],
    conditions={"user.role": "guest", "action": "read"},
    proposed_effect="deny",
    reason="Guests have no approved access.",
    proposed_by="alice",
)
print(proposal.status, "proposed by", proposal.proposed_by)

try:
    proposal.approve("Alice", "Looks fine to me.")
except ValueError as e:
    print("self-approval refused:", e)

proposal.approve("bob", "Guests should not read without review.")
print(proposal.status, proposal.reviewer, "-", proposal.review_reason)

try:
    proposal.reject("carol", "Changed my mind.")
except ValueError as e:
    print("second review refused:", e)

print(proposal.to_policy_rule("deny-guest-reads"))
print("active policy rules:", len(policy.rules))
```

```console
pending proposed by alice
self-approval refused: A proposal cannot be approved by the person who proposed it.
approved bob - Guests should not read without review.
second review refused: Proposal is already approved; only a pending proposal can be reviewed.
{'id': 'deny-guest-reads', 'outcome': 'deny', 'reason': 'Guests have no approved access.', 'when': {'user.role': 'guest', 'action': 'read'}}
active policy rules: 3
```

[`examples/rule_proposal_example.py`](examples/rule_proposal_example.py) rejects one proposal and approves a narrower one, then checks that the active policy is unchanged: `PYTHONPATH=src python3 examples/rule_proposal_example.py`. The `reviewed_at` values differ on every run.

```console
{
  "rejected_proposal": {
    "status": "rejected",
    "review": {
      "reviewer": "reviewer-1",
      "reason": "The proposed rule is broader than this review's evidence.",
      "reviewed_at": "2026-12-14T03:11:53.121360+00:00"
    }
  },
  "approved_proposal": {
    "status": "approved",
    "review": {
      "reviewer": "reviewer-2",
      "reason": "Matches the evidence and keeps a person in the loop.",
      "reviewed_at": "2026-12-14T03:11:53.121417+00:00"
    }
  },
  "approved_rule_as_policy_json": {
    "id": "review-reader-restricted-reads",
    "outcome": "escalate",
    "reason": "Readers reading restricted documents need a person to decide.",
    "when": {
      "user.role": "reader",
      "document.classification": "restricted",
      "action": "read"
    }
  },
  "active_policy_unchanged": true,
  "active_policy_rule_count": 3
}
```

### Universal Task Contract

`UniversalTaskContract` is a portable request format for outside callers, with a request ID, requester identity (an object with an `id`), action type, action parameters, and context. It is part of the package (`policy_engine.universal_contract`). Load it with `from_mapping()`, `from_json()`, or `from_json_file()`, and turn it back into JSON-ready data with `to_dict()`. `to_task_contract()` adapts it to `TaskContract`: context first, then action parameters (which win on a shared key), plus the requester. `DecisionResponse.from_task_result()` wraps the result, and its `to_dict()` has the same fields as `TaskResult`.

Loading rejects unknown fields, so a request must contain only request data. [`examples/universal_task_contract.json`](examples/universal_task_contract.json) is a sample request. The response shape is described separately in [`examples/decision_response_format.json`](examples/decision_response_format.json).

```python
import json
from policy_engine import DecisionResponse, Policy, PolicyEngine, UniversalTaskContract

contract = UniversalTaskContract.from_json_file("examples/universal_task_contract.json")
task = contract.to_task_contract()
print(task.task_id, task.action, sorted(task.action_details))

engine = PolicyEngine(Policy.from_json_file("examples/sample-policy.json"))
response = DecisionResponse.from_task_result(task.evaluate(engine))
print(json.dumps({k: v for k, v in response.to_dict().items() if k != "evidence"}))
```

```console
request-001 read ['document', 'requester', 'user']
{"task_id": "request-001", "status": "review_required", "decision": "escalate", "reason": "restricted_document_needs_review", "matched_rule_ids": ["escalate-restricted-documents"], "policy_version": "1.0", "policy": "sample-access-policy"}
```

[`examples/universal_task_contract_example.py`](examples/universal_task_contract_example.py) loads the sample request through the package and prints the full response, evidence included:

```bash
PYTHONPATH=src python3 examples/universal_task_contract_example.py
```

The sample request is for a restricted document, so the response has `"status": "review_required"` and `"decision": "escalate"`.

## Handling escalations

The engine works on its own from files: no server, database, or app. `evaluate --queue` records each escalation in a review queue file, and a person handles each item with the `policy-engine review` commands:

| Command | What it does |
| --- | --- |
| `review list --queue FILE [--all]` | Pending items (or all items) with the reason, matched rule, and the request fields the policy checked. |
| `review show ID --queue FILE` | One item in full: decision, evidence, original request, proposals, and resolution. |
| `review decide ID --queue FILE --allow\|--deny --reviewer NAME --reason TEXT` | Allow or deny **this one request**. The policy does not change. |
| `review add-rule ID --queue FILE --policy POLICY --outcome allow\|deny\|escalate [--when JSON] --reviewer NAME --reason TEXT` | Approve a rule for this kind of request and write it to a **new** policy file. Options: `--rule-id`, `--rule-reason`, `--position N`, `--new-version V`, `--out PATH`, `--overwrite`, `--proposed-by NAME`. |
| `review propose ID --queue FILE --outcome ... [--when JSON] --proposed-by NAME --reason TEXT` | Optional: record a rule for someone else to approve (`add-rule`) or reject. |
| `review reject ID --queue FILE --reviewer NAME --reason TEXT` | Reject the item's pending proposal (the item stays open), or, if there is none, dismiss the item: it is closed with no decision and is never treated as allowed. |

Every action records the reviewer, the reason, and a UTC timestamp in the queue file. Nothing is applied automatically: a policy only changes when a reviewer runs `add-rule`, and even then the result is a new file. The agent keeps using the old policy until someone points it at the new one. All commands print JSON and exit `0` on success and `2` on an input error, such as an unknown item ID, an item that is already handled, an invalid policy, or an empty `when`; nothing is written when a command fails.

### Walkthrough

Copy the sample policy into a scratch folder and work there. Timestamps differ on every run, and the long `evidence` objects from `evaluate` are shortened here; everything else is the real output.

```bash
DEMO=$(mktemp -d)
cp examples/sample-policy.json "$DEMO/policy.json"
cd "$DEMO"
```

Three requests escalate, so they go into `review.json` as `esc-1` to `esc-3`. A request that is allowed or denied is not queued, and its `review_item_id` is `null`.

```console
$ policy-engine evaluate policy.json --queue review.json --task-id guest-read \
    --context '{"user":{"role":"guest","suspended":false},"document":{"classification":"public"},"action":"read"}'
{
  "outcome": "escalate",
  "reason": "no_matching_rule",
  "matched_rule_ids": [],
  "policy_version": "1.0",
  "policy": "sample-access-policy",
  "evidence": { "evaluated_rules": [ ... 3 rules, trimmed here ... ] },
  "review_item_id": "esc-1"
}
```

```console
$ policy-engine evaluate policy.json --queue review.json --task-id restricted-read \
    --context '{"user":{"role":"reader","suspended":false},"document":{"classification":"restricted"},"action":"read"}'
{
  "outcome": "escalate",
  "reason": "restricted_document_needs_review",
  "matched_rule_ids": [
    "escalate-restricted-documents"
  ],
  "policy_version": "1.0",
  "policy": "sample-access-policy",
  "evidence": { "evaluated_rules": [ ... 2 rules, trimmed here ... ] },
  "review_item_id": "esc-2"
}
```

```console
$ policy-engine evaluate policy.json --queue review.json --task-id reader-delete \
    --context '{"user":{"role":"reader","suspended":false},"document":{"classification":"public"},"action":"delete"}'
{
  "outcome": "escalate",
  "reason": "no_matching_rule",
  "matched_rule_ids": [],
  "policy_version": "1.0",
  "policy": "sample-access-policy",
  "evidence": { "evaluated_rules": [ ... 3 rules, trimmed here ... ] },
  "review_item_id": "esc-3"
}
```

See what is waiting. `checked_fields` are the request values the policy looked at:

```console
$ policy-engine review list --queue review.json
{
  "items": [
    {
      "id": "esc-1",
      "status": "pending",
      "created_at": "2026-12-14T03:43:49.670870+00:00",
      "task_id": "guest-read",
      "reason": "no_matching_rule",
      "matched_rule_ids": [],
      "policy": "sample-access-policy",
      "policy_version": "1.0",
      "checked_fields": {
        "user.suspended": false,
        "document.classification": "public",
        "user.role": "guest",
        "action": "read"
      },
      "missing_fields": [],
      "pending_proposal": false
    },
    {
      "id": "esc-2",
      "status": "pending",
      "created_at": "2026-12-14T03:43:49.726963+00:00",
      "task_id": "restricted-read",
      "reason": "restricted_document_needs_review",
      "matched_rule_ids": [
        "escalate-restricted-documents"
      ],
      "policy": "sample-access-policy",
      "policy_version": "1.0",
      "checked_fields": {
        "user.suspended": false,
        "document.classification": "restricted"
      },
      "missing_fields": [],
      "pending_proposal": false
    },
    {
      "id": "esc-3",
      "status": "pending",
      "created_at": "2026-12-14T03:43:49.785290+00:00",
      "task_id": "reader-delete",
      "reason": "no_matching_rule",
      "matched_rule_ids": [],
      "policy": "sample-access-policy",
      "policy_version": "1.0",
      "checked_fields": {
        "user.suspended": false,
        "document.classification": "public",
        "user.role": "reader",
        "action": "delete"
      },
      "missing_fields": [],
      "pending_proposal": false
    }
  ]
}
```

**Add a rule** for `esc-1`: guests may read public documents. The command writes `policy.v1.1.json`, re-evaluates the original request against it, and shows the new outcome. `policy.json` is not changed.

```console
$ policy-engine review add-rule esc-1 --queue review.json --policy policy.json \
    --outcome allow --when '{"user.role":"guest","action":"read","document.classification":"public"}' \
    --rule-reason guest_can_read_public --reviewer dana --reason "Guests may read public documents."
{
  "item_id": "esc-1",
  "status": "rule_added",
  "resolution": {
    "action": "add_rule",
    "reviewer": "dana",
    "reason": "Guests may read public documents.",
    "at": "2026-12-14T03:43:49.898202+00:00",
    "rule": {
      "id": "review-esc-1",
      "outcome": "allow",
      "reason": "guest_can_read_public",
      "when": {
        "user.role": "guest",
        "action": "read",
        "document.classification": "public"
      }
    },
    "position": 3,
    "policy_file": "policy.json",
    "old_version": "1.0",
    "new_policy_file": "policy.v1.1.json",
    "new_version": "1.1",
    "new_decision": {
      "outcome": "allow",
      "reason": "guest_can_read_public",
      "matched_rule_ids": [
        "review-esc-1"
      ],
      "policy_version": "1.1"
    }
  },
  "proposal": {
    "conditions": {
      "user.role": "guest",
      "action": "read",
      "document.classification": "public"
    },
    "proposed_effect": "allow",
    "reason": "guest_can_read_public",
    "proposed_by": null,
    "status": "approved",
    "review": {
      "reviewer": "dana",
      "reason": "Guests may read public documents.",
      "reviewed_at": "2026-12-14T03:43:49.898202+00:00"
    }
  }
}
```

The agent's next guest request, evaluated against the new file, is allowed by the new rule:

```console
$ policy-engine evaluate policy.v1.1.json --context '{"user":{"role":"guest","suspended":false},"document":{"classification":"public"},"action":"read"}'
{
  "outcome": "allow",
  "reason": "guest_can_read_public",
  "matched_rule_ids": [
    "review-esc-1"
  ],
  "policy_version": "1.1",
  "policy": "sample-access-policy",
  "evidence": { "evaluated_rules": [ ... 4 rules, trimmed here ... ] }
}
```

**Decide once** for `esc-2`: allow this request only. The restricted-document rule stays as it is.

```console
$ policy-engine review decide esc-2 --queue review.json --allow \
    --reviewer dana --reason "Approved for this audit only."
{
  "item_id": "esc-2",
  "status": "decided",
  "resolution": {
    "action": "decide",
    "decision": "allow",
    "reviewer": "dana",
    "reason": "Approved for this audit only.",
    "at": "2026-12-14T03:43:50.007815+00:00"
  },
  "proposal": null
}
```

**Reject** `esc-3`. It has no pending proposal, so the item is dismissed:

```console
$ policy-engine review reject esc-3 --queue review.json \
    --reviewer dana --reason "Agent test request; nothing to decide."
{
  "item_id": "esc-3",
  "status": "dismissed",
  "resolution": {
    "action": "dismiss",
    "reviewer": "dana",
    "reason": "Agent test request; nothing to decide.",
    "at": "2026-12-14T03:43:50.059889+00:00"
  },
  "proposal": null
}
```

Nothing is left to review, and the original policy sits next to the new one:

```console
$ policy-engine review list --queue review.json
{
  "items": []
}
```

```console
$ ls
policy.json
policy.v1.1.json
review.json
```

### How `add-rule` builds the new policy

- **Conditions.** `--when` sets the rule's conditions. Without it, the rule uses every request field the policy checked (the `checked_fields` shown by `review list`), which is narrow by design. An empty `when` is refused.
- **Position.** By default the rule goes directly before the rule that decides this request under the current policy, so it takes effect for this request while every rule above it keeps its priority. If no rule matches (as for `esc-1` above), it is appended at the end, so all existing rules, such as `deny-suspended-users`, still come first. `--position N` (0-based) overrides this.
- **Checks before writing.** The policy must be the one the item was escalated under (same name), the new policy must pass the normal loader checks (including the empty-`when` guard), and the new rule must decide the item's original request. If any check fails, nothing is written and the item stays pending.
- **Version.** Adding a rule bumps the minor version: `3` → `4`, `1.0` → `1.1`, `1.9` → `1.10`, `1.2.3` → `1.3.0`. Other formats need `--new-version`.
- **Output file.** The default is `<name>.v<new version>.json` next to the source policy, replacing an existing `.vX` suffix, so `policy.v1.1.json` becomes `policy.v1.2.json`. The command refuses to replace the source policy or any existing file unless `--overwrite` is given.
- **Rule ID and reason.** The rule ID defaults to `review-<ID>`. The rule's reason, which future decisions will report, is `--rule-reason`, or the review `--reason` if not given.
- **Two people.** With `review propose --proposed-by pat` followed by `review add-rule` (no `--outcome` or `--when`), the proposal is approved as recorded, and `pat` cannot approve it. `--proposed-by` on `add-rule` itself does the same check in one step.

### The review queue file

`review.json` is plain JSON: `format` (`"policy-engine-review-queue"`), `format_version` (`1`), `next_id`, and `items`. Each item has `id`, `created_at`, `status` (`pending`, `decided`, `rule_added`, or `dismissed`), `task` (the decision with its evidence), `context` (the original request), `policy_file` (as given to `evaluate`), `proposals`, and `resolution` (who did what, when, and why). Item IDs are never reused. Every save writes a temporary file in the same folder and moves it into place with `os.replace`, so a crash never leaves a half-written file. There is no locking, so run one command at a time against a queue file.

The same actions are available in Python on `ReviewQueue`: `decide()`, `propose()`, `add_rule()`, and `reject()`, plus `save()` and `ReviewQueue.load()`.

## Design decisions and tradeoffs

**Why three states only.** Binary allow/deny forces a default for cases the policy does not cover. A third state makes uncertainty explicit and routable: "we don't know" becomes a review item instead of a hidden allow or a silent block. Keeping the set to exactly three outcomes also keeps decisions easy to read, test, and audit.

**Why fail-closed.** An unmatched request means the policy has not said what to do. Defaulting to allow could approve an action nobody considered. Defaulting to deny is safer but hides gaps in the policy as ordinary refusals. Escalating sends the gap to a person, who can decide the case and, if it recurs, propose a rule.

**Why human-gated proposals.** If reviews updated the policy automatically, one mistaken review could change future decisions for every similar request. Proposals are separate records, so a policy change stays a deliberate, versioned decision, and approval is recorded with who approved it, why, and when. The cost is a manual step between an approval and a new rule.

**Compared with OPA and Cedar.** [Open Policy Agent](https://www.openpolicyagent.org/) (Rego) and [AWS Cedar](https://www.cedarpolicy.com/) are general-purpose authorization engines with expressive policy languages, tooling, and ecosystems, and they are the better fit for large or complex authorization needs. This project trades that expressiveness for a narrower primitive: exact-match rules, three fixed outcomes, fail-closed escalation, evidence attached to every decision, and a built-in review-to-proposal loop. It is meant to be embedded and read in full, not to replace a general policy engine.

### Limitations and risks

| Risk | What it means here | What the code does today |
| --- | --- | --- |
| **False sense of safety** | The engine only sees the fields in the context it is given. Wrong or missing context, or a caller that ignores the decision, can still lead to a wrong outcome. `allow` means "the policy permits this", not "this is safe". | Decisions carry evidence and the policy version so a reviewer can check what was actually evaluated. Conditions use exact equality only (Python `==`, so `true` also equals `1`); there are no ranges, patterns, or set checks. A rule with an empty or missing `when` is rejected when the policy loads, so a catch-all rule cannot be added by accident. |
| **Escalation fatigue** | Broad policies or noisy inputs can send too many items to review, and reviewers may start approving without reading. | The queue can be kept in a file and handled from the command line, and a reviewer can turn a recurring escalation into a rule with `review add-rule`, so the same case stops escalating. There are no priorities, deduplication, or notifications. The design position is that uncertain cases stay visible rather than being silently allowed to shrink the queue. |
| **Policy drift** | Rules go stale as needs change, and rule order affects outcomes. | Every decision records the policy version, and a policy must have a non-empty version. Proposals never apply themselves, and approval or rejection is recorded with the reviewer, reason, and time. `review add-rule` writes a new file with a bumped version and never edits the old one unless told to, and the queue file records which item led to which rule. There is no policy diffing or history beyond those files. |

Other current limits: policies are plain JSON with no schema beyond the loader's validation. The review queue is saved only in file mode (`--queue` or `save()`); an in-memory `ReviewQueue` is lost when the process ends. The queue file has no locking, so two commands writing it at the same moment can lose an update. The reviewer and `proposed_by` names are strings the caller supplies; the library does not authenticate anyone, and anyone who can edit the queue or policy files can change them. When `proposed_by` is given, self-approval is refused, but if it is left out, the library cannot tell who proposed the rule. Name matching is textual, so `alice` and `alice@example.com` count as different people.

## Project layout

```
src/policy_engine/
  engine.py          Policy and rule validation, evaluation, decision evidence
  task_contract.py   TaskContract and TaskResult (authorized / blocked / review_required)
  review_queue.py    ReviewQueue and ReviewItem: in memory or a JSON file, with review actions
  policy_update.py   Version bump, rule placement, and new policy files for add-rule
  _files.py          Atomic JSON writes
  rule_proposal.py   Human-authored proposals that never change the active policy
  universal_contract.py  UniversalTaskContract and DecisionResponse for outside callers
  cli.py             Command-line interface (policy-engine / python -m policy_engine)
examples/
  sample-policy.json, document-access.json
  run_examples.py, task_contract_example.py, agent_action_example.py,
  review_queue_example.py, rule_proposal_example.py,
  universal_task_contract.json, decision_response_format.json,
  universal_task_contract_example.py
tests/               unittest tests for the engine, CLI, task contract, review queue,
                     review workflow and review CLI, proposals, and universal contract
.github/workflows/tests.yml   CI on Python 3.11, 3.12, and 3.13
```

Each example is shown with its run command in [Usage](#usage).

## Running the tests

The tests use only the standard library (`unittest`). From the project root:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

This runs 107 tests (`OK (skipped=1)`; the skipped test checks the installed `policy-engine` console script and is skipped when it is not on `PATH`). CI runs the same suite on Python 3.11, 3.12, and 3.13.

## Further reading

- [DESIGN_NOTES.md](DESIGN_NOTES.md): system boundaries, why unmatched cases escalate, the review-to-proposal loop, and the main risks.
- [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md): components, how they connect, and a file-by-file index.
- [LICENSE](LICENSE): MIT.
