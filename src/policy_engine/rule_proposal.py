"""Human-authored proposals for policy rules."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from .engine import Outcome
from .task_contract import TaskResult

_PROPOSAL_EFFECTS = {"allow", "deny", "escalate"}

ProposalStatus = Literal["pending", "approved", "rejected"]


@dataclass
class RuleProposal:
    """Describe a rule for review; proposals never change an active policy.

    A proposal starts as ``pending``. A human reviewer can approve or reject it
    once; the decision, reviewer, reason, and time are recorded on the proposal
    and nowhere else. Approving does not add the rule to any policy.
    """

    original_decision: Mapping[str, Any]
    conditions: Mapping[str, Any]
    proposed_effect: Outcome
    reason: str
    # Optional, so proposals written before this field existed still work.
    proposed_by: str | None = None
    # Review state can only be set through approve() and reject().
    status: ProposalStatus = field(default="pending", init=False)
    reviewer: str | None = field(default=None, init=False)
    review_reason: str | None = field(default=None, init=False)
    reviewed_at: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if self.proposed_by is not None:
            if not isinstance(self.proposed_by, str) or not self.proposed_by.strip():
                raise ValueError("Proposal 'proposed_by' must be a non-empty string when given.")
            self.proposed_by = self.proposed_by.strip()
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
        proposed_by: str | None = None,
    ) -> RuleProposal:
        """Create a proposal from a task queued for human review.

        ``proposed_by`` names the person suggesting the rule. When it is given,
        that person cannot approve their own proposal.
        """
        if not isinstance(item, TaskResult):
            raise TypeError("RuleProposal requires a TaskResult from the review queue.")
        if item.status != "review_required":
            raise ValueError("Only review-required tasks can produce a rule proposal.")
        return cls(
            original_decision=item.to_dict(),
            conditions=dict(conditions),
            proposed_effect=proposed_effect,
            reason=reason,
            proposed_by=proposed_by,
        )

    @classmethod
    def from_dict(cls, data: Any) -> RuleProposal:
        """Rebuild a proposal, including its review outcome, from ``to_dict()`` output."""
        if not isinstance(data, Mapping):
            raise ValueError("Proposal data must be a JSON object.")
        try:
            proposal = cls(
                original_decision=data["original_decision"],
                conditions=data["conditions"],
                proposed_effect=data["proposed_effect"],
                reason=data["reason"],
                proposed_by=data.get("proposed_by"),
            )
        except KeyError as error:
            raise ValueError(f"Proposal data is missing {error}.") from None
        except TypeError as error:
            raise ValueError(str(error)) from None
        status = data.get("status", "pending")
        review = data.get("review")
        if status == "pending":
            if review is not None:
                raise ValueError("A pending proposal must not have a review.")
            return proposal
        if status not in ("approved", "rejected"):
            raise ValueError("Proposal 'status' must be 'pending', 'approved', or 'rejected'.")
        if not isinstance(review, Mapping):
            raise ValueError(f"An {status} proposal must include its review.")
        for key in ("reviewer", "reason", "reviewed_at"):
            value = review.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Proposal review '{key}' must be a non-empty string.")
        proposal.status = status
        proposal.reviewer = review["reviewer"]
        proposal.review_reason = review["reason"]
        proposal.reviewed_at = review["reviewed_at"]
        return proposal

    def approve(self, reviewer: str, reason: str) -> None:
        """Record an approval. This does not change any policy."""
        self._record_review("approved", reviewer, reason)

    def reject(self, reviewer: str, reason: str) -> None:
        """Record a rejection. This does not change any policy."""
        self._record_review("rejected", reviewer, reason)

    def _record_review(self, status: ProposalStatus, reviewer: str, reason: str) -> None:
        self._check_review(status, reviewer, reason)
        self.status = status
        self.reviewer = reviewer.strip()
        self.review_reason = reason.strip()
        self.reviewed_at = datetime.now(timezone.utc).isoformat()

    def _check_review(self, status: ProposalStatus, reviewer: str, reason: str) -> None:
        """Raise ValueError if this review would be refused; change nothing."""
        if self.status != "pending":
            raise ValueError(
                f"Proposal is already {self.status}; only a pending proposal can be reviewed."
            )
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ValueError("Reviewer must be a non-empty string.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Review reason must be a non-empty string.")
        # A proposer may withdraw their own proposal, but may not approve it.
        if (
            status == "approved"
            and self.proposed_by is not None
            and " ".join(reviewer.split()).casefold()
            == " ".join(self.proposed_by.split()).casefold()
        ):
            raise ValueError("A proposal cannot be approved by the person who proposed it.")

    def to_policy_rule(self, rule_id: str) -> dict[str, Any]:
        """Return an approved proposal as a policy rule for a person to add by hand.

        The result is a plain dict in the policy file format. Nothing is added to
        any policy; a person must edit the policy and choose its new version.
        """
        if self.status != "approved":
            raise ValueError("Only an approved proposal can be turned into a policy rule.")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise ValueError("Rule ID must be a non-empty string.")
        return {
            "id": rule_id.strip(),
            "outcome": self.proposed_effect,
            "reason": self.reason,
            "when": dict(self.conditions),
        }

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready proposal, including its review outcome."""
        review = None
        if self.status != "pending":
            review = {
                "reviewer": self.reviewer,
                "reason": self.review_reason,
                "reviewed_at": self.reviewed_at,
            }
        return {
            "original_decision": dict(self.original_decision),
            "conditions": dict(self.conditions),
            "proposed_effect": self.proposed_effect,
            "reason": self.reason,
            "proposed_by": self.proposed_by,
            "status": self.status,
            "review": review,
        }
