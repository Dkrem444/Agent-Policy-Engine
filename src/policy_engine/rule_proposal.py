"""Human-authored proposals for policy rules."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .engine import Outcome
from .task_contract import TaskResult

_PROPOSAL_EFFECTS = {"allow", "deny", "escalate"}


@dataclass(frozen=True)
class RuleProposal:
    """Describe a rule for review; proposals never change an active policy."""

    original_decision: Mapping[str, Any]
    conditions: Mapping[str, Any]
    proposed_effect: Outcome
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.original_decision, Mapping):
            raise TypeError("Original decision must be a mapping.")
        if not {"task_id", "decision"}.issubset(self.original_decision):
            raise ValueError("Original decision must include task_id and decision.")
        if not isinstance(self.conditions, Mapping):
            raise TypeError("Proposal conditions must be a mapping.")
        if not self.conditions:
            raise ValueError("Proposal conditions must not be empty.")
        for path in self.conditions:
            if (
                not isinstance(path, str)
                or not path.strip()
                or any(not part for part in path.split("."))
            ):
                raise ValueError("Condition keys must be non-empty dot-separated paths.")
        if (
            not isinstance(self.proposed_effect, str)
            or self.proposed_effect not in _PROPOSAL_EFFECTS
        ):
            raise ValueError("Proposed effect must be 'allow', 'deny', or 'escalate'.")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("Proposal reason must be a non-empty string.")

    @classmethod
    def from_review_item(
        cls,
        item: TaskResult,
        *,
        conditions: Mapping[str, Any],
        proposed_effect: Outcome,
        reason: str,
    ) -> RuleProposal:
        """Create a proposal from a task queued for human review."""
        if not isinstance(item, TaskResult):
            raise TypeError("RuleProposal requires a TaskResult from the review queue.")
        if item.status != "review_required":
            raise ValueError("Only review-required tasks can produce a rule proposal.")
        return cls(
            original_decision=item.to_dict(),
            conditions=dict(conditions),
            proposed_effect=proposed_effect,
            reason=reason,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready proposal without applying it to a policy."""
        return {
            "original_decision": dict(self.original_decision),
            "conditions": dict(self.conditions),
            "proposed_effect": self.proposed_effect,
            "reason": self.reason,
        }
