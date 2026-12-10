"""Escalate -> review -> propose -> accept -> apply (new policy version)."""

import _paths
from _paths import SAMPLE_POLICY

from policy_engine import PolicyEngine, Policy, ReviewQueue, TaskContract


def main() -> None:
    policy_v1 = Policy.load(SAMPLE_POLICY)
    engine = PolicyEngine(policy_v1)
    queue = ReviewQueue()

    contract = TaskContract(requester="agent:scheduler", action_type="calendar.invite",
                            action_parameters={"attendees": 3})
    result = queue.evaluate_and_submit(engine, contract)
    print("first evaluation:", result.status)

    # Allowed tasks are not queued (the queue would reject them).
    queue.evaluate_and_submit(engine, TaskContract(requester="agent:a", action_type="file.read"))
    print("queue size:", len(queue), "(only the escalation)")

    item = queue.list("pending")[0]
    queue.resolve(item.review_id, "allow", reviewer="alice", note="Invites are harmless.")
    proposal = queue.propose_rule(
        item.review_id, "allow-calendar-invite",
        match={"action_type": "calendar.invite"},
        description="Calendar invites are allowed",
    )
    print("proposed:", proposal.proposal_id, "- active policy still v%d" % engine.version)
    assert engine.evaluate(contract).decision == "escalate"  # unchanged!

    queue.accept_proposal(proposal.proposal_id, approver="bob")
    policy_v2 = queue.apply_proposal(proposal.proposal_id, policy_v1)  # explicit apply
    print(f"applied: new policy version v{policy_v2.version}; old policy still v{policy_v1.version}")

    engine_v2 = PolicyEngine(policy_v2)
    print("re-evaluation under v2:", engine_v2.evaluate(contract).decision)
    assert engine_v2.evaluate(contract).decision == "allow"


if __name__ == "__main__":
    main()
