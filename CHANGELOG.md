# Changelog

All notable changes to this project are listed here. Versions follow [semantic versioning](https://semver.org/); before 1.0, minor versions may change behavior.

## 0.2.0 (2026-12-14)

### Added

- **Repeated escalations are grouped.** When an identical request is already waiting for review, the queue counts the repeat on the existing item (`repeat_count`, `last_seen_at`, `last_task_id`) instead of creating a new one. `review list` and `review show` show "asked N times, last seen ...". Only pending items are grouped; after a decision, a repeat starts a new item. Turn it off with `--no-group` or `group_repeats=False`. Older queue files still load.
- **Broad-rule warning.** `review add-rule` prints a warning (to stderr) when the new rule leaves out a field of the queued request, names the outcome and conditions, and suggests a narrower `--when`. The rule is still written; output, exit code, and the policy file are unchanged.
- README: a plain-English "What is this for?" section and a note that a person working alone can approve their own rules.

### Changed

- `evaluate --queue` output adds `review_item_repeat_count`.
- The guarded agent demo reports "already waiting as esc-N" on a second run instead of queuing duplicates.
- Docs no longer describe the default `add-rule` conditions as always narrow.

## 0.1.0 (2026-12-13)

First release: the three-outcome policy engine (allow, deny, escalate) with fail-closed escalation and per-condition evidence, the file-based review queue with locking, human-gated rule proposals and versioned `add-rule`, the `policy-engine` command line, task contracts, and the guarded agent demo.
