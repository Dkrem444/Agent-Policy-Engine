"""An in-memory queue for tasks that need human review."""

from __future__ import annotations

from .task_contract import TaskResult


class ReviewQueue:
    """Store evaluated tasks whose status is ``review_required``."""

    def __init__(self) -> None:
        self._tasks: list[TaskResult] = []

    def add(self, task: TaskResult) -> None:
        """Add a review-required task; reject results with other statuses."""
        if not isinstance(task, TaskResult):
            raise TypeError("ReviewQueue accepts TaskResult instances.")
        if task.status != "review_required":
            raise ValueError("Only tasks with status 'review_required' can be queued.")
        self._tasks.append(task)

    @property
    def tasks(self) -> tuple[TaskResult, ...]:
        """Return queued tasks in the order they were added."""
        return tuple(self._tasks)

    def __len__(self) -> int:
        return len(self._tasks)
