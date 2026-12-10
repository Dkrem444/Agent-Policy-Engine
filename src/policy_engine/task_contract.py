"""TaskContract: the structured request an agent submits, and its result.

Status mapping (one-to-one with the engine's three decisions)::

    allow    -> authorized
    deny     -> blocked
    escalate -> review_required
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

from .engine import (
    ALLOW,
    DENY,
    ESCALATE,
    Decision,
    Evidence,
    PolicyEngine,
    RequestValidationError,
)

SCHEMA_VERSION = "1"

AUTHORIZED = "authorized"
BLOCKED = "blocked"
REVIEW_REQUIRED = "review_required"
STATUSES = (AUTHORIZED, BLOCKED, REVIEW_REQUIRED)

DECISION_TO_STATUS = {ALLOW: AUTHORIZED, DENY: BLOCKED, ESCALATE: REVIEW_REQUIRED}
STATUS_TO_DECISION = {v: k for k, v in DECISION_TO_STATUS.items()}

_CONTRACT_KEYS = {
    "schema_version", "task_id", "requester", "action_type",
    "action_parameters", "context",
}
_RESULT_KEYS = {"schema_version", "task_id", "status", "decision", "reason", "evidence"}


def _new_task_id() -> str:
    return "task-" + uuid.uuid4().hex[:12]


@dataclass(frozen=True)
class TaskContract:
    """A structured request: who wants to do what, with which parameters."""

    requester: str
    action_type: str
    action_parameters: Mapping[str, Any] = field(default_factory=dict)
    context: Mapping[str, Any] = field(default_factory=dict)
    task_id: str = field(default_factory=_new_task_id)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Raise :class:`RequestValidationError` if the contract is malformed."""
        for name in ("requester", "action_type", "task_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise RequestValidationError(f"{name} must be a non-empty string")
        for name in ("action_parameters", "context"):
            if not isinstance(getattr(self, name), Mapping):
                raise RequestValidationError(f"{name} must be an object")
        try:
            json.dumps(dict(self.action_parameters))
            json.dumps(dict(self.context))
        except (TypeError, ValueError) as exc:
            raise RequestValidationError(
                f"action_parameters and context must be JSON-serialisable: {exc}"
            ) from exc

    # -- engine bridge ----------------------------------------------------
    def to_request(self) -> dict[str, Any]:
        """The four fields the engine evaluates (no task_id)."""
        return {
            "requester": self.requester,
            "action_type": self.action_type,
            "action_parameters": dict(self.action_parameters),
            "context": dict(self.context),
        }

    def evaluate(self, engine: PolicyEngine) -> "TaskResult":
        return evaluate_contract(engine, self)

    # -- serialisation ----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "task_id": self.task_id,
            "requester": self.requester,
            "action_type": self.action_type,
            "action_parameters": json.loads(json.dumps(dict(self.action_parameters))),
            "context": json.loads(json.dumps(dict(self.context))),
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: Any) -> "TaskContract":
        if not isinstance(data, Mapping):
            raise RequestValidationError("task contract must be an object")
        unknown = set(data) - _CONTRACT_KEYS
        if unknown:
            raise RequestValidationError(f"task contract has unknown keys {sorted(unknown)}")
        version = data.get("schema_version", SCHEMA_VERSION)
        if version != SCHEMA_VERSION:
            raise RequestValidationError(
                f"unsupported schema_version {version!r} (expected {SCHEMA_VERSION!r})"
            )
        for key in ("requester", "action_type"):
            if key not in data:
                raise RequestValidationError(f"task contract is missing required key {key!r}")
        kwargs: dict[str, Any] = {
            "requester": data["requester"],
            "action_type": data["action_type"],
            "action_parameters": data.get("action_parameters", {}),
            "context": data.get("context", {}),
        }
        if "task_id" in data:
            kwargs["task_id"] = data["task_id"]
        return cls(**kwargs)

    @classmethod
    def from_json(cls, text: str) -> "TaskContract":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RequestValidationError(f"task contract is not valid JSON: {exc}") from exc
        return cls.from_dict(data)


@dataclass(frozen=True)
class TaskResult:
    """The outcome of evaluating a :class:`TaskContract`."""

    task_id: str
    status: str
    decision: str
    reason: str
    evidence: Evidence

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise RequestValidationError(f"status must be one of {STATUSES}, got {self.status!r}")
        if STATUS_TO_DECISION[self.status] != self.decision:
            raise RequestValidationError(
                f"status {self.status!r} is inconsistent with decision {self.decision!r}"
            )

    @property
    def authorized(self) -> bool:
        return self.status == AUTHORIZED

    @property
    def blocked(self) -> bool:
        return self.status == BLOCKED

    @property
    def review_required(self) -> bool:
        return self.status == REVIEW_REQUIRED

    @classmethod
    def from_decision(cls, task_id: str, decision: Decision) -> "TaskResult":
        return cls(
            task_id=task_id,
            status=DECISION_TO_STATUS[decision.decision],
            decision=decision.decision,
            reason=decision.reason,
            evidence=decision.evidence,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "task_id": self.task_id,
            "status": self.status,
            "decision": self.decision,
            "reason": self.reason,
            "evidence": self.evidence.to_dict(),
        }

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: Any) -> "TaskResult":
        if not isinstance(data, Mapping):
            raise RequestValidationError("task result must be an object")
        unknown = set(data) - _RESULT_KEYS
        if unknown:
            raise RequestValidationError(f"task result has unknown keys {sorted(unknown)}")
        for key in ("task_id", "status", "decision", "reason", "evidence"):
            if key not in data:
                raise RequestValidationError(f"task result is missing required key {key!r}")
        try:
            evidence = Evidence.from_dict(data["evidence"])
        except (KeyError, TypeError, AttributeError) as exc:
            raise RequestValidationError(f"task result has invalid evidence: {exc!r}") from exc
        return cls(
            task_id=data["task_id"],
            status=data["status"],
            decision=data["decision"],
            reason=data["reason"],
            evidence=evidence,
        )

    @classmethod
    def from_json(cls, text: str) -> "TaskResult":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RequestValidationError(f"task result is not valid JSON: {exc}") from exc
        return cls.from_dict(data)


def evaluate_contract(engine: PolicyEngine, contract: TaskContract) -> TaskResult:
    """Evaluate ``contract`` with ``engine`` and wrap the decision as a result."""
    contract.validate()
    return TaskResult.from_decision(contract.task_id, engine.evaluate(contract))
