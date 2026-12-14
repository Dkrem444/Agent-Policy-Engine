# Design Notes

## 1. What this system is—and is not

This is a small, rules-based policy evaluator. It checks a request against
ordered, exact-match rules and returns `allow`, `deny`, or `escalate`, along
with a reason and evidence. `TaskContract` packages a request, `ReviewQueue`
holds tasks that need a person, and `RuleProposal` records a possible rule.

It is not an autonomous agent, a complete security system, or proof that an
action is safe. It only evaluates the policy and information it receives; the
calling application must decide what to do with the result. A proposal is a
draft and never changes the active policy by itself.

## 2. Why unmatched cases always escalate

No matching rule means the policy has not said what to do. Treating that as an
implicit allow could approve an action no one considered; treating it as an
implicit deny could block legitimate work. The engine therefore returns
`escalate` with reason `no_matching_rule`, an empty matched-rule list, and
evidence about the rules it checked. A person can review the uncovered case
before anyone changes the policy.

## 3. Review-to-proposal loop

1. The engine evaluates a task. If the outcome is `escalate`, its
   `TaskResult` can be added to `ReviewQueue`.
2. A person examines the original decision and its evidence.
3. The person creates a `RuleProposal` with conditions, a proposed effect, and
   a reason. The proposal keeps a reference to the original decision.
4. A reviewer approves or rejects the proposal once, and the proposal records
   the reviewer, reason, and time. Neither choice changes the active policy.
   If the proposal names who proposed it (`proposed_by`), that person cannot
   approve it, but may reject (withdraw) it. The names are not authenticated.
5. The proposal remains separate from the active policy. Adding the rule is a
   separate, explicit reviewer action (`policy-engine review add-rule` or
   `ReviewQueue.add_rule()`), which writes a new policy file with a bumped
   version and leaves the old file unchanged unless overwriting is requested.

## 4. Standalone review workflow

The review loop runs from files with no server or database. `evaluate --queue`
saves each escalation, with its decision, evidence, and original request, to a
JSON queue file. For each item a reviewer can:

- **decide** it once (allow or deny this request only; the policy is unchanged),
- **add a rule** (a new policy file is written and the original request is
  re-evaluated against it to confirm the rule decides it), or
- **reject** a pending proposal or dismiss the item.

Every action records the reviewer, reason, and UTC time in the queue file.
Writes are atomic (temporary file, then `os.replace`). Every command that
reads or changes the queue holds an exclusive lock on `<queue>.lock` for the
whole read, change, and write; `ReviewQueue.locked()` does the same in Python.
A lock is removed automatically only if it names this host and its process is
no longer running; otherwise it is left alone and a waiting command times out.

Placement and versioning are fixed so that results are predictable: a new rule
goes just before the rule that currently decides the request (or at the end
if none does), and adding a rule bumps the minor version (`1.0` → `1.1`).
A reviewer can override both.

## 5. Main risks we are designing against

- **False sense of safety:** Exact matching only considers the fields supplied
  to the evaluator. Incorrect or incomplete context can still lead to a wrong
  result. Callers must provide trustworthy context and honor the decision.
- **Escalation fatigue:** Too many escalations can overwhelm reviewers. Rules
  should cover well-understood cases clearly, while uncertain cases remain
  visible for review—not silently allowed to reduce queue size.
  `review add-rule` lets a reviewer turn a recurring escalation into a rule,
  but the rule is narrow by default (the request fields that were checked).
- **Policy drift:** Rules can become outdated as needs change. Proposals do not
  apply themselves; policy changes should be reviewed, versioned, and tested.
  Decision evidence and policy versions help people understand which rules
  were used.
