import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import _helpers
from _helpers import BASE_POLICY, EXAMPLES, ROOT, req

from policy_engine import (
    ALLOW, DENY, ESCALATE, Policy, PolicyEngine, PolicyValidationError,
    RequestValidationError, Rule,
)
from policy_engine.cli import main as cli_main


def engine(policy=None):
    return PolicyEngine(Policy.from_dict(policy or BASE_POLICY))


class DecisionTests(unittest.TestCase):
    def test_allow(self):
        d = engine().evaluate(req("file.read", {"path": "/docs/a"}))
        self.assertEqual(d.decision, ALLOW)
        self.assertEqual(d.evidence.deciding_rule_ids, ("r-allow-read",))

    def test_deny(self):
        d = engine().evaluate(req("file.write", {"path": "/secrets/x"}))
        self.assertEqual(d.decision, DENY)
        self.assertEqual(d.evidence.deciding_rule_ids, ("r-deny-secret",))

    def test_escalate_by_rule(self):
        d = engine().evaluate(req("payment.send", {"amount": 500}))
        self.assertEqual(d.decision, ESCALATE)
        self.assertFalse(d.evidence.default_applied)
        self.assertEqual(d.evidence.matched_rule_ids, ("r-esc-big",))

    def test_unmatched_escalates_never_allows(self):
        d = engine().evaluate(req("rocket.launch"))
        self.assertEqual(d.decision, ESCALATE)
        self.assertTrue(d.evidence.default_applied)
        self.assertEqual(d.evidence.matched_rule_ids, ())
        self.assertIn("No rule matched", d.reason)

    def test_empty_policy_escalates_everything(self):
        e = engine({"version": 1, "rules": []})
        self.assertEqual(e.evaluate(req("file.read")).decision, ESCALATE)

    def test_only_three_outcomes(self):
        e = engine()
        seen = {e.evaluate(req(a, p)).decision for a, p in [
            ("file.read", {}), ("file.read", {"path": "/secrets/a"}),
            ("payment.send", {"amount": 1}), ("payment.send", {"amount": 999}),
            ("zzz", {})]}
        self.assertTrue(seen <= {ALLOW, DENY, ESCALATE})
        self.assertEqual(seen, {ALLOW, DENY, ESCALATE})

    def test_decision_is_deterministic(self):
        e = engine()
        r = req("file.read", {"path": "/secrets/a"})
        self.assertEqual(e.evaluate(r).to_dict(), e.evaluate(r).to_dict())


class EvidenceTests(unittest.TestCase):
    def test_evidence_contains_version_and_rule_ids(self):
        d = engine().evaluate(req("file.read", {"path": "/ok"}))
        self.assertEqual(d.evidence.policy_version, 3)
        self.assertEqual(d.evidence.policy_name, "test-policy")
        self.assertEqual(d.evidence.matched_rule_ids, ("r-allow-read",))

    def test_trace_covers_every_rule_in_order(self):
        d = engine().evaluate(req("file.read", {"path": "/ok"}))
        self.assertEqual([t.rule_id for t in d.evidence.trace],
                         [r["id"] for r in BASE_POLICY["rules"]])
        self.assertEqual([t.matched for t in d.evidence.trace], [True, False, False, False])
        self.assertTrue(all(t.details for t in d.evidence.trace))

    def test_trace_present_when_unmatched(self):
        d = engine().evaluate(req("nothing"))
        self.assertEqual(len(d.evidence.trace), 4)
        self.assertFalse(any(t.matched for t in d.evidence.trace))

    def test_trace_details_explain_failure(self):
        d = engine().evaluate(req("payment.send", {"amount": 5}))
        big = next(t for t in d.evidence.trace if t.rule_id == "r-esc-big")
        self.assertFalse(big.matched)
        self.assertTrue(any("does not satisfy" in x for x in big.details))

    def test_evidence_serialises_to_json_and_back(self):
        d = engine().evaluate(req("file.read", {"path": "/secrets/z"}))
        from policy_engine import Evidence
        data = json.loads(json.dumps(d.evidence.to_dict()))
        self.assertEqual(Evidence.from_dict(data), d.evidence)

    def test_reason_cites_rule_ids(self):
        d = engine().evaluate(req("file.write", {"path": "/secrets/x"}))
        self.assertIn("r-deny-secret", d.reason)


class ConflictTests(unittest.TestCase):
    def test_deny_beats_allow(self):
        d = engine().evaluate(req("file.read", {"path": "/secrets/k"}))
        self.assertEqual(d.decision, DENY)
        self.assertEqual(d.evidence.matched_rule_ids, ("r-allow-read", "r-deny-secret"))
        self.assertEqual(d.evidence.deciding_rule_ids, ("r-deny-secret",))
        self.assertTrue(d.evidence.conflict)
        self.assertIn("deny > escalate > allow", d.reason)

    def test_escalate_beats_allow(self):
        p = {"version": 1, "rules": [
            {"id": "a", "effect": "allow", "match": {"action_type": "x"}},
            {"id": "e", "effect": "escalate", "match": {"action_type": "x"}}]}
        d = engine(p).evaluate(req("x"))
        self.assertEqual(d.decision, ESCALATE)
        self.assertTrue(d.evidence.conflict)

    def test_deny_beats_escalate(self):
        p = {"version": 1, "rules": [
            {"id": "e", "effect": "escalate", "match": {"action_type": "x"}},
            {"id": "d", "effect": "deny", "match": {"action_type": "x"}}]}
        self.assertEqual(engine(p).evaluate(req("x")).decision, DENY)

    def test_rule_order_does_not_change_outcome(self):
        rules = BASE_POLICY["rules"]
        reversed_policy = dict(BASE_POLICY, rules=list(reversed(rules)))
        r = req("file.read", {"path": "/secrets/k"})
        self.assertEqual(engine().evaluate(r).decision, engine(reversed_policy).evaluate(r).decision)

    def test_same_effect_matches_all_cited(self):
        p = {"version": 1, "rules": [
            {"id": "a1", "effect": "allow", "match": {"action_type": "x"}},
            {"id": "a2", "effect": "allow", "match": {"requester": "agent:*"}}]}
        d = engine(p).evaluate(req("x"))
        self.assertEqual(d.evidence.deciding_rule_ids, ("a1", "a2"))
        self.assertFalse(d.evidence.conflict)


class MatchingTests(unittest.TestCase):
    def ev(self, match, request):
        p = {"version": 1, "rules": [{"id": "r", "effect": "allow", "match": match}]}
        return engine(p).evaluate(request).decision == ALLOW

    def test_requester_glob_and_list(self):
        self.assertTrue(self.ev({"requester": "agent:*"}, req("x")))
        self.assertTrue(self.ev({"requester": ["nope", "agent:t"]}, req("x")))
        self.assertFalse(self.ev({"requester": "human:*"}, req("x")))

    def test_action_type_glob(self):
        self.assertTrue(self.ev({"action_type": "file.*"}, req("file.read")))
        self.assertFalse(self.ev({"action_type": "file.*"}, req("db.read")))

    def test_operators(self):
        cases = [
            ({"n": {"gt": 5}}, {"n": 6}, True), ({"n": {"gt": 5}}, {"n": 5}, False),
            ({"n": {"gte": 5}}, {"n": 5}, True), ({"n": {"lt": 5}}, {"n": 4}, True),
            ({"n": {"lte": 5}}, {"n": 6}, False),
            ({"n": {"gt": 1, "lt": 10}}, {"n": 5}, True),
            ({"s": {"in": ["a", "b"]}}, {"s": "b"}, True),
            ({"s": {"not_in": ["a", "b"]}}, {"s": "c"}, True),
            ({"s": {"ne": "a"}}, {"s": "b"}, True),
            ({"s": {"contains": "ell"}}, {"s": "hello"}, True),
            ({"l": {"contains": 2}}, {"l": [1, 2]}, True),
            ({"s": {"startswith": "he"}}, {"s": "hello"}, True),
            ({"s": {"endswith": "lo"}}, {"s": "hello"}, True),
            ({"s": {"glob": "h*o"}}, {"s": "hello"}, True),
            ({"s": {"exists": True}}, {"s": 1}, True),
            ({"s": {"exists": False}}, {}, True),
            ({"s": "literal"}, {"s": "literal"}, True),
            ({"s": "literal"}, {"s": "other"}, False),
        ]
        for cond, params, expected in cases:
            with self.subTest(cond=cond, params=params):
                self.assertEqual(self.ev({"action_parameters": cond}, req("x", params)), expected)

    def test_missing_key_never_matches_except_exists_false(self):
        self.assertFalse(self.ev({"action_parameters": {"n": {"ne": 1}}}, req("x")))
        self.assertFalse(self.ev({"action_parameters": {"n": {"not_in": [1]}}}, req("x")))
        self.assertFalse(self.ev({"action_parameters": {"n": {"lt": 1}}}, req("x")))

    def test_type_mismatch_does_not_match(self):
        self.assertFalse(self.ev({"action_parameters": {"n": {"gt": 1}}}, req("x", {"n": "99"})))
        self.assertFalse(self.ev({"action_parameters": {"n": {"gt": 0}}}, req("x", {"n": True})))

    def test_bool_is_not_number_in_equality(self):
        self.assertFalse(self.ev({"action_parameters": {"f": 1}}, req("x", {"f": True})))
        self.assertTrue(self.ev({"action_parameters": {"f": True}}, req("x", {"f": True})))

    def test_dotted_path_and_context(self):
        self.assertTrue(self.ev({"action_parameters": {"a.b": 1}}, req("x", {"a": {"b": 1}})))
        self.assertTrue(self.ev({"context": {"env": "prod"}}, req("x", context={"env": "prod"})))
        self.assertFalse(self.ev({"context": {"env": "prod"}}, req("x", context={"env": "dev"})))

    def test_all_clauses_must_hold(self):
        m = {"action_type": "x", "context": {"env": "prod"}}
        self.assertFalse(self.ev(m, req("x", context={"env": "dev"})))
        self.assertTrue(self.ev(m, req("x", context={"env": "prod"})))

    def test_empty_match_is_explicit_catch_all(self):
        self.assertTrue(self.ev({}, req("anything")))


class VersioningTests(unittest.TestCase):
    def test_version_in_evidence_follows_policy(self):
        for v in (1, 7):
            d = engine({"version": v, "rules": []}).evaluate(req("x"))
            self.assertEqual(d.evidence.policy_version, v)

    def test_with_rule_returns_new_policy_and_bumps_version(self):
        p1 = Policy.from_dict(BASE_POLICY)
        p2 = p1.with_rule(Rule(id="new", effect="allow", match={"action_type": "z"}))
        self.assertEqual(p1.version, 3)
        self.assertEqual(p2.version, 4)
        self.assertEqual(len(p1.rules), 4)
        self.assertEqual(len(p2.rules), 5)
        self.assertIsNone(p1.get_rule("new"))

    def test_with_rule_rejects_duplicate_id(self):
        p1 = Policy.from_dict(BASE_POLICY)
        with self.assertRaises(PolicyValidationError):
            p1.with_rule(Rule(id="r-allow-read", effect="deny"))

    def test_engine_keeps_its_policy_after_derivation(self):
        e = engine()
        e.policy.with_rule(Rule(id="n", effect="deny", match={"action_type": "rocket.launch"}))
        self.assertEqual(e.evaluate(req("rocket.launch")).decision, ESCALATE)
        self.assertEqual(e.version, 3)

    def test_policy_json_round_trip(self):
        p = Policy.from_dict(BASE_POLICY)
        self.assertEqual(Policy.from_json(p.to_json()), p)


class PolicyValidationTests(unittest.TestCase):
    def bad(self, doc):
        with self.assertRaises(PolicyValidationError):
            Policy.from_dict(doc)

    def test_invalid_documents(self):
        r = {"id": "a", "effect": "allow"}
        self.bad([])
        self.bad({"rules": []})                                  # no version
        self.bad({"version": 0, "rules": []})
        self.bad({"version": "1", "rules": []})
        self.bad({"version": True, "rules": []})
        self.bad({"version": 1, "rules": {}})
        self.bad({"version": 1, "rules": [], "extra": 1})
        self.bad({"version": 1, "name": 5, "rules": []})
        self.bad({"version": 1, "rules": ["x"]})
        self.bad({"version": 1, "rules": [{"effect": "allow"}]})        # no id
        self.bad({"version": 1, "rules": [{"id": "a"}]})                # no effect
        self.bad({"version": 1, "rules": [dict(r, effect="maybe")]})
        self.bad({"version": 1, "rules": [dict(r, id="bad id!")]})
        self.bad({"version": 1, "rules": [dict(r, bogus=1)]})
        self.bad({"version": 1, "rules": [r, r]})                       # duplicate
        self.bad({"version": 1, "rules": [dict(r, match=[])]})
        self.bad({"version": 1, "rules": [dict(r, match={"nope": 1})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_type": ""})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_type": []})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": []})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": {"a": {"zz": 1}}})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": {"a": {}}})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": {"a": [1]}})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": {"a": {"gt": "x"}}})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": {"a": {"in": 3}}})]})
        self.bad({"version": 1, "rules": [dict(r, match={"action_parameters": {"a": {"exists": 1}}})]})

    def test_invalid_json_text(self):
        with self.assertRaises(PolicyValidationError):
            Policy.from_json("{not json")

    def test_missing_file(self):
        with self.assertRaises(PolicyValidationError):
            Policy.load("/nonexistent/policy.json")

    def test_sample_policy_is_valid(self):
        p = Policy.load(EXAMPLES / "sample-policy.json")
        self.assertGreaterEqual(len(p.rules), 1)

    def test_engine_requires_policy(self):
        with self.assertRaises(TypeError):
            PolicyEngine({"version": 1})


class RequestValidationTests(unittest.TestCase):
    def test_invalid_requests(self):
        e = engine()
        for bad in [None, [], "x", {}, {"requester": "a"}, {"action_type": "x"},
                    {"requester": "", "action_type": "x"},
                    {"requester": "a", "action_type": " "},
                    {"requester": 1, "action_type": "x"},
                    {"requester": "a", "action_type": "x", "action_parameters": []},
                    {"requester": "a", "action_type": "x", "context": "s"}]:
            with self.subTest(bad=bad), self.assertRaises(RequestValidationError):
                e.evaluate(bad)

    def test_optional_fields_default(self):
        d = engine().evaluate({"requester": "a", "action_type": "file.read"})
        self.assertEqual(d.decision, ALLOW)

    def test_request_not_mutated(self):
        r = req("file.read", {"path": "/x"})
        before = copy.deepcopy(r)
        engine().evaluate(r)
        self.assertEqual(r, before)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.policy = Path(self.tmp.name, "policy.json")
        self.policy.write_text(json.dumps(BASE_POLICY))

    def write_request(self, r):
        p = Path(self.tmp.name, "request.json")
        p.write_text(json.dumps(r))
        return str(p)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_evaluate_allow(self):
        code, out, _ = self.run_cli("evaluate", "--policy", str(self.policy),
                                    "--request", self.write_request(req("file.read")))
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["status"], "authorized")
        self.assertEqual(data["decision"], "allow")
        self.assertEqual(data["evidence"]["policy_version"], 3)
        self.assertTrue(data["evidence"]["trace"])

    def test_exit_codes(self):
        for request, expected in [(req("file.read"), 0),
                                  (req("file.read", {"path": "/secrets/a"}), 2),
                                  (req("unknown"), 3)]:
            code, _, _ = self.run_cli("evaluate", "--policy", str(self.policy),
                                      "--request", self.write_request(request), "--exit-code")
            self.assertEqual(code, expected)

    def test_default_exit_zero_for_deny(self):
        code, out, _ = self.run_cli("evaluate", "--policy", str(self.policy), "--request",
                                    self.write_request(req("file.write", {"path": "/secrets/a"})))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "blocked")

    def test_escalate_status(self):
        _, out, _ = self.run_cli("evaluate", "--policy", str(self.policy),
                                 "--request", self.write_request(req("unknown")), "--compact")
        data = json.loads(out)
        self.assertEqual(data["status"], "review_required")
        self.assertTrue(data["evidence"]["default_applied"])

    def test_bad_policy_and_request(self):
        bad_policy = Path(self.tmp.name, "bad.json")
        bad_policy.write_text('{"version": 0}')
        code, _, err = self.run_cli("evaluate", "--policy", str(bad_policy),
                                    "--request", self.write_request(req("x")))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        code, _, err = self.run_cli("evaluate", "--policy", str(self.policy),
                                    "--request", self.write_request({"requester": "a"}))
        self.assertEqual(code, 1)
        code, _, _ = self.run_cli("evaluate", "--policy", str(self.policy), "--request", "/no/such")
        self.assertEqual(code, 1)

    def test_validate_command(self):
        code, out, _ = self.run_cli("validate", "--policy", str(self.policy))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["rule_count"], 4)

    def test_usage_errors(self):
        with redirect_stderr(io.StringIO()):
            self.assertNotEqual(cli_main([]), 0)
            self.assertNotEqual(cli_main(["evaluate"]), 0)

    def test_python_dash_m_entrypoint(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        proc = subprocess.run(
            [sys.executable, "-m", "policy_engine", "evaluate", "--policy", str(self.policy),
             "--request", self.write_request(req("unknown")), "--exit-code"],
            capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["decision"], "escalate")

    def test_stdin_request(self):
        import unittest.mock as mock
        with mock.patch("sys.stdin", io.StringIO(json.dumps(req("file.read")))):
            code, out, _ = self.run_cli("evaluate", "--policy", str(self.policy), "--request", "-")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
