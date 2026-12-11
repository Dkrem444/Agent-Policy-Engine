# policy-engine

This engine checks request details against an ordered policy and records the
decision. Rules use exact-value checks, such as whether `user.role` is
`"reader"`.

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

## Download or export

In Replit, use the three-dot menu above the file tree and select **Download as
zip** to export the project. The `policy-engine` folder is self-contained: it
includes its `pyproject.toml`, source, examples, tests, and README. It requires
Python 3.11 or newer and has no runtime dependencies.
