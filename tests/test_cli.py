"""Tests for the command-line interface (policy-engine / python -m policy_engine)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
SAMPLE_POLICY = ROOT / "examples" / "sample-policy.json"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

ALLOW_CONTEXT = {
    "user": {"role": "reader", "suspended": False},
    "document": {"classification": "public"},
    "action": "read",
}
DENY_CONTEXT = {
    "user": {"role": "reader", "suspended": True},
    "document": {"classification": "public"},
    "action": "read",
}
ESCALATE_CONTEXT = {
    "user": {"role": "reader", "suspended": False},
    "document": {"classification": "restricted"},
    "action": "read",
}
UNMATCHED_CONTEXT = {
    "user": {"role": "guest", "suspended": False},
    "document": {"classification": "public"},
    "action": "read",
}


def run_cli(*args: str) -> subprocess.CompletedProcess:
    """Run ``python -m policy_engine`` with src on the import path."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    return subprocess.run(
        [sys.executable, "-m", "policy_engine", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
    )


class CliTests(unittest.TestCase):
    def evaluate(self, context, policy=SAMPLE_POLICY):
        return run_cli("evaluate", str(policy), "--context", json.dumps(context))

    def assert_decision(self, result, outcome, rule_ids, reason):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        decision = json.loads(result.stdout)
        self.assertEqual(decision["outcome"], outcome)
        self.assertEqual(decision["matched_rule_ids"], rule_ids)
        self.assertEqual(decision["reason"], reason)
        self.assertEqual(decision["policy_version"], "1.0")
        self.assertEqual(decision["policy"], "sample-access-policy")
        self.assertIn("evaluated_rules", decision["evidence"])
        return decision

    # -- outcomes -----------------------------------------------------------
    def test_allow(self) -> None:
        decision = self.assert_decision(
            self.evaluate(ALLOW_CONTEXT), "allow", ["allow-readers-to-read"], "reader_can_read"
        )
        self.assertTrue(decision["evidence"]["evaluated_rules"][-1]["matched"])

    def test_deny(self) -> None:
        self.assert_decision(
            self.evaluate(DENY_CONTEXT), "deny", ["deny-suspended-users"], "user_is_suspended"
        )

    def test_escalate_by_rule(self) -> None:
        self.assert_decision(
            self.evaluate(ESCALATE_CONTEXT),
            "escalate",
            ["escalate-restricted-documents"],
            "restricted_document_needs_review",
        )

    def test_unmatched_context_escalates(self) -> None:
        decision = self.assert_decision(
            self.evaluate(UNMATCHED_CONTEXT), "escalate", [], "no_matching_rule"
        )
        rules = decision["evidence"]["evaluated_rules"]
        self.assertEqual(len(rules), 3)
        self.assertFalse(any(rule["matched"] for rule in rules))

    def test_missing_context_defaults_to_empty_object_and_escalates(self) -> None:
        result = run_cli("evaluate", str(SAMPLE_POLICY))
        self.assert_decision(result, "escalate", [], "no_matching_rule")

    def test_evidence_records_expected_and_actual_values(self) -> None:
        decision = json.loads(self.evaluate(DENY_CONTEXT).stdout)
        condition = decision["evidence"]["evaluated_rules"][0]["conditions"][0]
        self.assertEqual(condition["path"], "user.suspended")
        self.assertIs(condition["expected"], True)
        self.assertIs(condition["actual"], True)
        self.assertIs(condition["present"], True)

    # -- context file -------------------------------------------------------
    def test_context_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "context.json"
            path.write_text(json.dumps(ESCALATE_CONTEXT), encoding="utf-8")
            result = run_cli("evaluate", str(SAMPLE_POLICY), "--context-file", str(path))
        self.assert_decision(
            result, "escalate", ["escalate-restricted-documents"], "restricted_document_needs_review"
        )

    def test_context_and_context_file_are_mutually_exclusive(self) -> None:
        result = run_cli(
            "evaluate", str(SAMPLE_POLICY), "--context", "{}", "--context-file", str(SAMPLE_POLICY)
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("not allowed with argument", result.stderr)

    # -- errors -------------------------------------------------------------
    def test_malformed_context_json_exits_2(self) -> None:
        result = run_cli("evaluate", str(SAMPLE_POLICY), "--context", "{bad")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("policy-engine: "))

    def test_non_object_context_exits_2(self) -> None:
        result = run_cli("evaluate", str(SAMPLE_POLICY), "--context", "[1, 2]")
        self.assertEqual(result.returncode, 2)
        self.assertIn("must be a JSON object", result.stderr)

    def test_malformed_context_file_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "context.json"
            path.write_text("not json", encoding="utf-8")
            result = run_cli("evaluate", str(SAMPLE_POLICY), "--context-file", str(path))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_missing_context_file_exits_2(self) -> None:
        result = run_cli("evaluate", str(SAMPLE_POLICY), "--context-file", "/nonexistent/ctx.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("No such file", result.stderr)

    def test_missing_policy_path_exits_2(self) -> None:
        result = run_cli("evaluate", "/nonexistent/policy.json", "--context", "{}")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("No such file", result.stderr)

    def test_malformed_policy_json_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text("{nope", encoding="utf-8")
            result = run_cli("evaluate", str(path), "--context", "{}")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_invalid_policy_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps({"name": "no-version", "rules": []}), encoding="utf-8")
            result = run_cli("evaluate", str(path), "--context", "{}")
        self.assertEqual(result.returncode, 2)
        self.assertIn("version", result.stderr)

    def test_missing_command_exits_2(self) -> None:
        result = run_cli()
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    # -- console script -----------------------------------------------------
    def test_installed_console_script_if_available(self) -> None:
        import shutil

        script = shutil.which("policy-engine")
        if script is None:
            self.skipTest("policy-engine console script is not installed")
        env = dict(os.environ)
        result = subprocess.run(
            [script, "evaluate", str(SAMPLE_POLICY), "--context", json.dumps(ALLOW_CONTEXT)],
            capture_output=True, text=True, env=env, cwd=ROOT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "allow")


class MainFunctionTests(unittest.TestCase):
    """Call main() directly, without a subprocess."""

    def test_main_returns_zero_and_prints_json(self) -> None:
        import contextlib
        import io

        from policy_engine.cli import main

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["evaluate", str(SAMPLE_POLICY), "--context", json.dumps(ALLOW_CONTEXT)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["outcome"], "allow")

    def test_main_returns_2_on_bad_context(self) -> None:
        import contextlib
        import io

        from policy_engine.cli import main

        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = main(["evaluate", str(SAMPLE_POLICY), "--context", "{"])
        self.assertEqual(code, 2)
        self.assertIn("policy-engine:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
