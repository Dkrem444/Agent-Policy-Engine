"""Load a universal task request and print its policy decision."""

import json
from pathlib import Path

from policy_engine import (
    DecisionResponse,
    Policy,
    PolicyEngine,
    UniversalTaskContract,
)


def main() -> None:
    examples_dir = Path(__file__).resolve().parent
    contract = UniversalTaskContract.from_json_file(
        examples_dir / "universal_task_contract.json"
    )

    policy = Policy.from_json_file(examples_dir / "sample-policy.json")
    result = contract.to_task_contract().evaluate(PolicyEngine(policy))
    response = DecisionResponse.from_task_result(result)
    print(json.dumps(response.to_dict(), indent=2))


if __name__ == "__main__":
    main()
