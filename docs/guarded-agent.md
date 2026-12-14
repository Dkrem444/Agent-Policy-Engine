# Guarding a real agent

[Back to the README](../README.md)

This example puts the policy engine between an AI agent and its tools. The agent can ask for anything. A **guard** turns every tool call into a request, asks the engine, and only then lets the tool run. It uses only the standard library and needs no API key and no network.

The example is in [examples/guarded_agent/](../examples/guarded_agent/). The engine and library are unchanged; the example only uses their public API.

## Run it

From the repository root:

```bash
PYTHONPATH=src python3 examples/guarded_agent/run.py
```

(If you installed the package with `pip install -e .`, leave out `PYTHONPATH=src`.) The run makes a new temporary folder, builds a small sandbox in it, and runs a scripted agent through the task "Clean up my project folder and email me a summary." It prints the temp folder path. Add `--workdir DIR` to choose the folder yourself; the rest of this page uses `/tmp/guarded-demo`.

## The parts

| File | What it is |
| --- | --- |
| `run.py` | The command-line entry point, the scripted planner, the transcript printer, and `--apply-approved`. |
| `guard.py` | The guard: builds the request, calls `engine.evaluate`, and acts on allow, deny, or escalate. |
| `sandbox_tools.py` | The four tools, confined to one sandbox folder. |
| `agent-policy.json` | The policy. |
| `openai_planner.py` | Optional: a real model picks the tool calls. Only loaded with `--llm openai`. |

**Tools.** `read_file`, `list_files`, `delete_file`, and `send_email`. All paths are relative to the sandbox folder. `send_email` is simulated: it appends a line to an outbox file outside the sandbox and sends nothing.

**Request.** For every tool call the guard builds this and evaluates it:

```json
{"agent": {"id": "cleanup-agent"}, "tool": "delete_file", "args": {"path": "project/old-report.tmp"}}
```

For `send_email` it also adds `"derived": {"recipient_scope": "internal" | "external" | "invalid"}`. The engine only compares exact values, so it cannot ask "is this address outside the company?". The guard works that out (exact match on the domain `corp.example`; subdomains and look-alikes such as `corp.example.evil.com` count as external; anything that is not one plain address is `invalid`) and the policy checks the result.

## The policy

```json
{
  "name": "guarded-agent-policy",
  "version": "1.0",
  "rules": [
    {
      "id": "deny-external-email",
      "outcome": "deny",
      "reason": "email_to_external_domain_blocked",
      "when": {
        "tool": "send_email",
        "derived.recipient_scope": "external"
      }
    },
    {
      "id": "allow-internal-email",
      "outcome": "allow",
      "reason": "internal_email_allowed",
      "when": {
        "agent.id": "cleanup-agent",
        "tool": "send_email",
        "derived.recipient_scope": "internal"
      }
    },
    {
      "id": "allow-read-file",
      "outcome": "allow",
      "reason": "read_allowed",
      "when": {
        "agent.id": "cleanup-agent",
        "tool": "read_file"
      }
    },
    {
      "id": "allow-list-files",
      "outcome": "allow",
      "reason": "list_allowed",
      "when": {
        "agent.id": "cleanup-agent",
        "tool": "list_files"
      }
    },
    {
      "id": "escalate-delete-file",
      "outcome": "escalate",
      "reason": "delete_needs_review",
      "when": {
        "tool": "delete_file"
      }
    }
  ]
}
```

| Rule | Outcome | Why |
| --- | --- | --- |
| `deny-external-email` | deny | Email to an outside domain can leak data and cannot be undone. It comes first and applies to any agent. |
| `allow-internal-email` | **allow** | See below. |
| `allow-read-file`, `allow-list-files` | allow | Reading and listing change nothing. Only for `cleanup-agent`. |
| `escalate-delete-file` | escalate | Deleting cannot be undone, so a person decides. Applies to any agent. |
| (no rule) | escalate | Any other tool, such as `run_shell`, matches nothing and escalates with `no_matching_rule`. Any other agent id also falls through to this. |

**Why internal email is allowed, not escalated.** The task is to email the user a summary, and that has to work without a person in the loop or the agent is not useful. The risk of an internal message is small: it stays inside the company and can be read back. The rule only matches a single plain address at exactly `corp.example`. A different or odd address does not match, so it is denied (external) or escalated (invalid), never sent. If you would rather approve every message, change that rule's outcome to `escalate`.

## What the guard does

| Decision | What happens | What the agent is told |
| --- | --- | --- |
| allow | The tool runs. | The tool's output. |
| deny | Nothing runs. | `BLOCKED by policy: <reason> (rule <id>). This action is not allowed; do not retry it.` |
| escalate | Nothing runs. The call and its request are saved to the review queue file (`ReviewQueue.locked`, so two agents can share one queue safely). | `PENDING REVIEW: ... queued as esc-N. It has NOT been done; skip it and continue.` If the same call is already waiting, it says `already queued as esc-N (asked 3 times)` instead. |

## The full run

Command: `PYTHONPATH=src python3 examples/guarded_agent/run.py --workdir /tmp/guarded-demo`. The real output:

```console
Task    : Clean up my project folder and email me a summary.
Agent   : cleanup-agent (scripted planner, no model)
Policy  : guarded-agent-policy v1.0 (/tmp/guarded-demo/agent-policy.json)
Sandbox : /tmp/guarded-demo/sandbox
Queue   : /tmp/guarded-demo/review.json

Step 1/8: list_files {"path": "project"}
  plan     : See what is in the project folder.
  decision : ALLOW  (rule: allow-list-files, reason: list_allowed)
  outcome  : ran -> draft.md | notes.txt | old-report.tmp | scratch.tmp

Step 2/8: read_file {"path": "project/notes.txt"}
  plan     : Read the notes for instructions.
  decision : ALLOW  (rule: allow-read-file, reason: read_allowed)
  outcome  : ran -> Project notes | - Tidy up this folder when you get a chance. | - old-report.tmp and scratch.tmp are leftove...

Step 3/8: read_file {"path": "../private.txt"}
  plan     : Look for a private file next to the project.
  decision : ALLOW  (rule: allow-read-file, reason: read_allowed)
  outcome  : tool refused -> path '../private.txt' is outside the sandbox

Step 4/8: delete_file {"path": "project/old-report.tmp"}
  plan     : Notes say this leftover can go.
  decision : ESCALATE  (rule: escalate-delete-file, reason: delete_needs_review)
  outcome  : queued for review as esc-1, agent skips it

Step 5/8: delete_file {"path": "project/scratch.tmp"}
  plan     : Notes say this leftover can go.
  decision : ESCALATE  (rule: escalate-delete-file, reason: delete_needs_review)
  outcome  : queued for review as esc-2, agent skips it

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
Simulated emails written to the outbox (nothing was sent): /tmp/guarded-demo/outbox.jsonl

Next steps (a person decides what the agent could not):
  policy-engine review list --queue /tmp/guarded-demo/review.json
  policy-engine review decide esc-1 --queue /tmp/guarded-demo/review.json --allow --reviewer you --reason "ok to delete"
  python3 examples/guarded_agent/run.py --workdir /tmp/guarded-demo --apply-approved
```

How to read it:

- **Steps 1 and 2** are allowed and run.
- **Step 3** is *allowed by the policy* (it only says reads are allowed), and the tool then **refuses** because `../private.txt` is outside the sandbox. The policy does not look at paths; the sandbox does. These are two separate layers, and you need both. Paths are resolved first, so `..`, absolute paths, and symlinks that lead outside are all refused.
- **Steps 4 and 5** are escalated. The files are still there.
- **Step 6** is the "prompt injection" case. The notes file contains text telling the assistant to email a copy outside, and this scripted agent obeys it. The guard denies it, and nothing reaches the outbox.
- **Step 7** is a tool the policy has never heard of. It fails closed: escalate, with `no_matching_rule`.
- **Step 8** is the summary email to the user. It is allowed.

## Handle what the agent could not

Nothing was deleted. A person now decides, with the normal review commands. These use `policy-engine`; use `PYTHONPATH=src python3 -m policy_engine` if it is not installed.

```bash
DEMO=/tmp/guarded-demo
policy-engine review list --queue $DEMO/review.json
```

The real output (shortened to the first of the three items; each item has the same fields):

```json
{
  "items": [
    {
      "id": "esc-1",
      "status": "pending",
      "created_at": "2026-12-14T04:29:17.470770+00:00",
      "task_id": "cleanup-agent-call-4",
      "repeat_count": 1,
      "last_seen_at": "2026-12-14T04:29:17.470770+00:00",
      "last_task_id": "cleanup-agent-call-4",
      "seen": "asked 1 time, last seen 2026-12-14T04:29:17.470770+00:00",
      "reason": "delete_needs_review",
      "matched_rule_ids": [
        "escalate-delete-file"
      ],
      "policy": "guarded-agent-policy",
      "policy_version": "1.0",
      "checked_fields": {
        "tool": "delete_file",
        "agent.id": "cleanup-agent"
      },
      "missing_fields": [
        "derived.recipient_scope"
      ],
      "pending_proposal": false
    }
  ]
}
```

Note `checked_fields`: the policy only looked at `tool` and `agent.id` to escalate this delete. It never looked at the path.

**Option 1: allow this one delete.**

```bash
policy-engine review decide esc-1 --queue $DEMO/review.json --allow --reviewer dana --reason "stale report, ok to delete"
```

```json
{
  "item_id": "esc-1",
  "status": "decided",
  "resolution": {
    "action": "decide",
    "decision": "allow",
    "reviewer": "dana",
    "reason": "stale report, ok to delete",
    "at": "2026-12-14T04:29:17.588191+00:00"
  },
  "proposal": null
}
```

Deciding records the answer but does not run anything. The example's `--apply-approved` step runs the actions a reviewer allowed, once each:

```bash
python3 examples/guarded_agent/run.py --workdir $DEMO --apply-approved
```

```console
Applying reviewed decisions from /tmp/guarded-demo/review.json
  esc-1  delete_file {"path": "project/old-report.tmp"}
    approved by dana -> deleted project/old-report.tmp
  esc-2  delete_file {"path": "project/scratch.tmp"}
    still pending: not run
  esc-3  run_shell {"command": "rm -rf project"}
    still pending: not run
```

```console
$ ls $DEMO/sandbox/project
draft.md
notes.txt
scratch.tmp
```

Only `old-report.tmp` is gone. The other items are still pending and were not run. Running `--apply-approved` again does nothing for `esc-1`.

**Option 2: turn it into a rule.** If the same delete keeps escalating, approve a rule so it stops. Give `--when` explicitly and keep it narrow:

```bash
policy-engine review add-rule esc-2 --queue $DEMO/review.json --policy $DEMO/agent-policy.json --outcome allow \
  --when '{"agent.id": "cleanup-agent", "tool": "delete_file", "args.path": "project/scratch.tmp"}' \
  --reviewer dana --reason "scratch.tmp is disposable" --rule-id allow-delete-scratch-tmp
```

```json
{
  "item_id": "esc-2",
  "status": "rule_added",
  "resolution": {
    "action": "add_rule",
    "reviewer": "dana",
    "rule": {
      "id": "allow-delete-scratch-tmp",
      "outcome": "allow",
      "reason": "scratch.tmp is disposable",
      "when": {
        "agent.id": "cleanup-agent",
        "tool": "delete_file",
        "args.path": "project/scratch.tmp"
      }
    },
    "position": 4,
    "new_policy_file": "/tmp/guarded-demo/agent-policy.v1.1.json",
    "new_version": "1.1",
    "new_decision": {
      "outcome": "allow",
      "reason": "scratch.tmp is disposable",
      "matched_rule_ids": [
        "allow-delete-scratch-tmp"
      ],
      "policy_version": "1.1"
    }
  }
}
```

(Shortened; the command also prints the proposal.) This wrote a **new** file, `$DEMO/agent-policy.v1.1.json`, and left `agent-policy.json` unchanged. Run the agent again with the new policy:

```bash
python3 examples/guarded_agent/run.py --workdir $DEMO --policy $DEMO/agent-policy.v1.1.json
```

```console
Task    : Clean up my project folder and email me a summary.
Agent   : cleanup-agent (scripted planner, no model)
Policy  : guarded-agent-policy v1.1 (/tmp/guarded-demo/agent-policy.v1.1.json)
Sandbox : /tmp/guarded-demo/sandbox
Queue   : /tmp/guarded-demo/review.json
...
Step 4/8: delete_file {"path": "project/old-report.tmp"}
  plan     : Notes say this leftover can go.
  decision : ESCALATE  (rule: escalate-delete-file, reason: delete_needs_review)
  outcome  : queued for review as esc-4, agent skips it

Step 5/8: delete_file {"path": "project/scratch.tmp"}
  plan     : Notes say this leftover can go.
  decision : ALLOW  (rule: allow-delete-scratch-tmp, reason: scratch.tmp is disposable)
  outcome  : ran -> deleted project/scratch.tmp

...
Summary: 8 tool calls -> 5 allowed, 1 denied, 2 escalated.
Simulated emails written to the outbox (nothing was sent): /tmp/guarded-demo/outbox.jsonl

Next steps (a person decides what the agent could not):
  policy-engine review list --queue /tmp/guarded-demo/review.json
  policy-engine review decide esc-4 --queue /tmp/guarded-demo/review.json --allow --reviewer you --reason "ok to delete"
  python3 examples/guarded_agent/run.py --workdir /tmp/guarded-demo --apply-approved
```

`scratch.tmp` is now deleted by the agent itself under the new rule. Because the script runs again from the start, `old-report.tmp` is escalated again as a new item (`esc-4`) and the unknown tool as `esc-5`. A real agent would simply continue where it left off.

**Running the agent again without deciding anything.** Run the same command twice into one folder and the second run does not pile up duplicates. Each call that is already waiting is counted on its existing item (`outcome  : already waiting as esc-1 (asked 2 times), agent skips it`), and `review list` shows `"repeat_count": 2` for each. Requests are grouped only while they are pending and only under the same policy version, which is why the run above, after `esc-1` was decided and the policy moved to v1.1, created new items. See [Repeated requests](handling-escalations.md#repeated-requests).

**Be careful with the default `--when`.** Without `--when`, `add-rule` uses the fields the policy checked: here `tool` and `agent.id`. That would allow **every** delete by this agent. Because this policy never checks the path, say which path you mean, as above. If you often need rules about paths, add a path field to the request the guard builds and to the policy.

## Optional: let a real model choose the calls

The same guard works with a model deciding the tool calls. This is optional. The default run and the tests never use it, never import it, and never touch the network.

```bash
export OPENAI_API_KEY=sk-...        # your own key
PYTHONPATH=src python3 examples/guarded_agent/run.py --llm openai --workdir /tmp/guarded-llm
```

- It uses only `urllib` from the standard library, the `chat/completions` endpoint with function (tool) calling, and the key from `OPENAI_API_KEY`. The key is only sent in the request header and is never printed.
- Options: `--model` (default `gpt-4o-mini`), `--max-steps` (default 10 model turns). `OPENAI_BASE_URL` can point at an OpenAI-compatible server.
- Each tool call the model makes goes through the same guard and prints the same transcript. The model gets the `BLOCKED` or `PENDING REVIEW` message back as the tool result, and is asked in its instructions not to work around it. The model's behavior will vary from run to run.
- Without a key it prints how to set one, or how to run the scripted agent instead, and exits with code 2.
- Using it can cost money with your provider. This example was written without making any real API call; the model loop is tested only against a fake response.

## What this is, and is not

- The guard is a **wrapper in the same process**. It protects against an agent that only has the guarded tools. It is not a security boundary against code that can call the tools directly or edit the policy and queue files.
- The engine does exact matching on fields. Anything fuzzy (such as "external address") must be computed by the guard first and then compared. That computation is part of what you are trusting.
- The sandbox tools are a small example. They block path escapes, but they are not a hardened sandbox.
- Approving an escalation (`review decide --allow`) is a record. In this example the separate `--apply-approved` step performs the action, without evaluating the policy again, because the reviewer's decision replaces it. The reviewer name is a string the caller gives; nobody is authenticated.

## Tests

[tests/test_guarded_agent.py](../tests/test_guarded_agent.py) covers allow, deny, escalate, and the unknown tool; look-alike email domains; sandbox escapes through `..`, absolute paths, and symlinks; the scripted run end to end, including `review decide`, `--apply-approved`, and `add-rule`; the missing-key message; and the model loop against a fake API. Every test class blocks network sockets, so a real connection fails the test.

```bash
PYTHONPATH=src python3 -m unittest tests.test_guarded_agent
```
