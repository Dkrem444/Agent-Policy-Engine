# Project Summary

## Components

- **Policy Engine** checks request details against an ordered policy and returns
  `allow`, `deny`, or `escalate`. Decisions include the reason, matched rule
  IDs, policy version, and evidence. Requests that match no rule escalate.
- **TaskContract** describes an agent's requested action and details, sends
  them to the Policy Engine, and returns the decision with a task status:
  `authorized`, `blocked`, or `review_required`.
- **ReviewQueue** stores evaluated task results that need review, keeping them
  in the order they were added, in memory or in a JSON file. A reviewer can
  decide an item once, add a rule for it (written to a new policy file), or
  reject it, and each action is recorded with the reviewer, reason, and time.
- **RuleProposal** records a human's suggested policy rule from a queued
  decision. It does not apply the suggestion.

## How they connect

A TaskContract sends its action and details to the Policy Engine. The resulting
decision is returned as a task result. When that result has status
`review_required`, it can be added to the ReviewQueue. A human can then create
a RuleProposal from that item for separate review. From the command line,
`policy-engine evaluate --queue review.json` saves escalations and the
`policy-engine review` commands (`list`, `show`, `decide`, `propose`,
`add-rule`, `reject`) handle them without any server or database.

## Current status

The project includes the four working components, example policies and scripts,
and tests for the engine, task contract, review queue, and rule proposals. It targets Python
3.11 or newer and has no runtime dependencies. The AgentAction example
demonstrates an agent proceeding when authorized or routing an escalated task
to review. The Universal Task Contract examples show a portable request shape
and the decision response format, then adapt a request for evaluation.

## Key files

- `src/policy_engine/engine.py` — policy and rule validation, evaluation, and
  decision evidence.
- `src/policy_engine/task_contract.py` — task request and evaluated task result.
- `src/policy_engine/review_queue.py` — review queue (in memory or a JSON
  file), review items, and the decide, propose, add-rule, and reject actions.
- `src/policy_engine/policy_update.py` — version bump, rule placement, and
  building the new policy file for `add-rule`.
- `src/policy_engine/_files.py` — atomic JSON file writes.
- `src/policy_engine/_lock.py` — exclusive lock file for review queues.
- `src/policy_engine/rule_proposal.py` — human-authored, non-applying policy
  proposals.
- `src/policy_engine/cli.py` — command-line entry point: `evaluate` and the
  `review` commands.
- `src/policy_engine/__init__.py` — package exports.
- `src/policy_engine/__main__.py` — enables running the package with Python.
- `examples/sample-policy.json` — policy used by the main example.
- `examples/run_examples.py` — prints allow, deny, and escalate decisions.
- `examples/task_contract_example.py` — demonstrates evaluating one task.
- `examples/agent_action_example.py` — demonstrates an agent proceeding after
  authorization or routing an escalated task to review.
- `src/policy_engine/universal_contract.py` — `UniversalTaskContract` and
  `DecisionResponse`, a portable request and response shape for outside callers.
- `examples/universal_task_contract.json` — sample universal request.
- `examples/decision_response_format.json` — description of the decision
  response fields.
- `examples/universal_task_contract_example.py` — loads the universal request
  through the package and prints the decision response.
- `examples/review_queue_example.py` — demonstrates escalating and queuing a
  task for review.
- `examples/rule_proposal_example.py` — demonstrates rejecting one proposal and
  approving another while leaving the active policy unchanged.
- `examples/document-access.json` — another sample policy.
- `examples/guarded_agent/` — an agent whose tool calls go through the engine:
  `run.py` (scripted agent, transcript, `--apply-approved`), `guard.py`,
  `sandbox_tools.py`, `agent-policy.json`, and the optional `openai_planner.py`.
- `tests/test_guarded_agent.py` — guard decisions, sandbox safety, the scripted
  run end to end, and the optional model loop against a fake API.
- `docs/guarded-agent.md` — full walkthrough of the guarded agent example.
- `tests/test_engine.py` — policy validation and decision tests.
- `tests/test_task_contract.py` — task evaluation and status tests.
- `tests/test_review_queue.py` — review queue behavior tests.
- `tests/test_cli.py` — `evaluate` command tests.
- `tests/test_rule_proposal.py` — proposal creation, validation, and review tests.
- `tests/test_review_workflow.py` — review queue files and review actions.
- `tests/test_review_cli.py` — review commands end to end in a temporary folder.
- `tests/test_universal_contract.py` — universal request loading, adaptation,
  and response tests.
- `docs/handling-escalations.md` — full escalation walkthrough, queue file
  format, and locking.
- `tests/test_queue_lock.py` — lock, timeout, stale-lock, and concurrent
  writer tests.
- `pyproject.toml` — package metadata, Python requirement, and console command.
- `README.md` — project overview and instructions for running the examples.
- `DESIGN_NOTES.md` — system boundaries, escalation rationale, review loop, and
  key risks.
