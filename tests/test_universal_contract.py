import json
import unittest
from pathlib import Path

from policy_engine import (
    DecisionResponse,
    Policy,
    PolicyEngine,
    TaskContract,
    UniversalTaskContract,
)

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

REQUEST = {
    "request_id": "request-001",
    "requester": {"id": "agent-42", "type": "agent"},
    "action_type": "read",
    "action_parameters": {"document": {"classification": "restricted"}},
    "context": {"user": {"id": "user-001", "role": "reader", "suspended": False}},
}


class UniversalTaskContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = PolicyEngine(
            Policy.from_json_file(EXAMPLES / "sample-policy.json")
        )

    def test_loads_the_shipped_example_request(self) -> None:
        contract = UniversalTaskContract.from_json_file(
            EXAMPLES / "universal_task_contract.json"
        )
        self.assertEqual(contract.request_id, "request-001")
        self.assertEqual(contract.action_type, "read")
        self.assertEqual(contract.to_dict(), REQUEST)

    def test_example_request_does_not_embed_the_response_format(self) -> None:
        data = json.loads((EXAMPLES / "universal_task_contract.json").read_text())
        self.assertNotIn("expected_decision_response_format", data)
        described = json.loads((EXAMPLES / "decision_response_format.json").read_text())
        self.assertIn("expected_decision_response_format", described)

    def test_from_json_text_and_to_dict_round_trip(self) -> None:
        contract = UniversalTaskContract.from_json(json.dumps(REQUEST))
        self.assertEqual(contract.to_dict(), REQUEST)
        self.assertEqual(
            UniversalTaskContract.from_mapping(contract.to_dict()).to_dict(), REQUEST
        )

    def test_parameters_and_context_are_optional(self) -> None:
        contract = UniversalTaskContract.from_mapping(
            {
                "request_id": "r2",
                "requester": {"id": "agent-1"},
                "action_type": "read",
            }
        )
        self.assertEqual(dict(contract.action_parameters), {})
        self.assertEqual(dict(contract.context), {})

    def test_adapts_to_task_contract_like_the_example_did(self) -> None:
        task = UniversalTaskContract.from_mapping(REQUEST).to_task_contract()
        self.assertIsInstance(task, TaskContract)
        self.assertEqual(task.task_id, "request-001")
        self.assertEqual(task.action, "read")
        self.assertEqual(
            dict(task.action_details),
            {
                "user": {"id": "user-001", "role": "reader", "suspended": False},
                "document": {"classification": "restricted"},
                "requester": {"id": "agent-42", "type": "agent"},
            },
        )

    def test_evaluates_to_the_same_result_as_task_contract(self) -> None:
        result = (
            UniversalTaskContract.from_mapping(REQUEST)
            .to_task_contract()
            .evaluate(self.engine)
        )
        self.assertEqual(result.status, "review_required")
        self.assertEqual(result.decision, "escalate")
        self.assertEqual(result.matched_rule_ids, ("escalate-restricted-documents",))

    def test_invalid_requests_are_rejected(self) -> None:
        cases = {
            "not an object": ["request"],
            "missing request_id": {k: v for k, v in REQUEST.items() if k != "request_id"},
            "missing requester": {k: v for k, v in REQUEST.items() if k != "requester"},
            "empty action_type": {**REQUEST, "action_type": "  "},
            "requester not an object": {**REQUEST, "requester": "agent-42"},
            "requester without id": {**REQUEST, "requester": {"type": "agent"}},
            "context not an object": {**REQUEST, "context": []},
            "unknown field": {
                **REQUEST,
                "expected_decision_response_format": {"task_id": "string"},
            },
        }
        for label, data in cases.items():
            with self.subTest(case=label):
                with self.assertRaises((ValueError, TypeError)):
                    UniversalTaskContract.from_mapping(data)

    def test_malformed_json_is_rejected(self) -> None:
        with self.assertRaises(json.JSONDecodeError):
            UniversalTaskContract.from_json("{bad")


class DecisionResponseTests(unittest.TestCase):
    def setUp(self) -> None:
        engine = PolicyEngine(Policy.from_json_file(EXAMPLES / "sample-policy.json"))
        self.result = (
            UniversalTaskContract.from_mapping(REQUEST)
            .to_task_contract()
            .evaluate(engine)
        )

    def test_response_matches_task_result(self) -> None:
        response = DecisionResponse.from_task_result(self.result)
        self.assertEqual(response.to_dict(), self.result.to_dict())
        self.assertEqual(
            list(response.to_dict()),
            [
                "task_id",
                "status",
                "decision",
                "reason",
                "matched_rule_ids",
                "policy_version",
                "policy",
                "evidence",
            ],
        )
        self.assertEqual(json.loads(json.dumps(response.to_dict())), response.to_dict())

    def test_requires_a_task_result(self) -> None:
        with self.assertRaises(TypeError):
            DecisionResponse.from_task_result({"task_id": "x"})  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
