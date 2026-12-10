# Project Summary

**policy-engine** answers one question for an AI agent: *"May I do this?"* The answer is always one of
three things — **allow**, **deny**, or **escalate** (ask a human) — and it always comes with the reasons.

## The three components

### 1. Policy Engine (`engine.py`)
A numbered (versioned) list of rules. Each rule says "if a request looks like *this*, the answer is
*allow / deny / escalate*." The engine checks **every** rule against a request and writes down what it
found (the *trace*). If several rules match and disagree, the strictest wins:
**deny beats escalate beats allow**. If **nothing** matches, the answer is **escalate** — the engine never
says yes just because nobody wrote a rule.

Every answer carries *evidence*: the policy version, which rules matched, which rules decided, and the
trace of all rules checked.

### 2. TaskContract (`task_contract.py`)
The standard envelope for a request: **who** is asking (`requester`), **what** they want to do
(`action_type`), the details (`action_parameters`), and the situation (`context`). The engine's answer
comes back as a *result* with a plain status:

| Engine says | Result status     |
|-------------|-------------------|
| allow       | `authorized`      |
| deny        | `blocked`         |
| escalate    | `review_required` |

Both sides convert to and from JSON, so agents written in any language can use them
(`examples/universal_task_contract.json` is the JSON Schema).

### 3. ReviewQueue (`review_queue.py`)
A waiting room for tasks the engine escalated. It **refuses** anything that wasn't escalated. A human
reviewer looks at each item and resolves it (allow or deny, with a note). From a finished review they
can **propose a rule** so the same situation doesn't need a human next time.

## How they connect

```
 agent ──TaskContract──▶ PolicyEngine ──▶ TaskResult
                                            │ authorized → agent proceeds
                                            │ blocked    → agent stops
                                            └ review_required → ReviewQueue
                                                                   │ human resolves
                                                                   ▼
                                                            rule proposal (stored separately)
                                                                   │ accept, then explicit apply
                                                                   ▼
                                                      NEW policy version (old one untouched)
```

The important safety property: **a review or a proposal never changes the live policy.** Only the explicit
apply step produces a new policy version, and the application decides when to start using it.
