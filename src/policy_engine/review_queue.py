"""A queue of escalated tasks for a person to handle, in memory or in a JSON file.

The queue can be used purely in memory, as before, or saved to and loaded from
a JSON file so a person can review escalations later from the command line.
Every review action records the reviewer, the reason, and a UTC timestamp.
Nothing in this module changes a policy file in place: adding a rule writes a
new policy file, and only when a reviewer asks for it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from ._files import write_json_atomic
from ._lock import QueueLock, QueueLockTimeout, lock_path_for
from .engine import Outcome, PolicyEngine
from .policy_update import (
    build_policy_with_rule,
    bump_version,
    default_output_path,
    default_position,
    read_policy_file,
)
from .rule_proposal import RuleProposal
from .task_contract import TaskResult

ItemStatus = Literal["pending", "decided", "rule_added", "dismissed"]
_ITEM_STATUSES = {"pending", "decided", "rule_added", "dismissed"}

QUEUE_FORMAT = "policy-engine-review-queue"
QUEUE_FORMAT_VERSION = 1
_ID_PREFIX = "esc-"


class ReviewError(ValueError):
    """Raised when a review action is not allowed, such as an unknown item ID."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReviewError(f"{label} must be a non-empty string.")
    return value.strip()


def _task_from_dict(data: Any) -> TaskResult:
    if not isinstance(data, Mapping):
        raise ReviewError("Review item 'task' must be a JSON object.")
    try:
        task = TaskResult(
            task_id=data["task_id"],
            status=data["status"],
            decision=data["decision"],
            reason=data["reason"],
            matched_rule_ids=tuple(data["matched_rule_ids"]),
            policy_version=data["policy_version"],
            policy_name=data["policy"],
            evidence=data["evidence"],
        )
    except (KeyError, TypeError) as error:
        raise ReviewError(f"Review item 'task' is missing or has a bad field: {error}.") from None
    if task.status != "review_required":
        raise ReviewError("Review item tasks must have status 'review_required'.")
    return task


def duplicate_key(task: TaskResult, context: Mapping[str, Any] | None) -> str | None:
    """Return the key two escalations share when they are the same request.

    The key is canonical JSON (sorted keys, no extra spaces) of the original
    request context plus the decision's identity: policy name, policy version,
    outcome, reason, and matched rule IDs. The task ID, the evidence (which
    follows from the context and policy), and the policy file path are not part
    of it. A request with no stored context has no key, so it is never grouped.
    """
    if context is None:
        return None
    return json.dumps(
        {
            "context": context,
            "policy": task.policy_name,
            "policy_version": task.policy_version,
            "outcome": task.decision,
            "reason": task.reason,
            "matched_rule_ids": list(task.matched_rule_ids),
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _decision_summary(decision: Any) -> dict[str, Any]:
    return {
        "outcome": decision.outcome,
        "reason": decision.reason,
        "matched_rule_ids": list(decision.matched_rule_ids),
        "policy_version": decision.policy_version,
    }


@dataclass
class ReviewItem:
    """One escalated task, the request that produced it, and how it was handled."""

    item_id: str
    task: TaskResult
    context: Mapping[str, Any] | None = None
    policy_file: str | None = None
    created_at: str = field(default_factory=_now)
    status: ItemStatus = "pending"
    proposals: list[RuleProposal] = field(default_factory=list)
    resolution: dict[str, Any] | None = None
    # How many identical requests this item stands for, and when the latest
    # arrived. See ReviewQueue.add(). Older queue files lack these fields.
    repeat_count: int = 1
    last_seen_at: str | None = None
    last_task_id: str | None = None

    def __post_init__(self) -> None:
        if self.last_seen_at is None:
            self.last_seen_at = self.created_at
        if self.last_task_id is None:
            self.last_task_id = self.task.task_id

    @property
    def pending_proposal(self) -> RuleProposal | None:
        """Return the proposal waiting for review, if there is one."""
        for proposal in reversed(self.proposals):
            if proposal.status == "pending":
                return proposal
        return None

    def checked_fields(self) -> dict[str, Any]:
        """Return each request field the policy checked, with its actual value.

        Fields missing from the request are left out. This is the default
        ``when`` for a rule added from this item.
        """
        fields: dict[str, Any] = {}
        for rule in self.task.evidence.get("evaluated_rules", []):
            for condition in rule.get("conditions", []):
                path = condition.get("path")
                if condition.get("present") and path not in fields:
                    fields[path] = condition.get("actual")
        return fields

    def missing_fields(self) -> list[str]:
        """Return the checked paths that were not present in the request."""
        missing: list[str] = []
        for rule in self.task.evidence.get("evaluated_rules", []):
            for condition in rule.get("conditions", []):
                path = condition.get("path")
                if not condition.get("present") and path not in missing:
                    missing.append(path)
        return missing

    def seen_text(self) -> str:
        """Return a short sentence such as "asked 3 times, last seen <UTC time>"."""
        times = "1 time" if self.repeat_count == 1 else f"{self.repeat_count} times"
        return f"asked {times}, last seen {self.last_seen_at}"

    def summary(self) -> dict[str, Any]:
        """Return the short form shown by ``review list``."""
        return {
            "id": self.item_id,
            "status": self.status,
            "created_at": self.created_at,
            "task_id": self.task.task_id,
            "repeat_count": self.repeat_count,
            "last_seen_at": self.last_seen_at,
            "last_task_id": self.last_task_id,
            "seen": self.seen_text(),
            "reason": self.task.reason,
            "matched_rule_ids": list(self.task.matched_rule_ids),
            "policy": self.task.policy_name,
            "policy_version": self.task.policy_version,
            "checked_fields": self.checked_fields(),
            "missing_fields": self.missing_fields(),
            "pending_proposal": self.pending_proposal is not None,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.item_id,
            "created_at": self.created_at,
            "status": self.status,
            "task": self.task.to_dict(),
            "context": None if self.context is None else dict(self.context),
            "policy_file": self.policy_file,
            "proposals": [proposal.to_dict() for proposal in self.proposals],
            "resolution": None if self.resolution is None else dict(self.resolution),
            "repeat_count": self.repeat_count,
            "last_seen_at": self.last_seen_at,
            "last_task_id": self.last_task_id,
        }

    @classmethod
    def from_dict(cls, data: Any) -> ReviewItem:
        if not isinstance(data, Mapping):
            raise ReviewError("Each review item must be a JSON object.")
        item_id = _require_text(data.get("id"), "Review item 'id'")
        status = data.get("status")
        if status not in _ITEM_STATUSES:
            raise ReviewError(f"Review item '{item_id}' has an unknown status: {status!r}.")
        context = data.get("context")
        if context is not None and not isinstance(context, Mapping):
            raise ReviewError(f"Review item '{item_id}' 'context' must be an object or null.")
        resolution = data.get("resolution")
        if (status == "pending") != (resolution is None):
            raise ReviewError(
                f"Review item '{item_id}' must have a resolution exactly when it is not pending."
            )
        repeat_count = data.get("repeat_count", 1)
        if not isinstance(repeat_count, int) or isinstance(repeat_count, bool) or repeat_count < 1:
            raise ReviewError(
                f"Review item '{item_id}' 'repeat_count' must be a whole number of at least 1."
            )
        last_seen_at = data.get("last_seen_at")
        if last_seen_at is not None:
            last_seen_at = _require_text(last_seen_at, "Review item 'last_seen_at'")
        last_task_id = data.get("last_task_id")
        if last_task_id is not None:
            last_task_id = _require_text(last_task_id, "Review item 'last_task_id'")
        raw_proposals = data.get("proposals", [])
        if not isinstance(raw_proposals, list):
            raise ReviewError(f"Review item '{item_id}' 'proposals' must be a list.")
        return cls(
            item_id=item_id,
            task=_task_from_dict(data.get("task")),
            context=context,
            policy_file=data.get("policy_file"),
            created_at=_require_text(data.get("created_at"), "Review item 'created_at'"),
            status=status,
            proposals=[RuleProposal.from_dict(p) for p in raw_proposals],
            resolution=None if resolution is None else dict(resolution),
            repeat_count=repeat_count,
            last_seen_at=last_seen_at,
            last_task_id=last_task_id,
        )


class ReviewQueue:
    """Store evaluated tasks whose status is ``review_required``.

    In memory, the queue works as before: ``add()`` and ``tasks``. To keep the
    queue between runs, use ``save(path)`` and ``ReviewQueue.load(path)``.
    """

    def __init__(self) -> None:
        self._items: list[ReviewItem] = []
        self._next_id = 1
        self.path: Path | None = None

    # -- queue contents -----------------------------------------------------
    def add(
        self,
        task: TaskResult,
        *,
        context: Mapping[str, Any] | None = None,
        policy_file: str | Path | None = None,
        group_repeats: bool = True,
    ) -> ReviewItem:
        """Add a review-required task; reject results with other statuses.

        Pass the evaluated ``context`` so a reviewer can later check a new rule
        against the original request.

        Repeated requests are grouped. If a **pending** item already has the same
        context and the same decision (see ``duplicate_key``), no new item is
        made: that item's ``repeat_count`` goes up by one, and its
        ``last_seen_at`` and ``last_task_id`` are updated. It is returned, so
        ``item.repeat_count > 1`` tells the caller the request was merged. Items
        that are already decided, given a rule, or dismissed are never merged
        into, and a request with no context is never merged. If several pending
        items match, the oldest one is used. Pass ``group_repeats=False`` to
        always create a new item.
        """
        if not isinstance(task, TaskResult):
            raise TypeError("ReviewQueue accepts TaskResult instances.")
        if task.status != "review_required":
            raise ValueError("Only tasks with status 'review_required' can be queued.")
        if context is not None and not isinstance(context, Mapping):
            raise TypeError("Review item context must be a mapping.")
        stored = None if context is None else json.loads(json.dumps(context))
        if group_repeats:
            key = duplicate_key(task, stored)
            if key is not None:
                for existing in self._items:
                    if existing.status == "pending" and duplicate_key(existing.task, existing.context) == key:
                        existing.repeat_count += 1
                        existing.last_seen_at = _now()
                        existing.last_task_id = task.task_id
                        return existing
        item = ReviewItem(
            item_id=f"{_ID_PREFIX}{self._next_id}",
            task=task,
            context=stored,
            policy_file=None if policy_file is None else str(policy_file),
        )
        self._next_id += 1
        self._items.append(item)
        return item

    @property
    def tasks(self) -> tuple[TaskResult, ...]:
        """Return queued tasks in the order they were added."""
        return tuple(item.task for item in self._items)

    @property
    def items(self) -> tuple[ReviewItem, ...]:
        """Return all review items in the order they were added."""
        return tuple(self._items)

    def pending(self) -> tuple[ReviewItem, ...]:
        """Return items that still need a person, in arrival order."""
        return tuple(item for item in self._items if item.status == "pending")

    def get(self, item_id: str) -> ReviewItem:
        for item in self._items:
            if item.item_id == item_id:
                return item
        raise ReviewError(f"Unknown review item '{item_id}'.")

    def __len__(self) -> int:
        return len(self._items)

    # -- files --------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "format": QUEUE_FORMAT,
            "format_version": QUEUE_FORMAT_VERSION,
            "next_id": self._next_id,
            "items": [item.to_dict() for item in self._items],
        }

    @classmethod
    def from_dict(cls, data: Any) -> ReviewQueue:
        if not isinstance(data, Mapping) or data.get("format") != QUEUE_FORMAT:
            raise ReviewError(f"Not a review queue file (expected format '{QUEUE_FORMAT}').")
        if data.get("format_version") != QUEUE_FORMAT_VERSION:
            raise ReviewError(
                f"Unsupported review queue format_version: {data.get('format_version')!r}."
            )
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raise ReviewError("Review queue 'items' must be a list.")
        queue = cls()
        seen: set[str] = set()
        highest = 0
        for raw in raw_items:
            item = ReviewItem.from_dict(raw)
            if item.item_id in seen:
                raise ReviewError(f"Review item ID '{item.item_id}' is duplicated.")
            seen.add(item.item_id)
            suffix = item.item_id.removeprefix(_ID_PREFIX)
            if suffix.isdigit():
                highest = max(highest, int(suffix))
            queue._items.append(item)
        next_id = data.get("next_id", 1)
        if not isinstance(next_id, int) or isinstance(next_id, bool):
            raise ReviewError("Review queue 'next_id' must be a whole number.")
        # IDs are never reused, even if the file was edited by hand.
        queue._next_id = max(next_id, highest + 1)
        return queue

    @classmethod
    def load(cls, path: str | Path, *, missing_ok: bool = False) -> ReviewQueue:
        """Load a queue from a JSON file.

        With ``missing_ok=True``, a missing file gives an empty queue that
        ``save()`` will create.
        """
        file_path = Path(path)
        if missing_ok and not file_path.exists():
            queue = cls()
        else:
            with file_path.open(encoding="utf-8") as file:
                queue = cls.from_dict(json.load(file))
        queue.path = file_path
        return queue

    def save(self, path: str | Path | None = None) -> Path:
        """Write the queue to ``path`` (or the file it was loaded from) atomically."""
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ReviewError("No file to save to; pass a path.")
        write_json_atomic(target, self.to_dict())
        self.path = target
        return target

    @classmethod
    @contextmanager
    def locked(
        cls,
        path: str | Path,
        *,
        timeout: float | None = None,
        missing_ok: bool = False,
    ) -> Iterator[ReviewQueue]:
        """Load a queue under an exclusive lock, and save it if the block succeeds.

        The lock is the sidecar file ``<path>.lock``, held from before the queue is
        read until after it is written, so two processes cannot overwrite each
        other's changes. If the block raises, nothing is saved. The lock is
        always released. See ``policy_engine._lock`` for the stale-lock rule.
        """
        with QueueLock(path, timeout):
            queue = cls.load(path, missing_ok=missing_ok)
            yield queue
            queue.save(path)

    # -- review actions -----------------------------------------------------
    def _pending_item(self, item_id: str) -> ReviewItem:
        item = self.get(item_id)
        if item.status != "pending":
            raise ReviewError(f"Review item '{item_id}' is already {item.status}.")
        return item

    def decide(self, item_id: str, decision: str, *, reviewer: str, reason: str) -> ReviewItem:
        """Allow or deny this one request. The policy is not changed."""
        item = self._pending_item(item_id)
        if decision not in ("allow", "deny"):
            raise ReviewError("A one-time decision must be 'allow' or 'deny'.")
        reviewer = _require_text(reviewer, "Reviewer")
        reason = _require_text(reason, "Review reason")
        if item.pending_proposal is not None:
            raise ReviewError(
                f"Review item '{item_id}' has a pending rule proposal; "
                "approve it with add-rule or reject it first."
            )
        item.status = "decided"
        item.resolution = {
            "action": "decide",
            "decision": decision,
            "reviewer": reviewer,
            "reason": reason,
            "at": _now(),
        }
        return item

    def _new_proposal(
        self,
        item: ReviewItem,
        *,
        outcome: Outcome | None,
        reason: str,
        conditions: Mapping[str, Any] | None,
        proposed_by: str | None,
    ) -> RuleProposal:
        if outcome is None:
            raise ReviewError("Choose the rule's outcome: 'allow', 'deny', or 'escalate'.")
        if conditions is None:
            conditions = item.checked_fields()
            if not conditions:
                raise ReviewError(
                    f"Review item '{item.item_id}' has no checked request fields to use "
                    "as conditions; give the rule's 'when' explicitly."
                )
        if not isinstance(conditions, Mapping):
            raise ReviewError("Rule conditions ('when') must be a JSON object.")
        try:
            return RuleProposal.from_review_item(
                item.task,
                conditions=conditions,
                proposed_effect=outcome,
                reason=_require_text(reason, "Reason"),
                proposed_by=proposed_by,
            )
        except TypeError as error:
            raise ReviewError(str(error)) from None

    def propose(
        self,
        item_id: str,
        *,
        outcome: Outcome,
        reason: str,
        conditions: Mapping[str, Any] | None = None,
        proposed_by: str | None = None,
    ) -> RuleProposal:
        """Record a rule proposal on an item for someone to approve or reject later."""
        item = self._pending_item(item_id)
        if item.pending_proposal is not None:
            raise ReviewError(f"Review item '{item_id}' already has a pending proposal.")
        proposal = self._new_proposal(
            item, outcome=outcome, reason=reason, conditions=conditions, proposed_by=proposed_by
        )
        item.proposals.append(proposal)
        return proposal

    def add_rule(
        self,
        item_id: str,
        *,
        policy_file: str | Path,
        reviewer: str,
        reason: str,
        outcome: Outcome | None = None,
        conditions: Mapping[str, Any] | None = None,
        proposed_by: str | None = None,
        rule_reason: str | None = None,
        rule_id: str | None = None,
        position: int | None = None,
        new_version: str | None = None,
        out: str | Path | None = None,
        overwrite: bool = False,
    ) -> ReviewItem:
        """Approve a rule for this item and write it to a NEW policy file.

        If the item has a pending proposal, it is the rule approved (do not pass
        ``outcome`` or ``conditions``). Otherwise a proposal is made from
        ``outcome`` and ``conditions`` (default: the request fields the policy
        checked) and approved in the same step. The rule's ``reason`` (copied into
        future decisions) is ``rule_reason``, or the review reason if not given.

        The source policy file is never changed unless ``out`` points at it and
        ``overwrite`` is true. The new policy must load, and the new rule must
        decide this item's request; otherwise nothing is written.
        """
        item = self._pending_item(item_id)
        reviewer = _require_text(reviewer, "Reviewer")
        reason = _require_text(reason, "Review reason")

        proposal = item.pending_proposal
        is_new_proposal = proposal is None
        if proposal is not None and (
            outcome is not None or conditions is not None or rule_reason is not None
        ):
            raise ReviewError(
                f"Review item '{item_id}' has a pending proposal; approve it as it is "
                "(without an outcome or conditions) or reject it first."
            )
        if proposal is None:
            proposal = self._new_proposal(
                item,
                outcome=outcome,
                reason=reason if rule_reason is None else rule_reason,
                conditions=conditions,
                proposed_by=proposed_by,
            )
        # Check the approval up front (self-approval, empty fields) so nothing
        # is written when it would be refused.
        proposal._check_review("approved", reviewer, reason)

        source = Path(policy_file)
        raw_policy, policy = read_policy_file(source)
        if policy.name != item.task.policy_name:
            raise ReviewError(
                f"Policy '{policy.name}' is not the policy this item was escalated under "
                f"('{item.task.policy_name}')."
            )
        new_version = new_version if new_version is not None else bump_version(policy.version)
        rule_id = _require_text(rule_id, "Rule ID") if rule_id is not None else f"review-{item.item_id}"
        if position is None:
            position = default_position(policy, item.context, item.task.matched_rule_ids)
        rule = {
            "id": rule_id,
            "outcome": proposal.proposed_effect,
            "reason": proposal.reason,
            "when": dict(proposal.conditions),
        }
        updated_raw, updated_policy = build_policy_with_rule(
            raw_policy, rule, position=position, new_version=new_version
        )

        new_decision = None
        if item.context is not None:
            decision = PolicyEngine(updated_policy).evaluate(item.context)
            if decision.matched_rule_ids != (rule_id,):
                decided_by = ", ".join(decision.matched_rule_ids) or "no rule"
                raise ReviewError(
                    f"The new rule would not decide this request at position {position} "
                    f"(it is decided by {decided_by}); change the conditions or the position."
                )
            new_decision = _decision_summary(decision)

        target = Path(out) if out is not None else default_output_path(source, updated_policy.version)
        if not overwrite:
            if target.resolve() == source.resolve():
                raise ReviewError(
                    "Refusing to overwrite the source policy file; choose another output "
                    "path or ask for overwrite explicitly."
                )
            if target.exists():
                raise ReviewError(
                    f"Output file '{target}' already exists; choose another path or ask "
                    "for overwrite explicitly."
                )

        write_json_atomic(target, updated_raw)

        proposal.approve(reviewer, reason)
        if is_new_proposal:
            item.proposals.append(proposal)
        item.status = "rule_added"
        item.resolution = {
            "action": "add_rule",
            "reviewer": reviewer,
            "reason": reason,
            "at": proposal.reviewed_at,
            "rule": rule,
            "position": position,
            "policy_file": str(source),
            "old_version": policy.version,
            "new_policy_file": str(target),
            "new_version": updated_policy.version,
            "new_decision": new_decision,
        }
        return item

    def reject(self, item_id: str, *, reviewer: str, reason: str) -> ReviewItem:
        """Reject the item's pending proposal, or dismiss the item if there is none.

        Rejecting a proposal keeps the item pending, so it can still be decided
        or get another proposal. Dismissing closes the item with no decision and
        no rule; a dismissed request is never treated as allowed.
        """
        item = self._pending_item(item_id)
        reviewer = _require_text(reviewer, "Reviewer")
        reason = _require_text(reason, "Review reason")
        proposal = item.pending_proposal
        if proposal is not None:
            proposal.reject(reviewer, reason)
            return item
        item.status = "dismissed"
        item.resolution = {
            "action": "dismiss",
            "reviewer": reviewer,
            "reason": reason,
            "at": _now(),
        }
        return item
