"""Tests for the broad-rule warning printed by `review add-rule`."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from policy_engine.policy_update import (
    broad_rule_warning,
    is_broad_rule,
    request_fields,
    unchecked_request_fields,
)

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
DEMO = ROOT / "examples" / "guarded_agent"
SAMPLE_POLICY = ROOT / "examples" / "sample-policy.json"

DELETE = {
    "agent": {"id": "cleanup-agent"},
    "tool": "delete_file",
    "args": {"path": "project/old-report.tmp"},
}


class BroadRuleHelperTests(unittest.TestCase):
    def test_request_fields_flattens_nested_objects(self) -> None:
        self.assertEqual(
            request_fields(DELETE),
            {"agent.id": "cleanup-agent", "tool": "delete_file", "args.path": "project/old-report.tmp"},
        )
        self.assertEqual(request_fields({"args": {}, "tags": ["a"]}), {"args": {}, "tags": ["a"]})

    def test_demo_default_rule_is_broad(self) -> None:
        conditions = {"tool": "delete_file", "agent.id": "cleanup-agent"}
        self.assertTrue(is_broad_rule(conditions, DELETE))
        self.assertEqual(
            unchecked_request_fields(conditions, DELETE), {"args.path": "project/old-report.tmp"}
        )

    def test_rule_checking_every_field_is_not_broad(self) -> None:
        conditions = {"tool": "delete_file", "agent.id": "cleanup-agent", "args.path": "project/old-report.tmp"}
        self.assertFalse(is_broad_rule(conditions, DELETE))
        self.assertIsNone(broad_rule_warning({"outcome": "allow", "when": conditions}, DELETE))

    def test_condition_on_a_parent_object_checks_its_fields(self) -> None:
        self.assertFalse(is_broad_rule({"tool": "delete_file", "agent": {"id": "cleanup-agent"}, "args": DELETE["args"]}, DELETE))

    def test_missing_request_is_not_called_broad(self) -> None:
        self.assertFalse(is_broad_rule({"tool": "delete_file"}, None))

    def test_warning_names_the_outcome(self) -> None:
        for outcome in ("allow", "deny", "escalate"):
            warning = broad_rule_warning({"outcome": outcome, "when": {"tool": "delete_file"}}, DELETE)
            self.assertTrue(warning.startswith(f"Warning: this rule will {outcome} every request where"))


class BroadRuleCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(SRC))
        return subprocess.run(
            [sys.executable, "-m", "policy_engine", *args],
            capture_output=True, text=True, env=env, cwd=self.dir,
        )

    def demo_queue(self) -> None:
        (self.dir / "agent-policy.json").write_text(
            (DEMO / "agent-policy.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
        env = dict(os.environ, PYTHONPATH=str(SRC))
        subprocess.run(
            [sys.executable, str(DEMO / "run.py"), "--workdir", str(self.dir)],
            capture_output=True, text=True, env=env, check=True,
        )

    def add_rule(self, item: str, *extra: str, policy: str = "agent-policy.json") -> subprocess.CompletedProcess:
        return self.run_cli(
            "review", "add-rule", item, "--queue", "review.json", "--policy", policy,
            *extra, "--reviewer", "dana", "--reason", "ok",
        )

    def test_broad_default_rule_warns_on_stderr(self) -> None:
        self.demo_queue()
        result = self.add_rule("esc-1", "--outcome", "allow")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stderr.splitlines(),
            [
                'Warning: this rule will allow every request where tool == "delete_file" and agent.id == "cleanup-agent".',
                '  Conditions: {"tool": "delete_file", "agent.id": "cleanup-agent"}',
                '  This request also has args.path == "project/old-report.tmp", which the rule does not check,',
                "  so other requests that differ only there can match this rule too.",
                '  To narrow it, add --when, for example: --when \'{"tool": "delete_file", "agent.id": "cleanup-agent", "args.path": "project/old-report.tmp"}\'',
                "  The rule was written anyway; this is only a warning.",
            ],
        )
        # stdout is still plain JSON, and the written rule is the same broad default as before.
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "rule_added")
        self.assertEqual(
            output["resolution"]["rule"]["when"], {"tool": "delete_file", "agent.id": "cleanup-agent"}
        )
        written = json.loads((self.dir / "agent-policy.v1.1.json").read_text(encoding="utf-8"))
        self.assertEqual(written["version"], "1.1")
        new_rule = next(r for r in written["rules"] if r["id"] == "review-esc-1")
        self.assertEqual(new_rule["when"], {"tool": "delete_file", "agent.id": "cleanup-agent"})

    def test_suggested_when_example_writes_a_narrow_rule(self) -> None:
        self.demo_queue()
        warned = self.add_rule("esc-1", "--outcome", "allow", "--out", "first.json")
        line = next(l for l in warned.stderr.splitlines() if "--when" in l)
        example = line.split("--when ", 1)[1].strip()
        self.assertTrue(example.startswith("'") and example.endswith("'"))
        # Use the example on a fresh copy of the same item it was built from.
        self.tearDown()
        self.setUp()
        self.demo_queue()
        narrow = self.add_rule("esc-1", "--outcome", "allow", "--when", example[1:-1])
        self.assertEqual(narrow.returncode, 0, narrow.stderr)
        self.assertEqual(narrow.stderr, "")
        when = json.loads(narrow.stdout)["resolution"]["rule"]["when"]
        self.assertEqual(when["args.path"], "project/old-report.tmp")

    def test_narrow_when_does_not_warn(self) -> None:
        self.demo_queue()
        result = self.add_rule(
            "esc-2", "--outcome", "allow",
            "--when", json.dumps({"agent.id": "cleanup-agent", "tool": "delete_file", "args.path": "project/scratch.tmp"}),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_explicit_but_broad_when_still_warns(self) -> None:
        self.demo_queue()
        result = self.add_rule("esc-1", "--outcome", "allow", "--when", json.dumps({"tool": "delete_file"}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('this rule will allow every request where tool == "delete_file".', result.stderr)

    def test_deny_and_escalate_outcomes_are_named(self) -> None:
        self.demo_queue()
        denied = self.add_rule("esc-3", "--outcome", "deny")
        self.assertEqual(denied.returncode, 0, denied.stderr)
        self.assertIn('Warning: this rule will deny every request where tool == "run_shell"', denied.stderr)
        self.assertIn('args.command == "rm -rf project"', denied.stderr)
        escalated = self.add_rule("esc-1", "--outcome", "escalate", policy="agent-policy.v1.1.json")
        self.assertEqual(escalated.returncode, 0, escalated.stderr)
        self.assertIn("Warning: this rule will escalate every request where", escalated.stderr)

    def test_broad_pending_proposal_warns_with_reject_hint(self) -> None:
        self.demo_queue()
        proposed = self.run_cli(
            "review", "propose", "esc-1", "--queue", "review.json", "--outcome", "allow",
            "--proposed-by", "pat", "--reason", "ok deletes",
        )
        self.assertEqual(proposed.returncode, 0, proposed.stderr)
        self.assertEqual(proposed.stderr, "")
        result = self.add_rule("esc-1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Warning: this rule will allow every request where", result.stderr)
        self.assertIn("pending proposal", result.stderr)
        self.assertIn("review reject", result.stderr)

    def test_default_rule_that_checks_every_field_does_not_warn(self) -> None:
        # In the sample policy, a guest read checks every field of the request,
        # so the default rule is not broad.
        (self.dir / "policy.json").write_text(SAMPLE_POLICY.read_text(encoding="utf-8"), encoding="utf-8")
        guest = {"user": {"role": "guest", "suspended": False}, "document": {"classification": "public"}, "action": "read"}
        queued = self.run_cli("evaluate", "policy.json", "--queue", "review.json", "--context", json.dumps(guest))
        self.assertEqual(queued.returncode, 0, queued.stderr)
        result = self.add_rule("esc-1", "--outcome", "allow", policy="policy.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_failed_add_rule_prints_no_warning(self) -> None:
        self.demo_queue()
        result = self.add_rule("esc-1", "--outcome", "allow", "--when", "{}")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Warning", result.stderr)
        self.assertFalse((self.dir / "agent-policy.v1.1.json").exists())


if __name__ == "__main__":
    unittest.main()
