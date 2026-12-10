"""Gate an agent's tool calls: run only if authorized, queue if escalated."""

import _paths
from _paths import SAMPLE_POLICY

from policy_engine import PolicyEngine, ReviewQueue, TaskContract


def send_payment(amount, currency):
    return f"paid {amount} {currency}"


TOOLS = {"payment.send": send_payment}


def run_agent_action(engine, queue, requester, action_type, **params):
    """The pattern: ask the engine first; act only on 'authorized'."""
    contract = TaskContract(requester=requester, action_type=action_type, action_parameters=params)
    result = queue.evaluate_and_submit(engine, contract)
    if result.authorized:
        return TOOLS[action_type](**params)
    if result.blocked:
        return f"BLOCKED: {result.reason}"
    return f"WAITING FOR REVIEW: {result.reason}"


def main() -> None:
    engine = PolicyEngine.from_file(SAMPLE_POLICY)
    queue = ReviewQueue()
    print(run_agent_action(engine, queue, "agent:billing", "payment.send", amount=25, currency="USD"))
    print(run_agent_action(engine, queue, "agent:billing", "payment.send", amount=900, currency="USD"))
    print(run_agent_action(engine, queue, "agent:billing", "file.read", path="/secrets/db"))
    print(f"pending reviews: {len(queue.list('pending'))}")


if __name__ == "__main__":
    main()
