"""End-to-end tests for the review commands, run in a temporary folder."""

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

GUEST = {
    "user": {"role": "guest", "suspended": False},
    "document": {"classification": "public"},
    "action": "read",
}
RESTRICTED = {
    "user": {"role": "reader", "suspended": False},
    "document": {"classification": "restricted"},
    "action": "read",
}
ALLOWED = {
    "user": {"role": "reader", "suspended": False},
    "document": {"classification": "public"},
    "action": "read",
}


class ReviewCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "policy.json").write_text(SAMPLE_POLICY.read_text(encoding="utf-8"), encoding="utf-8")
        self.original = (self.dir / "policy.json").read_text(encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(SRC))
        return subprocess.run(
            [sys.executable, "-m", "policy_engine", *args],
            capture_output=True, text=True, env=env, cwd=self.dir,
        )

    def ok(self, *args: str, warns: bool = False) -> dict:
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        if warns:
            # add-rule warns on stderr when the rule leaves out a request field.
            self.assertTrue(result.stderr.startswith("Warning: this rule will "), result.stderr)
        else:
            self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def fails(self, *args: str, message: str = "") -> str:
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn(message, result.stderr)
        return result.stderr

    def evaluate(self, context: dict, policy: str = "policy.json", *extra: str) -> dict:
        return self.ok("evaluate", policy, "--queue", "review.json", "--context", json.dumps(context), *extra)

    def test_evaluate_without_queue_is_unchanged(self) -> None:
        output = self.ok("evaluate", "policy.json", "--context", json.dumps(GUEST))
        self.assertNotIn("review_item_id", output)
        self.assertFalse((self.dir / "review.json").exists())

    def test_evaluate_queues_only_escalations(self) -> None:
        allowed = self.evaluate(ALLOWED)
        self.assertEqual(allowed["outcome"], "allow")
        self.assertIsNone(allowed["review_item_id"])
        self.assertFalse((self.dir / "review.json").exists())

        first = self.evaluate(GUEST, "policy.json", "--task-id", "guest-read")
        second = self.evaluate(RESTRICTED)
        self.assertEqual(first["outcome"], "escalate")
        self.assertEqual(first["review_item_id"], "esc-1")
        self.assertEqual(second["review_item_id"], "esc-2")

        listing = self.ok("review", "list", "--queue", "review.json")
        self.assertEqual([i["id"] for i in listing["items"]], ["esc-1", "esc-2"])
        self.assertEqual(listing["items"][0]["task_id"], "guest-read")
        self.assertEqual(listing["items"][0]["reason"], "no_matching_rule")
        self.assertEqual(listing["items"][0]["checked_fields"]["user.role"], "guest")
        self.assertEqual(listing["items"][1]["matched_rule_ids"], ["escalate-restricted-documents"])

        shown = self.ok("review", "show", "esc-1", "--queue", "review.json")
        self.assertEqual(shown["context"]["user"]["role"], "guest")
        self.assertEqual(shown["task"]["evidence"], first["evidence"])
        self.assertEqual(shown["policy_file"], "policy.json")

    def test_add_rule_end_to_end(self) -> None:
        self.evaluate(GUEST)
        result = self.ok(
            "review", "add-rule", "esc-1", "--queue", "review.json",
            "--policy", "policy.json", "--outcome", "allow",
            "--when", json.dumps({"user.role": "guest", "action": "read", "document.classification": "public"}),
            "--reviewer", "dana", "--reason", "Guests may read public documents.",
            "--rule-reason", "guest_can_read_public", warns=True,
        )
        self.assertEqual(result["status"], "rule_added")
        resolution = result["resolution"]
        self.assertEqual(resolution["new_policy_file"], "policy.v1.1.json")
        self.assertEqual(resolution["new_version"], "1.1")
        self.assertEqual(resolution["new_decision"]["outcome"], "allow")
        self.assertEqual(result["proposal"]["status"], "approved")

        # Old policy untouched; the new file gives the new outcome.
        self.assertEqual((self.dir / "policy.json").read_text(encoding="utf-8"), self.original)
        again_old = self.ok("evaluate", "policy.json", "--context", json.dumps(GUEST))
        again_new = self.ok("evaluate", "policy.v1.1.json", "--context", json.dumps(GUEST))
        self.assertEqual(again_old["outcome"], "escalate")
        self.assertEqual(again_new["outcome"], "allow")
        self.assertEqual(again_new["reason"], "guest_can_read_public")
        self.assertEqual(again_new["policy_version"], "1.1")

        self.assertEqual(self.ok("review", "list", "--queue", "review.json")["items"], [])
        everything = self.ok("review", "list", "--queue", "review.json", "--all")
        self.assertEqual(everything["items"][0]["status"], "rule_added")

        self.fails("review", "add-rule", "esc-1", "--queue", "review.json", "--policy", "policy.json",
                   "--outcome", "allow", "--reviewer", "dana", "--reason", "again", message="already rule_added")

    def test_decide_and_reject(self) -> None:
        self.evaluate(GUEST)
        self.evaluate(RESTRICTED)
        decided = self.ok("review", "decide", "esc-1", "--queue", "review.json", "--deny",
                          "--reviewer", "dana", "--reason", "Not for guests today.")
        self.assertEqual(decided["status"], "decided")
        self.assertEqual(decided["resolution"]["decision"], "deny")
        dismissed = self.ok("review", "reject", "esc-2", "--queue", "review.json",
                            "--reviewer", "dana", "--reason", "Duplicate of an earlier request.")
        self.assertEqual(dismissed["status"], "dismissed")
        self.assertEqual((self.dir / "policy.json").read_text(encoding="utf-8"), self.original)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["policy.json", "review.json"])
        self.fails("review", "decide", "esc-1", "--queue", "review.json", "--allow",
                   "--reviewer", "dana", "--reason", "x", message="already decided")

    def test_propose_then_reject_or_approve(self) -> None:
        self.evaluate(GUEST)
        when = json.dumps({"user.role": "guest", "action": "read"})
        proposed = self.ok("review", "propose", "esc-1", "--queue", "review.json", "--outcome", "allow",
                           "--when", when, "--proposed-by", "pat", "--reason", "guest_read")
        self.assertEqual(proposed["status"], "pending")
        self.assertEqual(proposed["proposal"]["proposed_by"], "pat")
        self.fails("review", "add-rule", "esc-1", "--queue", "review.json", "--policy", "policy.json",
                   "--reviewer", "PAT", "--reason", "mine", message="person who proposed it")
        rejected = self.ok("review", "reject", "esc-1", "--queue", "review.json",
                           "--reviewer", "lee", "--reason", "Too broad.")
        self.assertEqual(rejected["status"], "pending")
        self.assertEqual(rejected["proposal"]["status"], "rejected")

        self.ok("review", "propose", "esc-1", "--queue", "review.json", "--outcome", "allow",
                "--when", json.dumps({"user.role": "guest", "action": "read", "document.classification": "public"}),
                "--proposed-by", "pat", "--reason", "guest_public_read")
        added = self.ok("review", "add-rule", "esc-1", "--queue", "review.json", "--policy", "policy.json",
                        "--reviewer", "lee", "--reason", "Narrow enough.", warns=True)
        self.assertEqual(added["status"], "rule_added")
        self.assertEqual(added["proposal"]["review"]["reviewer"], "lee")
        shown = self.ok("review", "show", "esc-1", "--queue", "review.json")
        self.assertEqual([p["status"] for p in shown["proposals"]], ["rejected", "approved"])

    def test_error_cases_exit_2(self) -> None:
        self.evaluate(GUEST)
        q = ("--queue", "review.json")
        self.fails("review", "show", "esc-9", *q, message="Unknown review item 'esc-9'")
        self.fails("review", "list", "--queue", "missing.json", message="No such file")
        self.fails("review", "add-rule", "esc-1", *q, "--policy", "policy.json", "--outcome", "allow",
                   "--when", "{}", "--reviewer", "dana", "--reason", "x", message="must not be empty")
        self.fails("review", "add-rule", "esc-1", *q, "--policy", "policy.json", "--outcome", "allow",
                   "--when", "[1]", "--reviewer", "dana", "--reason", "x", message="--when must be a JSON object")
        self.fails("review", "add-rule", "esc-1", *q, "--policy", "nope.json", "--outcome", "allow",
                   "--reviewer", "dana", "--reason", "x", message="No such file")
        (self.dir / "bad.json").write_text('{"name": "sample-access-policy", "version": "1", "rules": [{"id": "a", "outcome": "allow"}]}')
        self.fails("review", "add-rule", "esc-1", *q, "--policy", "bad.json", "--outcome", "allow",
                   "--reviewer", "dana", "--reason", "x", message="'when' is required")
        self.fails("review", "add-rule", "esc-1", *q, "--policy", "policy.json", "--outcome", "allow",
                   "--out", "policy.json", "--reviewer", "dana", "--reason", "x", message="Refusing to overwrite")
        self.fails("review", "add-rule", "esc-1", *q, "--policy", "policy.json", "--outcome", "allow",
                   "--position", "-1", "--reviewer", "dana", "--reason", "x", message="Position")
        self.fails("review", "decide", "esc-1", *q, "--allow", "--reviewer", " ", "--reason", "x",
                   message="Reviewer must be a non-empty string")
        (self.dir / "junk.json").write_text("{}")
        self.fails("review", "list", "--queue", "junk.json", message="Not a review queue file")
        # argparse usage errors also exit 2.
        self.assertEqual(self.run_cli("review", "decide", "esc-1", *q, "--reviewer", "d", "--reason", "x").returncode, 2)
        self.assertEqual(self.run_cli("review", "list").returncode, 2)
        # Nothing was written or changed by the failures.
        self.assertEqual((self.dir / "policy.json").read_text(encoding="utf-8"), self.original)
        self.assertEqual(self.ok("review", "list", *q)["items"][0]["status"], "pending")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         ["bad.json", "junk.json", "policy.json", "review.json"])


if __name__ == "__main__":
    unittest.main()
