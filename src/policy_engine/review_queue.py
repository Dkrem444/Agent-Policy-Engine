"""ReviewQueue and the rule-proposal loop.

The queue only accepts tasks whose result is ``review_required`` (i.e. the
engine escalated them). A human resolves each item; the reviewer may then
*propose* a rule based on that review. Proposals live in a separate store and
never touch the active policy. Only an explicit :meth:`ReviewQueue.apply_proposal`
call returns a **new** policy version, and it requires the proposal to have
been accepted first.
"""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from .engine import ALLOW, DENY, PolicyEngineError, Policy, Rule
from .task_contract import REVIEW_REQUIRED, TaskContract, TaskResult

PENDING = "pending"
RESOLVED = "resolved"

#: Reviewer decisions. A reviewer cannot "escalate again": the item is resolved.
REVIEWER_DECISIONS = (ALLOW, DENY)

PROPOSAL_PENDING = "pending"
PROPOSAL_ACCEPTED = "accepted"
PROPOSAL_REJECTED = "rejected"
PROPOSAL_APPLIED = "applied"


class ReviewQueueError(PolicyEngineError):
    """Base class for review queue errors."""


class NotEscalatedError(ReviewQueueError, ValueError):
    """Only escalated / review_required tasks can be queued."""


class ReviewNotFoundError(ReviewQueueError, KeyError):
    """No review item with that id."""

    def __str__(self) -> str:  # KeyError would otherwise repr() the message
        return str(self.args[0]) if self.args else ""


class ProposalNotFoundError(ReviewQueueError, KeyError):
    """No proposal with that id."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


class InvalidStateError(ReviewQueueError):
    """The operation is not allowed in the item's / proposal's current state."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class ReviewItem:
    """A queued escalation and, once resolved, the reviewer's decision."""

    review_id: str
    contract: TaskContract
    result: TaskResult
    status: str = PENDING
    created_at: str = field(default_factory=_now)
    reviewer: str | None = None
    reviewer_decision: str | None = None
    note: str | None = None
    resolved_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "review_id": self.review_id,
            "status": self.status,
            "created_at": self.created_at,
            "contract": self.contract.to_dict(),
            "result": self.result.to_dict(),
            "reviewer": self.reviewer,
            "reviewer_decision": self.reviewer_decision,
            "note": self.note,
            "resolved_at": self.resolved_at,
        }


@dataclass
class RuleProposal:
    """A candidate rule derived from a review. Stored apart from the policy."""

    proposal_id: str
    review_id: str
    rule: Rule
    rationale: str = ""
    proposed_by: str | None = None
    status: str = PROPOSAL_PENDING
    created_at: str = field(default_factory=_now)
    decided_by: str | None = None
    applied_policy_version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "review_id": self.review_id,
            "rule": self.rule.to_dict(),
            "rationale": self.rationale,
            "proposed_by": self.proposed_by,
            "status": self.status,
            "created_at": self.created_at,
            "decided_by": self.decided_by,
            "applied_policy_version": self.applied_policy_version,
        }


class ReviewQueue:
    """In-memory queue of escalated tasks plus a separate proposal store."""

    def __init__(self) -> None:
        self._items: dict[str, ReviewItem] = {}
        self._proposals: dict[str, RuleProposal] = {}
        self._review_seq = itertools.count(1)
        self._proposal_seq = itertools.count(1)

    def __len__(self) -> int:
        return len(self._items)

    # -- queue ------------------------------------------------------------
    def submit(self, contract: TaskContract, result: TaskResult) -> ReviewItem:
        """Queue an escalated task. Anything not ``review_required`` is rejected."""
        if not isinstance(contract, TaskContract) or not isinstance(result, TaskResult):
            raise TypeError("submit() needs a TaskContract and a TaskResult")
        if result.status != REVIEW_REQUIRED:
            raise NotEscalatedError(
                f"only review_required tasks can be queued; task {result.task_id!r} "
                f"has status {result.status!r}"
            )
        if result.task_id != contract.task_id:
            raise ReviewQueueError(
                f"result task_id {result.task_id!r} does not match contract {contract.task_id!r}"
            )
        for item in self._items.values():
            if item.contract.task_id == contract.task_id:
                raise ReviewQueueError(f"task {contract.task_id!r} is already in the queue")
        review_id = f"rev-{next(self._review_seq):04d}"
        item = ReviewItem(review_id=review_id, contract=contract, result=result)
        self._items[review_id] = item
        return item

    def evaluate_and_submit(self, engine: Any, contract: TaskContract) -> TaskResult:
        """Evaluate ``contract``; queue it only if it escalated. Returns the result."""
        result = contract.evaluate(engine)
        if result.review_required:
            self.submit(contract, result)
        return result

    def list(self, status: str | None = None) -> list[ReviewItem]:
        if status not in (None, PENDING, RESOLVED):
            raise ValueError(f"status must be None, {PENDING!r} or {RESOLVED!r}")
        return [i for i in self._items.values() if status is None or i.status == status]

    def get(self, review_id: str) -> ReviewItem:
        try:
            return self._items[review_id]
        except KeyError:
            raise ReviewNotFoundError(f"no review item {review_id!r}") from None

    def resolve(self, review_id: str, decision: str, reviewer: str, note: str = "") -> ReviewItem:
        """Record a human reviewer's decision (``allow`` or ``deny``) and note."""
        item = self.get(review_id)
        if decision not in REVIEWER_DECISIONS:
            raise ValueError(f"reviewer decision must be one of {REVIEWER_DECISIONS}")
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ValueError("reviewer must be a non-empty string")
        if item.status == RESOLVED:
            raise InvalidStateError(f"review {review_id!r} is already resolved")
        item.status = RESOLVED
        item.reviewer = reviewer
        item.reviewer_decision = decision
        item.note = note
        item.resolved_at = _now()
        return item

    # -- proposal loop ----------------------------------------------------
    def propose_rule(
        self,
        review_id: str,
        rule_id: str,
        *,
        match: Mapping[str, Any] | None = None,
        effect: str | None = None,
        description: str = "",
        rationale: str = "",
        proposed_by: str | None = None,
    ) -> RuleProposal:
        """Turn a resolved review into a *proposed* rule.

        Defaults: ``effect`` is the reviewer's decision; ``match`` is the task's
        exact ``action_type`` and ``requester`` (deliberately narrow). The active
        policy is not touched.
        """
        item = self.get(review_id)
        if item.status != RESOLVED:
            raise InvalidStateError("a rule can only be proposed from a resolved review")
        if match is None:
            match = {
                "action_type": item.contract.action_type,
                "requester": item.contract.requester,
            }
        rule = Rule(
            id=rule_id,
            effect=effect if effect is not None else item.reviewer_decision,
            match=copy.deepcopy(dict(match)),
            description=description or f"Proposed from review {review_id}",
        )
        proposal_id = f"prop-{next(self._proposal_seq):04d}"
        proposal = RuleProposal(
            proposal_id=proposal_id,
            review_id=review_id,
            rule=rule,
            rationale=rationale or (item.note or ""),
            proposed_by=proposed_by or item.reviewer,
        )
        self._proposals[proposal_id] = proposal
        return proposal

    def list_proposals(self, status: str | None = None) -> list[RuleProposal]:
        return [p for p in self._proposals.values() if status is None or p.status == status]

    def get_proposal(self, proposal_id: str) -> RuleProposal:
        try:
            return self._proposals[proposal_id]
        except KeyError:
            raise ProposalNotFoundError(f"no proposal {proposal_id!r}") from None

    def accept_proposal(self, proposal_id: str, approver: str) -> RuleProposal:
        proposal = self.get_proposal(proposal_id)
        if proposal.status != PROPOSAL_PENDING:
            raise InvalidStateError(f"proposal {proposal_id!r} is {proposal.status}, not pending")
        if not isinstance(approver, str) or not approver.strip():
            raise ValueError("approver must be a non-empty string")
        proposal.status = PROPOSAL_ACCEPTED
        proposal.decided_by = approver
        return proposal

    def reject_proposal(self, proposal_id: str, approver: str) -> RuleProposal:
        proposal = self.get_proposal(proposal_id)
        if proposal.status != PROPOSAL_PENDING:
            raise InvalidStateError(f"proposal {proposal_id!r} is {proposal.status}, not pending")
        if not isinstance(approver, str) or not approver.strip():
            raise ValueError("approver must be a non-empty string")
        proposal.status = PROPOSAL_REJECTED
        proposal.decided_by = approver
        return proposal

    def apply_proposal(self, proposal_id: str, policy: Policy) -> Policy:
        """Explicit apply step: return a NEW policy (version + 1) with the rule added.

        ``policy`` is not modified; the caller decides whether to adopt the result
        (e.g. ``engine = PolicyEngine(new_policy)``). Requires an accepted proposal.
        """
        proposal = self.get_proposal(proposal_id)
        if proposal.status != PROPOSAL_ACCEPTED:
            raise InvalidStateError(
                f"proposal {proposal_id!r} is {proposal.status}; only accepted proposals can be applied"
            )
        new_policy = policy.with_rule(proposal.rule)  # raises on duplicate id
        proposal.status = PROPOSAL_APPLIED
        proposal.applied_policy_version = new_policy.version
        return new_policy
