"""A portable request and response shape for callers outside this package."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .engine import Outcome
from .task_contract import TaskContract, TaskResult, TaskStatus

_REQUEST_FIELDS = {"request_id", "requester", "action_type", "action_parameters", "context"}
_OPTIONAL_MAPPINGS = ("action_parameters", "context")


def _require_text(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location} must be a non-empty string.")
    return value.strip()


@dataclass(frozen=True)
class UniversalTaskContract:
    """Portable request details an agent can send for policy evaluation."""

    request_id: str
    requester: Mapping[str, Any]
    action_type: str
    action_parameters: Mapping[str, Any]
    context: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _require_text(self.request_id, "Request 'request_id'"))
        object.__setattr__(self, "action_type", _require_text(self.action_type, "Request 'action_type'"))
        if not isinstance(self.requester, Mapping):
            raise TypeError("Request 'requester' must be a mapping.")
        _require_text(self.requester.get("id"), "Request 'requester.id'")
        for name in _OPTIONAL_MAPPINGS:
            if not isinstance(getattr(self, name), Mapping):
                raise TypeError(f"Request '{name}' must be a mapping.")

    @classmethod
    def from_mapping(cls, data: Any) -> UniversalTaskContract:
        """Build a request from a parsed JSON object, validating its fields."""
        if not isinstance(data, Mapping):
            raise ValueError("Universal task request must be a JSON object.")
        unknown = set(data) - _REQUEST_FIELDS
        if unknown:
            fields = ", ".join(sorted(map(str, unknown)))
            raise ValueError(f"Unknown request field(s): {fields}.")
        missing = {"request_id", "requester", "action_type"} - set(data)
        if missing:
            raise ValueError(f"Missing request field(s): {', '.join(sorted(missing))}.")
        return cls(
            request_id=data["request_id"],
            requester=data["requester"],
            action_type=data["action_type"],
            # Parameters and context may be left out of a request.
            action_parameters=data.get("action_parameters", {}),
            context=data.get("context", {}),
        )

    @classmethod
    def from_json(cls, text: str | bytes) -> UniversalTaskContract:
        """Build a request from JSON text."""
        return cls.from_mapping(json.loads(text))

    @classmethod
    def from_json_file(cls, path: str | Path) -> UniversalTaskContract:
        """Load a request from a UTF-8 JSON file."""
        return cls.from_json(Path(path).read_text(encoding="utf-8"))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready copy of the request."""
        return {
            "request_id": self.request_id,
            "requester": dict(self.requester),
            "action_type": self.action_type,
            "action_parameters": dict(self.action_parameters),
            "context": dict(self.context),
        }

    def to_task_contract(self) -> TaskContract:
        """Adapt the universal fields to this project's TaskContract."""
        # Context first, then parameters, so parameters win on a shared key.
        details = dict(self.context)
        details.update(self.action_parameters)
        details["requester"] = dict(self.requester)
        return TaskContract(
            task_id=self.request_id,
            action=self.action_type,
            action_details=details,
        )


@dataclass(frozen=True)
class DecisionResponse:
    """The decision fields an agent receives after evaluation."""

    task_id: str
    status: TaskStatus
    decision: Outcome
    reason: str
    matched_rule_ids: tuple[str, ...]
    policy_version: str
    policy: str
    evidence: Mapping[str, Any]

    @classmethod
    def from_task_result(cls, result: TaskResult) -> DecisionResponse:
        if not isinstance(result, TaskResult):
            raise TypeError("DecisionResponse requires a TaskResult.")
        return cls(
            task_id=result.task_id,
            status=result.status,
            decision=result.decision,
            reason=result.reason,
            matched_rule_ids=result.matched_rule_ids,
            policy_version=result.policy_version,
            policy=result.policy_name,
            evidence=result.evidence,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready response with the same shape as TaskResult."""
        return {
            "task_id": self.task_id,
            "status": self.status,
            "decision": self.decision,
            "reason": self.reason,
            "matched_rule_ids": list(self.matched_rule_ids),
            "policy_version": self.policy_version,
            "policy": self.policy,
            "evidence": dict(self.evidence),
        }
