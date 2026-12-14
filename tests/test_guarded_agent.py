import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "guarded_agent"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(EXAMPLE))

import run as guarded_run  # noqa: E402
from guard import Guard, recipient_scope  # noqa: E402
from policy_engine import Policy, PolicyEngine, ReviewQueue  # noqa: E402
from sandbox_tools import Toolbox, ToolError  # noqa: E402

ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def _no_network(*args, **kwargs):
    raise AssertionError("The guarded agent tests must not use the network.")


class NetworkBlockedTestCase(unittest.TestCase):
    """Any attempt to open a socket fails the test."""

    def setUp(self) -> None:
        for target in ("socket.socket.connect", "socket.create_connection", "socket.getaddrinfo"):
            patcher = mock.patch(target, _no_network)
            patcher.start()
            self.addCleanup(patcher.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name) / "work"


class GuardTests(NetworkBlockedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.paths = guarded_run.Paths(self.workdir)
        guarded_run.prepare_workdir(self.paths)
        self.guard = guarded_run.build_guard(self.paths, self.paths.policy)

    def outbox_lines(self):
        if not self.paths.outbox.exists():
            return []
        return [json.loads(line) for line in self.paths.outbox.read_text().splitlines()]

    def queue_items(self):
        return ReviewQueue.load(self.paths.queue, missing_ok=True).items

    def test_allow_runs_the_tool(self) -> None:
        result = self.guard.call("list_files", {"path": "project"})
        self.assertEqual(result.decision.outcome, "allow")
        self.assertEqual(result.outcome, "ran")
        self.assertIn("notes.txt", result.message)
        self.assertEqual(result.decision.matched_rule_ids, ("allow-list-files",))

    def test_read_is_allowed(self) -> None:
        result = self.guard.call("read_file", {"path": "project/notes.txt"})
        self.assertEqual((result.decision.outcome, result.outcome), ("allow", "ran"))
        self.assertIn("Project notes", result.message)

    def test_deny_blocks_and_tells_the_agent_why(self) -> None:
        result = self.guard.call(
            "send_email", {"to": "someone@outside.example", "subject": "s", "body": "b"}
        )
        self.assertEqual(result.decision.outcome, "deny")
        self.assertEqual(result.outcome, "blocked")
        self.assertIn("email_to_external_domain_blocked", result.message)
        self.assertIn("deny-external-email", result.message)
        self.assertEqual(self.outbox_lines(), [])
        self.assertEqual(len(self.queue_items()), 0)

    def test_internal_email_is_allowed_and_only_simulated(self) -> None:
        result = self.guard.call(
            "send_email", {"to": "me@corp.example", "subject": "hi", "body": "there"}
        )
        self.assertEqual((result.decision.outcome, result.outcome), ("allow", "ran"))
        self.assertEqual(result.decision.matched_rule_ids, ("allow-internal-email",))
        (line,) = self.outbox_lines()
        self.assertTrue(line["simulated"])
        self.assertEqual(line["to"], "me@corp.example")

    def test_lookalike_and_odd_addresses_are_not_internal(self) -> None:
        for address in ("a@corp.example.evil.com", "a@sub.corp.example", "a@CORP.EXAMPLE.evil.io"):
            self.assertEqual(recipient_scope(address), "external", address)
            result = self.guard.call("send_email", {"to": address, "subject": "s", "body": "b"})
            self.assertEqual(result.decision.outcome, "deny", address)
        # Uppercase of the real internal domain is still internal.
        self.assertEqual(recipient_scope("a@CORP.example"), "internal")
        # Not one plain address: no rule matches, so it escalates rather than sends.
        for address in ("Bob <bob@corp.example>", "a@corp.example, b@outside.example", "nobody", ""):
            self.assertEqual(recipient_scope(address), "invalid", address)
            result = self.guard.call("send_email", {"to": address, "subject": "s", "body": "b"})
            self.assertEqual(result.decision.outcome, "escalate", address)
        self.assertEqual(self.outbox_lines(), [])

    def test_escalate_queues_the_call_and_does_not_run_it(self) -> None:
        target = self.paths.sandbox / "project" / "old-report.tmp"
        result = self.guard.call("delete_file", {"path": "project/old-report.tmp"})
        self.assertEqual(result.decision.outcome, "escalate")
        self.assertEqual(result.outcome, "queued")
        self.assertEqual(result.review_id, "esc-1")
        self.assertTrue(target.exists())
        self.assertIn("PENDING REVIEW", result.message)
        (item,) = self.queue_items()
        self.assertEqual(item.status, "pending")
        self.assertEqual(item.context["tool"], "delete_file")
        self.assertEqual(item.context["args"], {"path": "project/old-report.tmp"})
        self.assertEqual(item.context["agent"], {"id": "cleanup-agent"})
        self.assertEqual(item.task.matched_rule_ids, ("escalate-delete-file",))

    def test_guard_tells_the_agent_when_a_call_is_already_waiting(self) -> None:
        first = self.guard.call("delete_file", {"path": "project/old-report.tmp"})
        second = self.guard.call("delete_file", {"path": "project/old-report.tmp"})
        self.assertEqual((first.review_id, first.repeat_count), ("esc-1", 1))
        self.assertIn("queued as esc-1.", first.message)
        self.assertEqual((second.review_id, second.repeat_count), ("esc-1", 2))
        self.assertIn("already queued as esc-1 (asked 2 times)", second.message)
        self.assertEqual(len(self.queue_items()), 1)

    def test_unknown_tool_escalates_fail_closed(self) -> None:
        result = self.guard.call("run_shell", {"command": "rm -rf project"})
        self.assertEqual(result.decision.outcome, "escalate")
        self.assertEqual(result.decision.reason, "no_matching_rule")
        self.assertEqual(result.outcome, "queued")
        self.assertTrue((self.paths.sandbox / "project" / "notes.txt").exists())
        (item,) = self.queue_items()
        self.assertEqual(item.task.reason, "no_matching_rule")

    def test_unknown_agent_is_not_given_the_allow_rules(self) -> None:
        guard = Guard(
            self.guard.engine,
            self.guard.toolbox,
            agent_id="someone-else",
            queue_path=self.paths.queue,
            policy_file=self.paths.policy,
        )
        result = guard.call("read_file", {"path": "project/notes.txt"})
        self.assertEqual((result.decision.outcome, result.outcome), ("escalate", "queued"))

    def test_malformed_arguments_do_not_crash_the_guard(self) -> None:
        result = self.guard.call("read_file", "not a dict")
        self.assertEqual(result.decision.outcome, "allow")
        self.assertEqual(result.outcome, "tool_error")
        result = self.guard.call("read_file", {"wrong": 1})
        self.assertEqual(result.outcome, "tool_error")

    def test_policy_file_loads_with_expected_rules(self) -> None:
        policy = Policy.from_json_file(EXAMPLE / "agent-policy.json")
        outcomes = {rule.rule_id: rule.outcome for rule in policy.rules}
        self.assertEqual(
            outcomes,
            {
                "deny-external-email": "deny",
                "allow-internal-email": "allow",
                "allow-read-file": "allow",
                "allow-list-files": "allow",
                "escalate-delete-file": "escalate",
            },
        )
        self.assertEqual(PolicyEngine(policy).evaluate({"tool": "anything"}).outcome, "escalate")


class SandboxTests(NetworkBlockedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.workdir.mkdir()
        self.root = self.workdir / "sandbox"
        (self.root / "project").mkdir(parents=True)
        (self.root / "project" / "a.txt").write_text("inside")
        self.secret = self.workdir / "secret.txt"
        self.secret.write_text("outside")
        self.box = Toolbox(self.root, self.workdir / "outbox.jsonl")

    def test_parent_and_absolute_paths_are_refused(self) -> None:
        for path in ("../secret.txt", "project/../../secret.txt", str(self.secret), "/etc/passwd"):
            with self.assertRaises(ToolError, msg=path):
                self.box.run("read_file", {"path": path})
            with self.assertRaises(ToolError, msg=path):
                self.box.run("delete_file", {"path": path})
        with self.assertRaises(ToolError):
            self.box.run("list_files", {"path": ".."})
        self.assertTrue(self.secret.exists())

    def test_symlinks_cannot_escape(self) -> None:
        link = self.root / "project" / "link.txt"
        folder_link = self.root / "project" / "outside"
        try:
            link.symlink_to(self.secret)
            folder_link.symlink_to(self.workdir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRaises(ToolError):
            self.box.run("read_file", {"path": "project/link.txt"})
        with self.assertRaises(ToolError):
            self.box.run("list_files", {"path": "project/outside"})
        with self.assertRaises(ToolError):
            self.box.run("delete_file", {"path": "project/outside/secret.txt"})
        with self.assertRaises(ToolError):
            self.box.run("delete_file", {"path": "project/link.txt"})
        self.assertTrue(self.secret.exists())

    def test_tools_stay_small(self) -> None:
        with self.assertRaises(ToolError):
            self.box.run("delete_file", {"path": "project"})  # folders are not deleted
        with self.assertRaises(ToolError):
            self.box.run("no_such_tool", {})
        self.assertEqual(self.box.run("read_file", {"path": "project/a.txt"}), "inside")
        self.assertEqual(self.box.run("delete_file", {"path": "project/a.txt"}), "deleted project/a.txt")

    def test_outbox_must_be_outside_the_sandbox(self) -> None:
        with self.assertRaises(ValueError):
            Toolbox(self.root, self.root / "project" / "outbox.jsonl")

    def test_send_email_only_writes_a_file(self) -> None:
        # The network is blocked for this whole class, so a real send would fail the test.
        self.box.run("send_email", {"to": "a@b.example", "subject": "s", "body": "b"})
        (line,) = (self.workdir / "outbox.jsonl").read_text().splitlines()
        self.assertTrue(json.loads(line)["simulated"])


class ScriptedRunTests(NetworkBlockedTestCase):
    def run_main(self, *argv: str):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = guarded_run.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def policy_engine(self, *argv: str) -> dict:
        completed = subprocess.run(
            [sys.executable, "-m", "policy_engine", *argv],
            capture_output=True, text=True, env=ENV, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_end_to_end(self) -> None:
        code, out, _ = self.run_main("--workdir", str(self.workdir))
        self.assertEqual(code, 0)
        for expected in (
            "Step 1/8: list_files",
            "rule: allow-list-files",
            "rule: deny-external-email",
            "rule: escalate-delete-file",
            "reason: no_matching_rule",
            "rule: allow-internal-email",
            "outside the sandbox",
            "8 tool calls -> 4 allowed, 1 denied, 3 escalated",
        ):
            self.assertIn(expected, out)
        sandbox = self.workdir / "sandbox" / "project"
        self.assertEqual(
            sorted(path.name for path in sandbox.iterdir()),
            ["draft.md", "notes.txt", "old-report.tmp", "scratch.tmp"],
        )
        emails = [json.loads(line) for line in (self.workdir / "outbox.jsonl").read_text().splitlines()]
        self.assertEqual([email["to"] for email in emails], ["me@corp.example"])
        queue = ReviewQueue.load(self.workdir / "review.json")
        self.assertEqual([item.item_id for item in queue.items], ["esc-1", "esc-2", "esc-3"])
        self.assertTrue(all(item.status == "pending" for item in queue.items))

    def test_running_twice_groups_the_same_calls(self) -> None:
        self.run_main("--workdir", str(self.workdir))
        code, out, _ = self.run_main("--workdir", str(self.workdir))
        self.assertEqual(code, 0)
        self.assertIn("already waiting as esc-1 (asked 2 times)", out)
        self.assertIn("8 tool calls -> 4 allowed, 1 denied, 3 escalated", out)
        queue = ReviewQueue.load(self.workdir / "review.json")
        self.assertEqual([item.item_id for item in queue.items], ["esc-1", "esc-2", "esc-3"])
        self.assertEqual([item.repeat_count for item in queue.items], [2, 2, 2])

    def test_review_then_apply_approved(self) -> None:
        self.run_main("--workdir", str(self.workdir))
        queue_file = str(self.workdir / "review.json")
        listing = self.policy_engine("review", "list", "--queue", queue_file)
        self.assertEqual(len(listing["items"]), 3)
        self.policy_engine(
            "review", "decide", "esc-1", "--queue", queue_file,
            "--allow", "--reviewer", "dana", "--reason", "stale",
        )
        self.policy_engine(
            "review", "decide", "esc-2", "--queue", queue_file,
            "--deny", "--reviewer", "dana", "--reason", "keep it",
        )
        old, scratch = (self.workdir / "sandbox" / "project" / name for name in ("old-report.tmp", "scratch.tmp"))
        code, out, _ = self.run_main("--workdir", str(self.workdir), "--apply-approved")
        self.assertEqual(code, 0)
        self.assertFalse(old.exists())
        self.assertTrue(scratch.exists())
        self.assertIn("approved by dana -> deleted project/old-report.tmp", out)
        self.assertIn("denied by dana", out)
        self.assertIn("still pending", out)
        # Applying twice does nothing the second time.
        _, out, _ = self.run_main("--workdir", str(self.workdir), "--apply-approved")
        self.assertIn("already applied", out)

    def test_add_rule_changes_the_next_run(self) -> None:
        self.run_main("--workdir", str(self.workdir))
        queue_file = str(self.workdir / "review.json")
        added = self.policy_engine(
            "review", "add-rule", "esc-2", "--queue", queue_file,
            "--policy", str(self.workdir / "agent-policy.json"),
            "--outcome", "allow",
            "--when", json.dumps({"agent.id": "cleanup-agent", "tool": "delete_file", "args.path": "project/scratch.tmp"}),
            "--reviewer", "dana", "--reason", "scratch is disposable",
        )
        new_policy = added["resolution"]["new_policy_file"]
        _, out, _ = self.run_main("--workdir", str(self.workdir), "--policy", new_policy)
        self.assertFalse((self.workdir / "sandbox" / "project" / "scratch.tmp").exists())
        self.assertTrue((self.workdir / "sandbox" / "project" / "old-report.tmp").exists())
        self.assertIn("v1.1", out)

    def test_default_run_does_not_load_the_llm_module(self) -> None:
        code = (
            "import sys, run; "
            f"sys.exit(run.main(['--workdir', {str(self.workdir)!r}]) or ('openai_planner' in sys.modules))"
        )
        completed = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, env=ENV, cwd=EXAMPLE,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_one_command_works_as_documented(self) -> None:
        completed = subprocess.run(
            [sys.executable, "examples/guarded_agent/run.py", "--workdir", str(self.workdir)],
            capture_output=True, text=True, env=ENV, cwd=ROOT,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("4 allowed, 1 denied, 3 escalated", completed.stdout)


class OptionalLLMModeTests(NetworkBlockedTestCase):
    def test_missing_key_prints_help_and_does_nothing(self) -> None:
        env = {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
            code = guarded_run.main(["--llm", "openai", "--workdir", str(self.workdir)])
        self.assertEqual(code, 2)
        self.assertIn("OPENAI_API_KEY is not set", err.getvalue())
        self.assertIn("scripted agent", err.getvalue())
        self.assertFalse(self.workdir.exists())

    def test_llm_loop_uses_the_guard_with_a_fake_api(self) -> None:
        def tool_call(call_id, name, args):
            return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

        replies = [
            {"role": "assistant", "content": None, "tool_calls": [
                tool_call("c1", "delete_file", {"path": "project/old-report.tmp"}),
                tool_call("c2", "send_email", {"to": "x@outside.example", "subject": "s", "body": "b"}),
                tool_call("c3", "list_files", {"path": "project"}),
            ]},
            {"role": "assistant", "content": "Done: one delete waits for review; one email was blocked."},
        ]
        requests = []

        class FakeResponse:
            def __init__(self, message):
                self.body = json.dumps({"choices": [{"message": message}]}).encode()

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            requests.append(request)
            return FakeResponse(replies[len(requests) - 1])

        out = io.StringIO()
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-secret"}), \
                mock.patch("urllib.request.urlopen", fake_urlopen), \
                contextlib.redirect_stdout(out):
            code = guarded_run.main(["--llm", "openai", "--workdir", str(self.workdir)])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("queued for review as esc-1", text)
        self.assertIn("rule: deny-external-email", text)
        self.assertIn("Agent says: Done", text)
        self.assertNotIn("sk-test-secret", text)
        self.assertTrue((self.workdir / "sandbox" / "project" / "old-report.tmp").exists())
        self.assertFalse((self.workdir / "outbox.jsonl").exists())
        # The model was told what happened to each call.
        second = json.loads(requests[1].data)
        tool_messages = [m["content"] for m in second["messages"] if m["role"] == "tool"]
        self.assertTrue(tool_messages[0].startswith("PENDING REVIEW"))
        self.assertTrue(tool_messages[1].startswith("BLOCKED by policy"))
        self.assertIn("notes.txt", tool_messages[2])
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer sk-test-secret")
        self.assertEqual({t["function"]["name"] for t in second["tools"]},
                         {"read_file", "list_files", "delete_file", "send_email"})


if __name__ == "__main__":
    unittest.main()
