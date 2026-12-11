"""Load a universal task request and print its policy decision."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Mapping

from policy_engine import Policy, PolicyEngine, TaskContract, TaskResult

Decision = Literal["allow", "deny", "escalate"]
TaskStatus = Literal["authorized", "blocked", "review_required"]


@dataclass(frozen=True)
class UniversalTaskContract:
    """Portable request details an agent can send for policy evaluation."""

    request_id: str
    requester: Mapping[str, str]
    action_type: str
    action_parameters: Mapping[str, Any]
    context: Mapping[str, Any]

    def to_task_contract(self) -> TaskContract:
        """Adapt the universal fields to this project's TaskContract."""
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
    decision: Decision
    reason: str
    matched_rule_ids: tuple[str, ...]
    policy_version: str
    policy: str
    evidence: Mapping[str, Any]

    @classmethod
    def from_task_result(cls, result: TaskResult) -> "DecisionResponse":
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


def main() -> None:
    examples_dir = Path(__file__).resolve().parent
    request_data = json.loads(
        (examples_dir / "universal_task_contract.json").read_text(encoding="utf-8")
    )
    contract = UniversalTaskContract(
        request_id=request_data["request_id"],
        requester=request_data["requester"],
        action_type=request_data["action_type"],
        action_parameters=request_data["action_parameters"],
        context=request_data["context"],
    )

    policy = Policy.from_json_file(examples_dir / "sample-policy.json")
    result = contract.to_task_contract().evaluate(PolicyEngine(policy))
    response = DecisionResponse.from_task_result(result)
    print(json.dumps(asdict(response), indent=2))


if __name__ == "__main__":
    main()
