"""Repeated identical escalations are grouped into one pending review item."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from policy_engine import Policy, PolicyEngine, ReviewError, ReviewQueue, TaskContract
from policy_engine import review_queue
from policy_engine._lock import lock_path_for
from policy_engine.review_queue import duplicate_key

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


def make_result(engine: PolicyEngine, task_id: str, context: dict):
    return TaskContract(task_id, context["action"], {k: v for k, v in context.items() if k != "action"}).evaluate(engine)


class QueueGroupingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = Policy.from_json_file(SAMPLE_POLICY)
        self.engine = PolicyEngine(self.policy)
        self.queue = ReviewQueue()
        # The task contract puts task_id in the context it evaluates, so build
        # the stored context the same way the CLI does: without a task ID.
        self.context = dict(GUEST)

    def add(self, task_id: str = "t1", context=None, **kwargs):
        context = self.context if context is None else context
        result = make_result(self.engine, task_id, context)
        return self.queue.add(result, context=context, **kwargs)

    def test_identical_requests_merge_into_one_item(self) -> None:
        first = self.add("t1")
        with mock.patch.object(review_queue, "_now", return_value="2030-01-01T00:00:00+00:00"):
            second = self.add("t2")
        third = self.add("t3")
        self.assertIs(first, second)
        self.assertIs(first, third)
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(first.item_id, "esc-1")
        self.assertEqual(first.repeat_count, 3)
        self.assertEqual(first.task.task_id, "t1")  # the first task stays the item's task
        self.assertEqual(first.last_task_id, "t3")
        self.assertNotEqual(first.last_seen_at, first.created_at)

    def test_last_seen_moves_forward_on_each_repeat(self) -> None:
        item = self.add("t1")
        with mock.patch.object(review_queue, "_now", return_value="2031-01-01T00:00:00+00:00"):
            self.add("t2")
        self.assertEqual(item.last_seen_at, "2031-01-01T00:00:00+00:00")
        with mock.patch.object(review_queue, "_now", return_value="2032-01-01T00:00:00+00:00"):
            self.add("t3")
        self.assertEqual(item.last_seen_at, "2032-01-01T00:00:00+00:00")

    def test_a_new_item_starts_at_one(self) -> None:
        item = self.add()
        self.assertEqual(item.repeat_count, 1)
        self.assertEqual(item.last_seen_at, item.created_at)
        self.assertEqual(item.last_task_id, "t1")

    def test_different_context_is_a_separate_item(self) -> None:
        first = self.add("t1")
        other = copy.deepcopy(self.context)
        other["user"]["role"] = "visitor"
        second = self.add("t2", other)
        extra = dict(self.context, region="eu")
        third = self.add("t3", extra)
        self.assertEqual([i.item_id for i in (first, second, third)], ["esc-1", "esc-2", "esc-3"])
        self.assertEqual([i.repeat_count for i in self.queue.items], [1, 1, 1])

    def test_key_order_does_not_matter_but_values_and_types_do(self) -> None:
        first = self.add("t1", {"action": "read", "user": {"role": "guest", "suspended": False}})
        reordered = self.add("t2", {"user": {"suspended": False, "role": "guest"}, "action": "read"})
        self.assertIs(first, reordered)
        self.assertEqual(first.repeat_count, 2)
        # false and 0 are different values, so they are different requests.
        other = self.add("t3", {"user": {"role": "guest", "suspended": 0}, "action": "read"})
        self.assertIsNot(first, other)

    def test_different_policy_version_or_name_is_separate(self) -> None:
        first = self.add("t1")
        for label, change in (("version", {"version": "9.9"}), ("name", {"name": "other-policy"})):
            with self.subTest(label):
                raw = json.loads(SAMPLE_POLICY.read_text(encoding="utf-8"))
                raw.update(change)
                engine = PolicyEngine(Policy.from_mapping(raw))
                result = make_result(engine, "t9", self.context)
                item = self.queue.add(result, context=self.context)
                self.assertIsNot(item, first)
        self.assertEqual(len(self.queue), 3)
        self.assertEqual(first.repeat_count, 1)

    def test_different_reason_or_matched_rules_is_separate(self) -> None:
        result = make_result(self.engine, "t1", self.context)
        other_reason = type(result)(
            task_id="t2", status=result.status, decision=result.decision, reason="something_else",
            matched_rule_ids=result.matched_rule_ids, policy_version=result.policy_version,
            policy_name=result.policy_name, evidence=result.evidence,
        )
        other_rules = type(result)(
            task_id="t3", status=result.status, decision=result.decision, reason=result.reason,
            matched_rule_ids=("some-rule",), policy_version=result.policy_version,
            policy_name=result.policy_name, evidence=result.evidence,
        )
        for task in (result, other_reason, other_rules):
            self.queue.add(task, context=self.context)
        self.assertEqual(len(self.queue), 3)

    def test_items_without_context_are_never_merged(self) -> None:
        result = make_result(self.engine, "t1", self.context)
        a = self.queue.add(result)
        b = self.queue.add(result)
        self.assertIsNot(a, b)
        self.assertEqual(len(self.queue), 2)
        self.assertIsNone(duplicate_key(result, None))
        # A context-less item is not merged into by a request that has a context either.
        c = self.queue.add(result, context=self.context)
        self.assertEqual([i.repeat_count for i in self.queue.items], [1, 1, 1])
        self.assertIsNot(c, a)

    def test_decided_rule_added_and_dismissed_items_are_not_merged_into(self) -> None:
        for n, action in enumerate(("decide", "dismiss", "rule")):
            context = dict(self.context, case=action)
            item = self.add(f"a{n}", context)
            if action == "decide":
                self.queue.decide(item.item_id, "allow", reviewer="dana", reason="ok")
            elif action == "dismiss":
                self.queue.reject(item.item_id, reviewer="dana", reason="no")
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    policy = Path(tmp) / "policy.json"
                    policy.write_text(SAMPLE_POLICY.read_text(encoding="utf-8"), encoding="utf-8")
                    self.queue.add_rule(
                        item.item_id, policy_file=policy, reviewer="dana", reason="ok",
                        outcome="escalate", conditions={"case": "rule"},
                    )
            again = self.add(f"b{n}", context)
            self.assertIsNot(again, item, action)
            self.assertEqual(again.status, "pending")
            self.assertEqual(again.repeat_count, 1)
            self.assertEqual(item.repeat_count, 1, "the closed item is left alone")
        self.assertEqual(len(self.queue), 6)
        self.assertEqual([i.item_id for i in self.queue.items], [f"esc-{n}" for n in range(1, 7)])

    def test_a_repeat_after_a_decision_then_merges_into_the_new_pending_item(self) -> None:
        first = self.add("t1")
        self.queue.decide(first.item_id, "deny", reviewer="dana", reason="no")
        second = self.add("t2")
        third = self.add("t3")
        self.assertIs(second, third)
        self.assertEqual((second.item_id, second.repeat_count), ("esc-2", 2))

    def test_pending_item_with_a_pending_proposal_still_groups(self) -> None:
        first = self.add("t1")
        self.queue.propose(first.item_id, outcome="allow", reason="ok", proposed_by="pat")
        again = self.add("t2")
        self.assertIs(first, again)
        self.assertEqual(again.repeat_count, 2)
        self.assertIsNotNone(again.pending_proposal)

    def test_merges_into_the_oldest_matching_pending_item(self) -> None:
        a = self.add("t1", group_repeats=False)
        b = self.add("t2", group_repeats=False)
        self.assertEqual(len(self.queue), 2)
        self.assertIs(self.add("t3"), a)
        self.assertEqual((a.repeat_count, b.repeat_count), (2, 1))

    def test_group_repeats_false_always_makes_a_new_item(self) -> None:
        self.add("t1")
        item = self.add("t2", group_repeats=False)
        self.assertEqual(item.item_id, "esc-2")
        self.assertEqual(len(self.queue), 2)

    def test_ids_stay_stable_and_are_not_reused(self) -> None:
        self.add("t1")
        self.add("t2")
        other = self.add("t3", RESTRICTED)
        self.assertEqual(other.item_id, "esc-2")
        self.assertEqual(self.queue.to_dict()["next_id"], 3)

    def test_merge_survives_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            self.add("t1")
            self.add("t2")
            self.queue.save(path)
            loaded = ReviewQueue.load(path)
            item = loaded.get("esc-1")
            self.assertEqual((item.repeat_count, item.last_task_id), (2, "t2"))
            self.assertEqual(loaded.to_dict(), self.queue.to_dict())
            # A repeat after reloading still merges.
            result = make_result(self.engine, "t3", self.context)
            self.assertIs(loaded.add(result, context=self.context), item)
            self.assertEqual(item.repeat_count, 3)

    def test_old_queue_file_without_the_new_fields_loads_with_count_one(self) -> None:
        self.add("t1")
        data = json.loads(json.dumps(self.queue.to_dict()))
        for field in ("repeat_count", "last_seen_at", "last_task_id"):
            del data["items"][0][field]
        item = ReviewQueue.from_dict(data).get("esc-1")
        self.assertEqual(item.repeat_count, 1)
        self.assertEqual(item.last_seen_at, item.created_at)
        self.assertEqual(item.last_task_id, "t1")
        self.assertEqual(item.summary()["repeat_count"], 1)

    def test_old_pending_item_can_be_merged_into(self) -> None:
        self.add("t1")
        data = json.loads(json.dumps(self.queue.to_dict()))
        for field in ("repeat_count", "last_seen_at", "last_task_id"):
            del data["items"][0][field]
        loaded = ReviewQueue.from_dict(data)
        again = loaded.add(make_result(self.engine, "t2", self.context), context=self.context)
        self.assertEqual((again.item_id, again.repeat_count), ("esc-1", 2))

    def test_bad_repeat_fields_are_rejected(self) -> None:
        self.add("t1")
        for value in (0, -1, "2", True, 1.5):
            with self.subTest(value=value):
                data = json.loads(json.dumps(self.queue.to_dict()))
                data["items"][0]["repeat_count"] = value
                with self.assertRaisesRegex(ReviewError, "repeat_count"):
                    ReviewQueue.from_dict(data)
        data = json.loads(json.dumps(self.queue.to_dict()))
        data["items"][0]["last_seen_at"] = ""
        with self.assertRaises(ReviewError):
            ReviewQueue.from_dict(data)

    def test_summary_and_to_dict_carry_the_new_fields(self) -> None:
        item = self.add("t1")
        self.add("t2")
        summary = item.summary()
        self.assertEqual(summary["repeat_count"], 2)
        self.assertEqual(summary["last_task_id"], "t2")
        self.assertEqual(summary["last_seen_at"], item.last_seen_at)
        self.assertEqual(summary["seen"], f"asked 2 times, last seen {item.last_seen_at}")
        self.assertTrue(summary["seen"].startswith("asked 2 times"))
        self.assertEqual(item.to_dict()["repeat_count"], 2)
        # Every old summary key is still there.
        for key in ("id", "status", "created_at", "task_id", "reason", "matched_rule_ids",
                    "policy", "policy_version", "checked_fields", "missing_fields", "pending_proposal"):
            self.assertIn(key, summary)

    def test_seen_text_for_one_request(self) -> None:
        item = self.add("t1")
        self.assertEqual(item.seen_text(), f"asked 1 time, last seen {item.created_at}")

    def test_duplicate_key_is_canonical_and_ignores_the_task_id(self) -> None:
        a = make_result(self.engine, "t1", GUEST)
        b = make_result(self.engine, "t2", GUEST)
        reordered = {"action": "read", "document": {"classification": "public"},
                     "user": {"suspended": False, "role": "guest"}}
        self.assertEqual(duplicate_key(a, GUEST), duplicate_key(b, reordered))
        self.assertNotEqual(duplicate_key(a, GUEST), duplicate_key(a, RESTRICTED))


class CliGroupingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "policy.json").write_text(SAMPLE_POLICY.read_text(encoding="utf-8"), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(SRC))
        return subprocess.run(
            [sys.executable, "-m", "policy_engine", *args],
            capture_output=True, text=True, env=env, cwd=self.dir,
        )

    def evaluate(self, context: dict, *extra: str) -> subprocess.CompletedProcess:
        result = self.run_cli("evaluate", "policy.json", "--queue", "review.json",
                              "--context", json.dumps(context), *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_evaluate_twice_gives_one_item_with_count_two(self) -> None:
        first = self.evaluate(GUEST, "--task-id", "run-1")
        second = self.evaluate(GUEST, "--task-id", "run-2")
        self.assertEqual(first.stderr, "")
        self.assertEqual(json.loads(first.stdout)["review_item_id"], "esc-1")
        self.assertEqual(json.loads(first.stdout)["review_item_repeat_count"], 1)
        out = json.loads(second.stdout)
        self.assertEqual(out["outcome"], "escalate")
        self.assertEqual((out["review_item_id"], out["review_item_repeat_count"]), ("esc-1", 2))
        self.assertIn("identical to pending item esc-1", second.stderr)
        self.assertIn("asked 2 times", second.stderr)
        listing = json.loads(self.run_cli("review", "list", "--queue", "review.json").stdout)
        self.assertEqual(len(listing["items"]), 1)
        item = listing["items"][0]
        self.assertEqual((item["repeat_count"], item["task_id"], item["last_task_id"]), (2, "run-1", "run-2"))
        self.assertTrue(item["seen"].startswith("asked 2 times, last seen "))

    def test_review_show_displays_the_count(self) -> None:
        self.evaluate(GUEST)
        self.evaluate(GUEST)
        self.evaluate(GUEST)
        shown = json.loads(self.run_cli("review", "show", "esc-1", "--queue", "review.json").stdout)
        self.assertEqual(shown["repeat_count"], 3)
        self.assertTrue(shown["seen"].startswith("asked 3 times, last seen "))
        self.assertTrue(shown["seen"].endswith(shown["last_seen_at"]))
        for key in ("id", "task", "context", "policy_file", "proposals", "resolution", "created_at"):
            self.assertIn(key, shown)
        # The display text is not written to the file.
        saved = json.loads((self.dir / "review.json").read_text(encoding="utf-8"))
        self.assertNotIn("seen", saved["items"][0])
        self.assertEqual(saved["items"][0]["repeat_count"], 3)

    def test_different_requests_stay_separate(self) -> None:
        self.evaluate(GUEST)
        out = json.loads(self.evaluate(RESTRICTED).stdout)
        self.assertEqual((out["review_item_id"], out["review_item_repeat_count"]), ("esc-2", 1))

    def test_no_group_flag_always_adds_a_new_item(self) -> None:
        self.evaluate(GUEST)
        result = self.evaluate(GUEST, "--no-group")
        self.assertEqual(json.loads(result.stdout)["review_item_id"], "esc-2")
        self.assertEqual(result.stderr, "")

    def test_non_escalations_show_a_null_count(self) -> None:
        allowed = {"user": {"role": "reader", "suspended": False},
                   "document": {"classification": "public"}, "action": "read"}
        out = json.loads(self.evaluate(allowed).stdout)
        self.assertIsNone(out["review_item_id"])
        self.assertIsNone(out["review_item_repeat_count"])

    def test_a_decided_item_is_not_merged_into(self) -> None:
        self.evaluate(GUEST)
        self.evaluate(GUEST)
        decided = self.run_cli("review", "decide", "esc-1", "--queue", "review.json", "--allow",
                               "--reviewer", "dana", "--reason", "ok")
        self.assertEqual(decided.returncode, 0, decided.stderr)
        result = self.evaluate(GUEST)
        out = json.loads(result.stdout)
        self.assertEqual((out["review_item_id"], out["review_item_repeat_count"]), ("esc-2", 1))
        self.assertEqual(result.stderr, "")
        listing = json.loads(self.run_cli("review", "list", "--queue", "review.json", "--all").stdout)
        self.assertEqual([(i["id"], i["status"], i["repeat_count"]) for i in listing["items"]],
                         [("esc-1", "decided", 2), ("esc-2", "pending", 1)])

    def test_one_decision_covers_all_repeats(self) -> None:
        for _ in range(4):
            self.evaluate(GUEST)
        self.run_cli("review", "reject", "esc-1", "--queue", "review.json",
                     "--reviewer", "dana", "--reason", "no")
        listing = json.loads(self.run_cli("review", "list", "--queue", "review.json").stdout)
        self.assertEqual(listing["items"], [])

    def test_concurrent_identical_requests_are_all_counted(self) -> None:
        count = 12
        processes = [
            subprocess.Popen(
                [sys.executable, "-m", "policy_engine", "evaluate", "policy.json",
                 "--queue", "review.json", "--context", json.dumps(GUEST), "--task-id", f"p{n}"],
                cwd=self.dir, env=dict(os.environ, PYTHONPATH=str(SRC)),
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            for n in range(count)
        ]
        for p in processes:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
        queue = ReviewQueue.load(self.dir / "review.json")
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue.get("esc-1").repeat_count, count)
        self.assertFalse(lock_path_for(self.dir / "review.json").exists())

    def test_concurrent_threads_are_all_counted_under_the_lock(self) -> None:
        path = self.dir / "review.json"
        engine = PolicyEngine(Policy.from_json_file(self.dir / "policy.json"))
        errors: list[BaseException] = []

        def writer(offset: int) -> None:
            try:
                for n in range(10):
                    with ReviewQueue.locked(path, missing_ok=True, timeout=30) as queue:
                        queue.add(make_result(engine, f"t{offset}-{n}", GUEST), context=GUEST)
            except BaseException as error:  # pragma: no cover - reported below
                errors.append(error)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        queue = ReviewQueue.load(path)
        self.assertEqual((len(queue), queue.get("esc-1").repeat_count), (1, 40))

    def test_a_failed_block_does_not_save_the_merge(self) -> None:
        path = self.dir / "review.json"
        self.evaluate(GUEST)
        engine = PolicyEngine(Policy.from_json_file(self.dir / "policy.json"))
        with self.assertRaises(RuntimeError):
            with ReviewQueue.locked(path) as queue:
                queue.add(make_result(engine, "t2", GUEST), context=GUEST)
                raise RuntimeError("boom")
        self.assertEqual(ReviewQueue.load(path).get("esc-1").repeat_count, 1)


if __name__ == "__main__":
    unittest.main()
