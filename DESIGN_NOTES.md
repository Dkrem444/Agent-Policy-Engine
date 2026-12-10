# Design Notes

## Goals
Small, embeddable, auditable, dependency-free. A reader should be able to understand the whole engine
in one sitting and trust that the answer is explainable after the fact.

## Three-state model
Binary allow/deny forces a guess whenever the policy has nothing to say. A third outcome,
**escalate**, means "a human must decide." The engine only ever returns `allow`, `deny` or `escalate`
(`Decision` rejects anything else). At the task level these map one-to-one to
`authorized`, `blocked` and `review_required`.

## Escalate by default
If no rule matches, the decision is `escalate`, with `evidence.default_applied = true`. An empty policy
therefore escalates everything. There is no "default allow" setting: silent permission is the failure
mode this project exists to prevent. An *explicit* catch-all rule (`"match": {}`) is possible, but it is
visible in the policy and cited in evidence.

## Evidence
Every `Decision` carries an `Evidence` object:

- `policy_version` and `policy_name`
- `matched_rule_ids` — every rule that matched
- `deciding_rule_ids` — the matched rules whose effect won
- `trace` — one entry per rule in the policy, matched or not, with human-readable details
  (e.g. `action_parameters.amount = 120 satisfies {"gt": 50}`)
- `default_applied` — true when the escalation came from the default
- `conflict` and `conflict_resolution` — whether matched rules disagreed, and how it was resolved

The engine evaluates **all** rules (no short-circuit) so the trace is complete and the outcome never
depends on rule order. Evidence is plain data and JSON-serialisable for audit logs.

## Conflict resolution
When matched rules disagree, the strictest effect wins: **`deny` > `escalate` > `allow`**.
This is deterministic, independent of rule order, and fails safe. Priorities were rejected: they add
a hidden dimension that makes policies hard to audit and easy to get subtly wrong. If an allow must
override a broader deny, narrow the deny rule instead.

## Matching
A rule's `match` is a conjunction (AND) of clauses on `requester`, `action_type`, `action_parameters`
and `context`. Principles:

- A **missing value never satisfies** a condition (except `exists: false`), so absent data cannot
  accidentally trigger an allow, or a `ne` / `not_in` match.
- Type mismatches do not match (`"99"` is not greater than 5; `True` is not `1`).
- Unknown keys and operators are **validation errors**, not ignored, so typos cannot silently disable
  a rule.
- No regular expressions (avoids ReDoS and surprise); globs (`fnmatch`) cover most needs.

## Versioning and immutability
`Policy` and `Rule` are immutable. A policy has an integer `version >= 1`. The only way to "change" a
policy is `Policy.with_rule(rule)`, which returns a **new** policy with `version + 1` and leaves the
original untouched. `PolicyEngine` holds one policy; to adopt a new version, build a new engine.

## TaskContract
A thin, validated envelope (`requester`, `action_type`, `action_parameters`, `context`, plus an
auto-generated `task_id`). Results are self-consistent: a `TaskResult` cannot be constructed with a
status that disagrees with its decision. Unknown keys are rejected on load. A JSON Schema for external
agents lives in `examples/universal_task_contract.json`.

## ReviewQueue
In-memory, deliberately simple. It accepts only `review_required` results (anything else raises
`NotEscalatedError`), so allowed and denied tasks never clutter human attention. Items are `pending`
until resolved with a reviewer, a decision (`allow`/`deny`) and a note; they cannot be resolved twice.
Persistence is left to the host application.

## Proposal loop
```
escalate → queue → human resolves → propose_rule → accept → apply_proposal → new Policy (v+1)
```
- **Separate storage:** proposals live in the queue's proposal store, never in the policy.
- **Review ≠ rule:** resolving an item decides *that one task*. A proposal is a separate, explicit act.
- **Narrow by default:** a proposal defaults to matching the exact `action_type` and `requester`; the
  reviewer can supply a different `match`.
- **Two gates:** a proposal must be explicitly *accepted* (by someone named) and then explicitly
  *applied*. Apply returns a new policy; the caller decides whether and when to use it.
- **No silent overrides:** applying fails if the rule id already exists; the proposal then stays
  accepted so it can be fixed.
- Proposed rules are validated at proposal time, using the same validation as policy loading.

## Non-goals (for now)
Persistence, authentication of requesters/reviewers, rule editing/removal, expression languages,
distributed evaluation, and enforcement of the decision (the host agent must honour it).
