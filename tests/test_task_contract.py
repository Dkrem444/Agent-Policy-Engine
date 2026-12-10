import json
import unittest

import _helpers
from _helpers import BASE_POLICY, EXAMPLES, req

from policy_engine import (
    AUTHORIZED, BLOCKED, REVIEW_REQUIRED, Policy, PolicyEngine, RequestValidationError,
    TaskContract, TaskResult, evaluate_contract,
)
from policy_engine.task_contract import DECISION_TO_STATUS


def engine():
    return PolicyEngine(Policy.from_dict(BASE_POLICY))


class ContractValidationTests(unittest.TestCase):
    def test_valid_contract_defaults(self):
        c = TaskContract(requester="a", action_type="x")
        self.assertEqual(dict(c.action_parameters), {})
        self.assertEqual(dict(c.context), {})
        self.assertTrue(c.task_id.startswith("task-"))

    def test_generated_ids_are_unique(self):
        ids = {TaskContract(requester="a", action_type="x").task_id for _ in range(50)}
        self.assertEqual(len(ids), 50)

    def test_invalid_contracts(self):
        for kwargs in [dict(requester="", action_type="x"), dict(requester="a", action_type=""),
                       dict(requester=None, action_type="x"),
                       dict(requester="a", action_type="x", action_parameters=[]),
                       dict(requester="a", action_type="x", context="s"),
                       dict(requester="a", action_type="x", task_id=""),
                       dict(requester="a", action_type="x", action_parameters={"f": object()})]:
            with self.subTest(kwargs=kwargs), self.assertRaises(RequestValidationError):
                TaskContract(**kwargs)

    def test_from_dict_rejects_bad_input(self):
        for bad in [None, [], {}, {"requester": "a"}, {"action_type": "x"},
                    {"requester": "a", "action_type": "x", "bogus": 1},
                    {"requester": "a", "action_type": "x", "schema_version": "99"}]:
            with self.subTest(bad=bad), self.assertRaises(RequestValidationError):
                TaskContract.from_dict(bad)

    def test_from_json_rejects_garbage(self):
        with self.assertRaises(RequestValidationError):
            TaskContract.from_json("{nope")


class RoundTripTests(unittest.TestCase):
    def test_contract_round_trip(self):
        c = TaskContract(requester="a", action_type="x", action_parameters={"n": [1, {"k": "v"}]},
                         context={"env": "prod"}, task_id="t-1")
        self.assertEqual(TaskContract.from_json(c.to_json()), c)
        self.assertEqual(TaskContract.from_dict(c.to_dict()), c)
        self.assertEqual(c.to_dict()["schema_version"], "1")

    def test_result_round_trip_for_each_status(self):
        for r in [req("file.read"), req("file.read", {"path": "/secrets/a"}), req("unknown")]:
            c = TaskContract(**r)
            result = evaluate_contract(engine(), c)
            self.assertEqual(TaskResult.from_json(result.to_json()), result)

    def test_result_from_dict_rejects_bad_input(self):
        good = evaluate_contract(engine(), TaskContract(**req("file.read"))).to_dict()
        for mutate in [lambda d: d.pop("status"), lambda d: d.update(bogus=1),
                       lambda d: d.update(evidence={}), lambda d: d.update(status="nope"),
                       lambda d: d.update(status="blocked")]:   # inconsistent with decision
            d = json.loads(json.dumps(good))
            mutate(d)
            with self.subTest(d=d), self.assertRaises(RequestValidationError):
                TaskResult.from_dict(d)
        with self.assertRaises(RequestValidationError):
            TaskResult.from_dict([])
        with self.assertRaises(RequestValidationError):
            TaskResult.from_json("nope")


class StatusMappingTests(unittest.TestCase):
    def test_mapping_table(self):
        self.assertEqual(DECISION_TO_STATUS, {"allow": AUTHORIZED, "deny": BLOCKED,
                                              "escalate": REVIEW_REQUIRED})

    def test_allow_authorized(self):
        r = TaskContract(**req("file.read", {"path": "/ok"})).evaluate(engine())
        self.assertEqual((r.status, r.decision), ("authorized", "allow"))
        self.assertTrue(r.authorized and not r.blocked and not r.review_required)

    def test_deny_blocked(self):
        r = TaskContract(**req("file.read", {"path": "/secrets/k"})).evaluate(engine())
        self.assertEqual((r.status, r.decision), ("blocked", "deny"))
        self.assertTrue(r.blocked)

    def test_escalate_review_required(self):
        r = TaskContract(**req("payment.send", {"amount": 1000})).evaluate(engine())
        self.assertEqual((r.status, r.decision), ("review_required", "escalate"))
        self.assertTrue(r.review_required)

    def test_unmatched_is_review_required(self):
        r = TaskContract(**req("mystery")).evaluate(engine())
        self.assertEqual(r.status, "review_required")
        self.assertTrue(r.evidence.default_applied)

    def test_result_carries_task_id_reason_and_evidence(self):
        c = TaskContract(**req("file.read"), task_id="t-42")
        r = c.evaluate(engine())
        self.assertEqual(r.task_id, "t-42")
        self.assertIn("r-allow-read", r.reason)
        self.assertEqual(r.evidence.policy_version, 3)
        self.assertEqual(len(r.evidence.trace), 4)

    def test_inconsistent_result_cannot_be_built(self):
        r = TaskContract(**req("file.read")).evaluate(engine())
        with self.assertRaises(RequestValidationError):
            TaskResult(task_id="t", status="blocked", decision="allow", reason="x", evidence=r.evidence)

    def test_engine_accepts_contract_directly(self):
        c = TaskContract(**req("file.read"))
        self.assertEqual(engine().evaluate(c).decision, "allow")


class UniversalContractFileTests(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((EXAMPLES / "universal_task_contract.json").read_text())
        self.example = json.loads((EXAMPLES / "universal_task_contract.example.json").read_text())

    def test_schema_is_well_formed(self):
        self.assertEqual(self.schema["type"], "object")
        self.assertEqual(set(self.schema["required"]), {"requester", "action_type"})
        self.assertFalse(self.schema["additionalProperties"])

    def test_schema_properties_match_contract_fields(self):
        self.assertEqual(set(self.schema["properties"]), set(TaskContract(**req("x")).to_dict()))

    def test_example_conforms_and_loads(self):
        for key in self.schema["required"]:
            self.assertIn(key, self.example)
        self.assertLessEqual(set(self.example), set(self.schema["properties"]))
        c = TaskContract.from_dict(self.example)
        self.assertEqual(c.to_dict(), self.example)

    def test_sample_policy_evaluates_example(self):
        e = PolicyEngine.from_file(EXAMPLES / "sample-policy.json")
        self.assertEqual(TaskContract.from_dict(self.example).evaluate(e).status, "review_required")


if __name__ == "__main__":
    unittest.main()
