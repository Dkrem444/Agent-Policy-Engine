"""Build a TaskContract, evaluate it, and round-trip it through JSON."""

import _paths
from _paths import HERE, SAMPLE_POLICY

from policy_engine import PolicyEngine, TaskContract, TaskResult


def main() -> None:
    engine = PolicyEngine.from_file(SAMPLE_POLICY)

    contract = TaskContract(
        requester="agent:billing-bot",
        action_type="payment.send",
        action_parameters={"amount": 20, "currency": "USD"},
    )
    result = contract.evaluate(engine)
    print(f"{contract.task_id}: status={result.status} decision={result.decision}")
    print("reason:", result.reason)

    # JSON round-trip.
    assert TaskContract.from_json(contract.to_json()) == contract
    assert TaskResult.from_json(result.to_json()) == result
    print("JSON round-trip OK")

    # The universal example file for external agents.
    text = (HERE / "universal_task_contract.example.json").read_text()
    external = TaskContract.from_json(text)
    ext_result = external.evaluate(engine)
    print(f"{external.task_id}: status={ext_result.status} (rules {list(ext_result.evidence.matched_rule_ids)})")
    assert ext_result.status == "review_required"  # $120 > $50


if __name__ == "__main__":
    main()
