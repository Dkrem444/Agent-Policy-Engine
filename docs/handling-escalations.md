# Handling escalations

[Back to the README](../README.md)

The engine works on its own from files: no server, database, or app. `evaluate --queue FILE [--task-id ID] [--no-group]` records each escalation in a review queue file, and a person handles each item with the `policy-engine review` commands:

| Command | What it does |
| --- | --- |
| `review list --queue FILE [--all]` | Pending items (or all items) with the reason, matched rule, the request fields the policy checked, and how often it was asked (`repeat_count`, `last_seen_at`, and a readable `seen` line such as `asked 3 times, last seen ...`). |
| `review show ID --queue FILE` | One item in full: decision, evidence, original request, proposals, resolution, and the same repeat count and `seen` line. |
| `review decide ID --queue FILE --allow\|--deny --reviewer NAME --reason TEXT` | Allow or deny **this one request**. The policy does not change. |
| `review add-rule ID --queue FILE --policy POLICY --outcome allow\|deny\|escalate [--when JSON] --reviewer NAME --reason TEXT` | Approve a rule for this kind of request and write it to a **new** policy file. Options: `--rule-id`, `--rule-reason`, `--position N`, `--new-version V`, `--out PATH`, `--overwrite`, `--proposed-by NAME`. |
| `review propose ID --queue FILE --outcome ... [--when JSON] --proposed-by NAME --reason TEXT` | Optional: record a rule for someone else to approve (`add-rule`) or reject. |
| `review reject ID --queue FILE --reviewer NAME --reason TEXT` | Reject the item's pending proposal (the item stays open), or, if there is none, dismiss the item: it is closed with no decision and is never treated as allowed. |

Every action records the reviewer, the reason, and a UTC timestamp in the queue file. Nothing is applied automatically: a policy only changes when a reviewer runs `add-rule`, and even then the result is a new file. The agent keeps using the old policy until someone points it at the new one. All commands print JSON and exit `0` on success and `2` on an input error, such as an unknown item ID, an item that is already handled, an invalid policy, or an empty `when`; nothing is written when a command fails.

## Repeated requests

An agent that retries, or a script you run again, often sends the same request more than once. Instead of a pile of identical items, the queue keeps **one pending item and counts the repeats**.

```console
$ policy-engine evaluate policy.json --queue review.json --task-id retry-2 --context '{...same request...}' > /dev/null
Note: identical to pending item esc-1, so no new item was created (asked 2 times, last seen 2026-12-14T06:57:33.303482+00:00).
```

The decision is printed as usual, with `"review_item_id": "esc-1"` and `"review_item_repeat_count": 2` added (the count is `null` for a request that is not escalated). The note goes to stderr, so stdout stays plain JSON.

**What counts as the same request.** Two escalations are the same when the canonical JSON (keys sorted, so key order never matters) of all of these match:

- the original request `context` (every field and value; `false` and `0` are different),
- the policy name and policy version,
- the outcome, reason, and matched rule IDs.

The task ID, the evidence (which follows from the context and policy), and the policy file path are not part of the key. A request that differs in any field, or was escalated under a different policy version, is a separate item. An item stored without a context is never merged, in either direction. In Python, put per-attempt values such as a request ID in the task's `task_id`, not in the context; anything in the context makes requests differ.

**What gets updated.** On a repeat, the existing item keeps its ID, its first `task`, and its `created_at`. Only `repeat_count` goes up by one, `last_seen_at` becomes the current UTC time, and `last_task_id` becomes the newest task's ID. If several pending items match (for example from an older file or from `--no-group`), the oldest one is used.

**Only pending items are merged into.** Once an item is `decided`, `rule_added`, or `dismissed`, it is a finished record and is never changed by a later request. The next identical request starts a new pending item with a new ID. That is deliberate: a decision is about the requests that were waiting when the person looked, so it should not silently approve or block a request that arrives later, and the history shows a person later saw the request again. A pending item that has a rule proposal waiting still counts repeats.

**One decision covers all repeats.** It is one item, so `review decide`, `review add-rule`, or `review reject` on it answers all of its repeats at once.

**Turning it off.** `evaluate --queue ... --no-group` or `queue.add(..., group_repeats=False)` always creates a new item.

The merge happens inside the same lock as every other queue change (see below), so repeats from several processes at once are all counted and none is lost.

## Walkthrough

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
  "review_item_id": "esc-1",
  "review_item_repeat_count": 1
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
  "review_item_id": "esc-2",
  "review_item_repeat_count": 1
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
  "review_item_id": "esc-3",
  "review_item_repeat_count": 1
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
      "repeat_count": 1,
      "last_seen_at": "2026-12-14T03:43:49.670870+00:00",
      "last_task_id": "guest-read",
      "seen": "asked 1 time, last seen 2026-12-14T03:43:49.670870+00:00",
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
      "repeat_count": 1,
      "last_seen_at": "2026-12-14T03:43:49.726963+00:00",
      "last_task_id": "restricted-read",
      "seen": "asked 1 time, last seen 2026-12-14T03:43:49.726963+00:00",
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
      "repeat_count": 1,
      "last_seen_at": "2026-12-14T03:43:49.785290+00:00",
      "last_task_id": "reader-delete",
      "seen": "asked 1 time, last seen 2026-12-14T03:43:49.785290+00:00",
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

## How `add-rule` builds the new policy

- **Conditions.** `--when` sets the rule's conditions. Without it, the rule uses every request field the policy checked (the `checked_fields` shown by `review list`), which can still be broader than the one request: any request field the policy never checked (for example a file path) is left out, so `add-rule` prints a warning and suggests a narrower `--when`. An empty `when` is refused.
- **Broad-rule warning.** If the new rule leaves out any field of the original request, `add-rule` prints a warning on stderr, such as `Warning: this rule will allow every request where tool == "delete_file" ...`. The warning lists the rule's conditions, names the request fields it does not check, and shows a `--when` example built from the request that would check them. It is only a warning: the command still succeeds and writes the same file. It applies to rules from `--when`, from the default, and from a pending proposal. Stdout stays plain JSON.
- **Position.** By default the rule goes directly before the rule that decides this request under the current policy, so it takes effect for this request while every rule above it keeps its priority. If no rule matches (as for `esc-1` above), it is appended at the end, so all existing rules, such as `deny-suspended-users`, still come first. `--position N` (0-based) overrides this.
- **Checks before writing.** The policy must be the one the item was escalated under (same name), the new policy must pass the normal loader checks (including the empty-`when` guard), and the new rule must decide the item's original request. If any check fails, nothing is written and the item stays pending.
- **Version.** Adding a rule bumps the minor version: `3` → `4`, `1.0` → `1.1`, `1.9` → `1.10`, `1.2.3` → `1.3.0`. Other formats need `--new-version`.
- **Output file.** The default is `<name>.v<new version>.json` next to the source policy, replacing an existing `.vX` suffix, so `policy.v1.1.json` becomes `policy.v1.2.json`. The command refuses to replace the source policy or any existing file unless `--overwrite` is given.
- **Rule ID and reason.** The rule ID defaults to `review-<ID>`. The rule's reason, which future decisions will report, is `--rule-reason`, or the review `--reason` if not given.
- **Two people.** With `review propose --proposed-by pat` followed by `review add-rule` (no `--outcome` or `--when`), the proposal is approved as recorded, and `pat` cannot approve it. `--proposed-by` on `add-rule` itself does the same check in one step.

## Locking and concurrent use

Every command that reads or changes a queue file (`evaluate --queue` and all `review` commands) holds an exclusive lock for the whole read, change, and write. The lock is a sidecar file named `<queue>.lock`, such as `review.json.lock`, created with `os.open(O_CREAT | O_EXCL)`, which works the same way on Linux, macOS, and Windows. The lock file records the holder's process ID, host name, and UTC time.

- **Waiting.** If the lock is held, the command retries every 0.05 seconds for up to 10 seconds (change it with the `POLICY_ENGINE_LOCK_TIMEOUT` environment variable). On timeout it exits `2` without changing anything:

```console
$ POLICY_ENGINE_LOCK_TIMEOUT=1 policy-engine review list --queue review.json
policy-engine: Timed out after 1s waiting for the review queue lock 'review.json.lock'. It is held by pid 1093531 on grok-bot-vm-445388429 since 2026-12-14T00:00:00+00:00. If that process is gone and the lock remains, delete 'review.json.lock'.
```

- **Stale locks.** A lock is treated as stale only when it records this host and its process is no longer running. Such a lock is removed and the command continues. A lock from another host, an unreadable lock file, or one whose process is still running is never removed automatically. PID reuse can make a stale lock look live; that only makes a command wait and time out.
- **Clearing a lock by hand.** If a command keeps timing out and you have checked that no `policy-engine` process is using the queue, delete the `.lock` file and run the command again.
- **Release.** The lock is always released when the command ends, including after an error, and a command only removes the lock if it is still its own.
- **`add-rule`.** The lock is held across writing the new policy file and saving the queue, which narrows the window for a partial result. If the queue save failed after the policy file was written, the policy file stays, the item stays pending, and the error is reported; retrying then needs another output path or `--overwrite`.
- **Python.** Use `with ReviewQueue.locked(path) as queue:`. It loads the queue under the lock and saves it when the block ends without an error. `save()` and `load()` on their own do not lock.

## The review queue file

`review.json` is plain JSON: `format` (`"policy-engine-review-queue"`), `format_version` (`1`), `next_id`, and `items`. Each item has `id`, `created_at`, `status` (`pending`, `decided`, `rule_added`, or `dismissed`), `task` (the decision with its evidence), `context` (the original request), `policy_file` (as given to `evaluate`), `proposals`, and `resolution` (who did what, when, and why), plus `repeat_count` (how many identical requests the item stands for, starting at 1), `last_seen_at` (UTC time of the latest one), and `last_task_id`. Queue files written before these fields existed still load: the count defaults to 1, `last_seen_at` to `created_at`, and `last_task_id` to the item's task ID. `review list` and `review show` add a read-only `seen` text that is not saved in the file. Item IDs are never reused. Every save writes a temporary file in the same folder and moves it into place with `os.replace`, so a crash never leaves a half-written file. Concurrent commands are serialized by the lock described above.

The same actions are available in Python on `ReviewQueue`: `decide()`, `propose()`, `add_rule()`, and `reject()`, plus `save()` and `ReviewQueue.load()`.
