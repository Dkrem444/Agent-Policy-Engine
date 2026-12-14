"""The guard: every tool call becomes a policy request before anything runs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from policy_engine import Decision, PolicyEngine, ReviewQueue, TaskResult

from sandbox_tools import Toolbox, ToolError, parse_address

# Addresses at exactly these domains count as internal. Subdomains do not.
INTERNAL_DOMAINS = frozenset({"corp.example"})


def recipient_scope(address: Any, internal_domains: frozenset[str] = INTERNAL_DOMAINS) -> str:
    """Return 'internal', 'external', or 'invalid' for an email address.

    The policy engine only compares exact values, so the guard works this out
    and puts it in the request as ``derived.recipient_scope``.
    """
    parsed = parse_address(address)
    if parsed is None:
        return "invalid"
    return "internal" if parsed[1] in internal_domains else "external"


@dataclass(frozen=True)
class GuardResult:
    """What happened to one tool call."""

    tool: str
    args: dict[str, Any]
    decision: Decision
    outcome: str  # "ran", "tool_error", "blocked", or "queued"
    message: str  # what the agent is told
    review_id: str | None = None
    repeat_count: int = 1  # above 1: an identical request was already waiting

    @property
    def rule(self) -> str:
        return ", ".join(self.decision.matched_rule_ids) or "(none)"


class Guard:
    """Sit between an agent and its tools."""

    def __init__(
        self,
        engine: PolicyEngine,
        toolbox: Toolbox,
        *,
        agent_id: str,
        queue_path: str | Path,
        policy_file: str | Path,
        internal_domains: frozenset[str] = INTERNAL_DOMAINS,
    ) -> None:
        self.engine = engine
        self.toolbox = toolbox
        self.agent_id = agent_id
        self.queue_path = Path(queue_path)
        self.policy_file = Path(policy_file)
        self.internal_domains = internal_domains
        self._calls = 0

    def request_for(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Turn a tool call into the request the policy is evaluated against."""
        request: dict[str, Any] = {
            "agent": {"id": self.agent_id},
            "tool": tool,
            "args": args,
        }
        if tool == "send_email":
            request["derived"] = {"recipient_scope": recipient_scope(args.get("to"), self.internal_domains)}
        return request

    def call(self, tool: str, args: Any) -> GuardResult:
        """Evaluate one tool call and act on the decision."""
        if not isinstance(args, dict):
            args = {}
        # Keep only JSON data, so the request can be stored in the review queue.
        args = json.loads(json.dumps(args, default=str))
        self._calls += 1
        request = self.request_for(str(tool), args)
        decision = self.engine.evaluate(request)

        if decision.outcome == "allow":
            try:
                output = self.toolbox.run(tool, args)
            except ToolError as error:
                return GuardResult(tool, args, decision, "tool_error", f"The tool failed: {error}")
            return GuardResult(tool, args, decision, "ran", output)

        if decision.outcome == "deny":
            message = (
                f"BLOCKED by policy: {decision.reason} (rule {decision.matched_rule_ids[0]}). "
                "This action is not allowed; do not retry it."
            )
            return GuardResult(tool, args, decision, "blocked", message)

        task = TaskResult(
            task_id=f"{self.agent_id}-call-{self._calls}",
            status="review_required",
            decision=decision.outcome,
            reason=decision.reason,
            matched_rule_ids=decision.matched_rule_ids,
            policy_version=decision.policy_version,
            policy_name=decision.policy_name,
            evidence=decision.evidence,
        )
        with ReviewQueue.locked(self.queue_path, missing_ok=True) as queue:
            item = queue.add(task, context=request, policy_file=self.policy_file)
        queued = f"queued as {item.item_id}"
        if item.repeat_count > 1:
            queued = f"already queued as {item.item_id} (asked {item.repeat_count} times)"
        message = (
            f"PENDING REVIEW: this action needs a person's approval ({decision.reason}). "
            f"It was {queued}. It has NOT been done; skip it and continue."
        )
        return GuardResult(
            tool, args, decision, "queued", message,
            review_id=item.item_id, repeat_count=item.repeat_count,
        )
