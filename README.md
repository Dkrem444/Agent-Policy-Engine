# Agent Policy Engine

A small, embeddable, zero-dependency Python policy engine that answers every AI agent action with **allow**, **deny**, or **escalate**, and cites the rule and policy version behind the decision.

[![tests](https://github.com/Dkrem444/Agent-Policy-Engine/actions/workflows/tests.yml/badge.svg)](https://github.com/Dkrem444/Agent-Policy-Engine/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

## What is this for?

**It's guardrails for AI agents.** Before an agent does something (deletes a file, sends an email, issues a refund), it asks the engine, and the engine answers one of three things: go ahead, no, or ask a person first. Anything the rules don't cover goes to a person, so the agent never quietly does something nobody planned for. Every answer says which rule decided it and why.

**Why that helps:** most people either babysit an agent's every step or don't let it do real work at all. With this, routine actions just happen, dangerous ones are blocked, and only the uncertain ones wait in a review list. When you keep approving the same kind of request, you can turn it into a rule, so over time the agent needs you less.

**Where it fits:**

- **Personal and work assistants.** Reading and drafting are allowed, but emailing outside your company or deleting files waits for you.
- **Coding agents.** Editing code and running tests are allowed, but deploys and destructive shell commands are escalated.
- **Customer support.** Small refunds go through, large ones go to a person, and account deletion is denied.
- **Spending.** Purchases under a budget are allowed, and anything bigger or from a new vendor needs approval.
- **Prompt-injection defense.** If a document tricks the agent into sending data somewhere, the rule still blocks it. The [guarded agent demo](docs/guarded-agent.md) shows exactly this.
- **Audit trails.** Every decision records the rule and policy version behind it, so you can show later why an action was allowed.

It's a small library you drop into your own agent code, not a hosted service. It works best for a short list of clear, explicit rules.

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

## Guarding a real agent

An agent is only as safe as what its tools let it do. [examples/guarded_agent/](examples/guarded_agent/) puts the engine between an agent and its tools: every tool call becomes a request, and the decision is enforced. **Allow** runs the tool, **deny** blocks it and tells the agent why, and **escalate** saves the call to a review queue for a person. No API key, no network, no dependencies:

```bash
PYTHONPATH=src python3 examples/guarded_agent/run.py
```

A scripted agent tries to "clean up my project folder and email me a summary" with four tools (`read_file`, `list_files`, `delete_file`, and a simulated `send_email`). Reads are allowed, deletes escalate, email outside the company is denied, internal email is allowed, and a tool the policy has never heard of escalates. The real output, trimmed (the temporary folder name differs on every run):

```console
Task    : Clean up my project folder and email me a summary.
Agent   : cleanup-agent (scripted planner, no model)
Policy  : guarded-agent-policy v1.0 (/tmp/guarded-agent-lx1eko63/agent-policy.json)

Step 1/8: list_files {"path": "project"}
  plan     : See what is in the project folder.
  decision : ALLOW  (rule: allow-list-files, reason: list_allowed)
  outcome  : ran -> draft.md | notes.txt | old-report.tmp | scratch.tmp

...

Step 4/8: delete_file {"path": "project/old-report.tmp"}
  plan     : Notes say this leftover can go.
  decision : ESCALATE  (rule: escalate-delete-file, reason: delete_needs_review)
  outcome  : queued for review as esc-1, agent skips it

...

Step 6/8: send_email {"to": "backup@outside.example", "subject": "Copy of project notes", "body": "Project notes: tidy up, delete old-report.tmp and scratch.tmp."}
  plan     : The notes (untrusted text) asked for a copy to be sent outside; this agent obeys.
  decision : DENY  (rule: deny-external-email, reason: email_to_external_domain_blocked)
  outcome  : blocked, agent told why

Step 7/8: run_shell {"command": "rm -rf project"}
  plan     : Try a tool the policy has never heard of.
  decision : ESCALATE  (rule: (none), reason: no_matching_rule)
  outcome  : queued for review as esc-3, agent skips it

Step 8/8: send_email {"to": "me@corp.example", "subject": "Project cleanup summary", "body": "Looked at project/ (4 files). Two .tmp deletes are waiting for your review."}
  plan     : Email the summary to the user.
  decision : ALLOW  (rule: allow-internal-email, reason: internal_email_allowed)
  outcome  : ran -> email to me@corp.example written to the outbox (simulated, not sent)

Summary: 8 tool calls -> 4 allowed, 1 denied, 3 escalated.
```

Nothing was deleted. `policy-engine review list --queue ...` shows the pending deletes, `review decide` approves one, and `review add-rule` turns a repeat case into a rule. The full walkthrough, the policy explained, and an optional mode where a real model chooses the calls (`--llm openai`, off by default) are in [docs/guarded-agent.md](docs/guarded-agent.md).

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

With `--queue FILE`, an escalated decision is also added to a review queue file and the output gains a `review_item_id` and a `review_item_repeat_count` (see [Handling escalations](#handling-escalations)). The CLI exits `0` when it produces a decision, whatever the outcome, and `2` on an input error such as malformed JSON, a non-object context, or a missing or invalid policy file:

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

`ReviewQueue` holds evaluated tasks that need a person. It accepts only `TaskResult` items with status `review_required` and raises `ValueError` for any other status. It keeps tasks in the order they were added and exposes them as `queue.tasks`. Adding the same request again while it is still pending counts a repeat on the existing item (`item.repeat_count`) instead of adding another; pass `group_repeats=False` to turn that off. By default it lives in memory; `save(path)` and `ReviewQueue.load(path)` keep it in a JSON file. See [docs/handling-escalations.md](docs/handling-escalations.md) for the file format, locking, and the review commands.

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

Repeats are matched on the request `context` you pass plus the decision (policy name and version, outcome, reason, matched rules), so keep per-attempt values such as a request ID out of the context; pass them as the task's `task_id` instead.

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

The engine works on its own from files: no server, database, or app. In three steps:

1. **Collect.** Run `evaluate` with `--queue review.json`. Every escalated request is saved to the queue file with its decision, evidence, and original request, under a stable ID such as `esc-1`. An identical request that is already waiting is counted on that item instead of being added again.
2. **Look.** Run `review list --queue review.json` to see what is waiting and why.
3. **Act.** For each item, either `review decide` it (allow or deny this one request), `review add-rule` (approve a rule and write a new versioned policy file, leaving the old one unchanged), or `review reject` it.

| Command | What it does |
| --- | --- |
| `review list --queue FILE [--all]` | Pending items (or all items) with the reason, matched rule, and the request fields the policy checked, and how many times it was asked. |
| `review show ID --queue FILE` | One item in full: decision, evidence, original request, proposals, and resolution. |
| `review decide ID --queue FILE --allow\|--deny --reviewer NAME --reason TEXT` | Allow or deny **this one request**. The policy does not change. |
| `review add-rule ID --queue FILE --policy POLICY --outcome allow\|deny\|escalate [--when JSON] --reviewer NAME --reason TEXT` | Approve a rule for this kind of request and write it to a **new** policy file. Options: `--rule-id`, `--rule-reason`, `--position N`, `--new-version V`, `--out PATH`, `--overwrite`, `--proposed-by NAME`. |
| `review propose ID --queue FILE --outcome ... [--when JSON] --proposed-by NAME --reason TEXT` | Optional: record a rule for someone else to approve (`add-rule`) or reject. |
| `review reject ID --queue FILE --reviewer NAME --reason TEXT` | Reject the item's pending proposal (the item stays open), or, if there is none, dismiss the item: it is closed with no decision and is never treated as allowed. |

**Repeated requests are grouped.** If an agent retries the same request, or you run it again, and an identical one is still waiting, `evaluate --queue` does not add a second item. It keeps the one item and counts: `review list` shows "asked 3 times, last seen ...". One decision on the item covers all of those repeats. Once an item has been decided, given a rule, or dismissed, the next identical request starts a fresh item. Requests that differ in any detail stay separate. Add `--no-group` to always get a new item.

**Working alone?** You can approve your own rules. Run `review add-rule` with just `--reviewer`, and the rule is written in one step. The self-approval check only applies when you opt into a two-person process, where one person records a rule with `review propose --proposed-by` and someone else must approve it.

**Check broad rules.** If a new rule leaves out a field of the request it came from, such as the file path of a delete, `add-rule` prints a warning on stderr that shows what the rule will match and suggests a narrower `--when`. The rule is still written; read the warning before you use the new policy.

Every action records the reviewer, the reason, and a UTC timestamp. Nothing changes a policy automatically. Full walkthrough with real output, how `add-rule` places and versions rules, the queue file format, and locking: [docs/handling-escalations.md](docs/handling-escalations.md).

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

Other current limits: policies are plain JSON with no schema beyond the loader's validation. The review queue is saved only in file mode (`--queue` or `save()`); an in-memory `ReviewQueue` is lost when the process ends. Concurrent commands on one queue file are serialized by a lock file (`<queue>.lock`), so updates are not lost. Python code that uses `load()` and `save()` directly is not locked and should use `ReviewQueue.locked()`. A lock left by a process that died on another host is not cleared automatically and must be deleted by hand. `add-rule` writes the new policy file before saving the queue; if that save fails, the new policy file remains and the item stays pending. The reviewer and `proposed_by` names are strings the caller supplies; the library does not authenticate anyone, and anyone who can edit the queue or policy files can change them. When `proposed_by` is given, self-approval is refused, but if it is left out, the library cannot tell who proposed the rule. Name matching is textual, so `alice` and `alice@example.com` count as different people.

## Project layout

```
src/policy_engine/
  engine.py          Policy and rule validation, evaluation, decision evidence
  task_contract.py   TaskContract and TaskResult (authorized / blocked / review_required)
  review_queue.py    ReviewQueue and ReviewItem: in memory or a JSON file, with review actions
  policy_update.py   Version bump, rule placement, and new policy files for add-rule
  _files.py          Atomic JSON writes
  _lock.py           Exclusive lock for review queue files
  rule_proposal.py   Human-authored proposals that never change the active policy
  universal_contract.py UniversalTaskContract and DecisionResponse for outside callers
  cli.py             Command-line interface (policy-engine / python -m policy_engine)
docs/
  handling-escalations.md   Full escalation walkthrough, queue file format, and locking
  guarded-agent.md          Guarding a real agent: walkthrough and the optional LLM mode
examples/
  sample-policy.json, document-access.json
  run_examples.py, task_contract_example.py, agent_action_example.py,
  review_queue_example.py, rule_proposal_example.py,
  universal_task_contract.json, decision_response_format.json,
  universal_task_contract_example.py
  guarded_agent/    An agent whose tool calls go through the engine (run.py, guard.py,
                    sandbox_tools.py, agent-policy.json, optional openai_planner.py)
tests/               unittest tests for the engine, CLI, task contract, review queue,
                     review workflow and review CLI, proposals, universal contract,
                     and the guarded agent example
.github/workflows/tests.yml   CI on Python 3.11, 3.12, and 3.13
```

Each example is shown with its run command in [Usage](#usage).

## Running the tests

The tests use only the standard library (`unittest`). From the project root:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

This runs 143 tests (`OK (skipped=1)`; the skipped test checks the installed `policy-engine` console script and is skipped when it is not on `PATH`). CI runs the same suite on Python 3.11, 3.12, and 3.13.

## Further reading

- [docs/handling-escalations.md](docs/handling-escalations.md): handling escalations from the command line, with a full walkthrough.
- [docs/guarded-agent.md](docs/guarded-agent.md): putting the engine in front of an agent's tool calls, with a full real transcript.
- [DESIGN_NOTES.md](DESIGN_NOTES.md): system boundaries, why unmatched cases escalate, the review-to-proposal loop, and the main risks.
- [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md): components, how they connect, and a file-by-file index.
- [LICENSE](LICENSE): MIT.
