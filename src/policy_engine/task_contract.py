"""A small contract for evaluating an agent's requested task."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .engine import Outcome, PolicyEngine

TaskStatus = Literal["authorized", "blocked", "review_required"]

_STATUS_BY_OUTCOME: dict[Outcome, TaskStatus] = {
    "allow": "authorized",
    "deny": "blocked",
    "escalate": "review_required",
}


@dataclass(frozen=True)
class TaskResult:
    """The policy decision and task status returned for a contract."""

    task_id: str
    status: TaskStatus
    decision: Outcome
    reason: str
    matched_rule_ids: tuple[str, ...]
    policy_version: str
    policy_name: str
    evidence: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready task result."""
        return {
            "task_id": self.task_id,
            "status": self.status,
            "decision": self.decision,
            "reason": self.reason,
            "matched_rule_ids": list(self.matched_rule_ids),
            "policy_version": self.policy_version,
            "policy": self.policy_name,
            "evidence": dict(self.evidence),
        }


@dataclass(frozen=True)
class TaskContract:
    """Describe an agent action and evaluate it against a policy."""

    task_id: str
    action: str
    action_details: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("Task 'task_id' must be a non-empty string.")
        if not isinstance(self.action, str) or not self.action.strip():
            raise ValueError("Task 'action' must be a non-empty string.")
        if not isinstance(self.action_details, Mapping):
            raise TypeError("Task 'action_details' must be a mapping.")

    def evaluate(self, engine: PolicyEngine) -> TaskResult:
        """Evaluate this action and translate the outcome to a task status."""
        # The contract's ID and action are authoritative over any detail fields.
        context = dict(self.action_details)
        context["task_id"] = self.task_id
        context["action"] = self.action
        decision = engine.evaluate(context)

        return TaskResult(
            task_id=self.task_id,
            status=_STATUS_BY_OUTCOME[decision.outcome],
            decision=decision.outcome,
            reason=decision.reason,
            matched_rule_ids=decision.matched_rule_ids,
            policy_version=decision.policy_version,
            policy_name=decision.policy_name,
            evidence=decision.evidence,
        )
