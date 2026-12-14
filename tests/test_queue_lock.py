import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from policy_engine import Policy, PolicyEngine, ReviewQueue, TaskContract
from policy_engine._lock import QueueLock, QueueLockTimeout, lock_path_for

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
SAMPLE_POLICY = ROOT / "examples" / "sample-policy.json"
GUEST = {"user": {"role": "guest", "suspended": False}, "action": "read"}


def write_lock(path: Path, pid: int, host: str | None = None) -> None:
    lock_path_for(path).write_text(
        json.dumps({"pid": pid, "host": host or socket.gethostname(), "created_at": "x", "token": "t"})
    )


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


class LockCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.queue_path = self.dir / "review.json"
        self.policy = self.dir / "policy.json"
        self.policy.write_text(SAMPLE_POLICY.read_text(encoding="utf-8"), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(SRC), **(env_extra or {}))
        return subprocess.run(
            [sys.executable, "-m", "policy_engine", *args],
            capture_output=True, text=True, env=env, cwd=self.dir,
        )


class QueueLockTests(LockCase):
    def test_lock_file_records_holder_and_is_removed_on_release(self) -> None:
        lock_path = lock_path_for(self.queue_path)
        with QueueLock(self.queue_path):
            info = json.loads(lock_path.read_text())
            self.assertEqual(info["pid"], os.getpid())
            self.assertEqual(info["host"], socket.gethostname())
            self.assertIn("created_at", info)
        self.assertFalse(lock_path.exists())

    def test_second_lock_times_out_and_names_the_lock_file(self) -> None:
        with QueueLock(self.queue_path):
            start = time.monotonic()
            with self.assertRaises(QueueLockTimeout) as caught:
                QueueLock(self.queue_path, timeout=0.3).acquire()
            self.assertGreaterEqual(time.monotonic() - start, 0.3)
        message = str(caught.exception)
        self.assertIn(str(lock_path_for(self.queue_path)), message)
        self.assertIn(f"pid {os.getpid()}", message)

    def test_lock_is_released_when_the_block_raises(self) -> None:
        with self.assertRaises(RuntimeError):
            with ReviewQueue.locked(self.queue_path, missing_ok=True) as queue:
                queue.add(TaskContract("t", "read", {"user": {"role": "guest"}}).evaluate(
                    PolicyEngine(Policy.from_json_file(self.policy))))
                raise RuntimeError("boom")
        self.assertFalse(lock_path_for(self.queue_path).exists())
        # Nothing was saved, because the block failed.
        self.assertFalse(self.queue_path.exists())

    def test_stale_lock_from_a_dead_process_on_this_host_is_cleared(self) -> None:
        write_lock(self.queue_path, dead_pid())
        with ReviewQueue.locked(self.queue_path, missing_ok=True, timeout=1) as queue:
            self.assertEqual(len(queue), 0)
        self.assertFalse(lock_path_for(self.queue_path).exists())

    def test_locks_that_are_not_clearly_stale_are_not_removed(self) -> None:
        cases = {
            "live process": (os.getpid(), socket.gethostname()),
            "other host": (dead_pid(), "some-other-host"),
        }
        for label, (pid, host) in cases.items():
            with self.subTest(case=label):
                write_lock(self.queue_path, pid, host)
                with self.assertRaises(QueueLockTimeout):
                    QueueLock(self.queue_path, timeout=0.2).acquire()
                self.assertTrue(lock_path_for(self.queue_path).exists())
        lock_path_for(self.queue_path).write_text("not json")
        with self.assertRaises(QueueLockTimeout):
            QueueLock(self.queue_path, timeout=0.2).acquire()
        self.assertEqual(lock_path_for(self.queue_path).read_text(), "not json")

    def test_release_does_not_remove_someone_elses_lock(self) -> None:
        lock = QueueLock(self.queue_path)
        lock.acquire()
        write_lock(self.queue_path, os.getpid())  # replaced by another holder
        lock.release()
        self.assertTrue(lock_path_for(self.queue_path).exists())

    def test_timeout_from_environment(self) -> None:
        write_lock(self.queue_path, os.getpid())
        old = os.environ.get("POLICY_ENGINE_LOCK_TIMEOUT")
        os.environ["POLICY_ENGINE_LOCK_TIMEOUT"] = "0.2"
        try:
            start = time.monotonic()
            with self.assertRaisesRegex(QueueLockTimeout, "after 0.2s"):
                QueueLock(self.queue_path).acquire()
            self.assertLess(time.monotonic() - start, 5)
            os.environ["POLICY_ENGINE_LOCK_TIMEOUT"] = "soon"
            with self.assertRaisesRegex(ValueError, "must be a number"):
                QueueLock(self.queue_path).acquire()
        finally:
            if old is None:
                os.environ.pop("POLICY_ENGINE_LOCK_TIMEOUT", None)
            else:
                os.environ["POLICY_ENGINE_LOCK_TIMEOUT"] = old

    def test_threads_do_not_lose_updates(self) -> None:
        writers, per_writer = 4, 15
        errors: list[BaseException] = []

        def writer() -> None:
            try:
                for n in range(per_writer):
                    with ReviewQueue.locked(self.queue_path, missing_ok=True, timeout=30) as queue:
                        result = TaskContract(f"t{n}", "read", {"user": {"role": "guest"}}).evaluate(
                            PolicyEngine(Policy.from_json_file(self.policy)))
                        # A different request each time, so nothing is grouped.
                        queue.add(result, context={**GUEST, "writer": threading.get_ident(), "n": n})
            except BaseException as error:  # pragma: no cover - reported below
                errors.append(error)

        threads = [threading.Thread(target=writer) for _ in range(writers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        queue = ReviewQueue.load(self.queue_path)
        self.assertEqual(len(queue), writers * per_writer)
        ids = [item.item_id for item in queue.items]
        self.assertEqual(len(set(ids)), len(ids))

    def test_processes_do_not_lose_updates(self) -> None:
        writers, per_writer = 4, 8
        # A different request each time, so nothing is grouped.
        processes = [
            subprocess.Popen(
                [sys.executable, "-m", "policy_engine", "evaluate", "policy.json",
                 "--queue", "review.json", "--context", json.dumps({**GUEST, "n": n})],
                cwd=self.dir, env=dict(os.environ, PYTHONPATH=str(SRC)),
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            for n in range(writers * per_writer)
        ]
        for p in processes:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
        queue = ReviewQueue.load(self.queue_path)
        self.assertEqual(len(queue), writers * per_writer)
        self.assertEqual(
            sorted(int(i.item_id.split("-")[1]) for i in queue.items),
            list(range(1, writers * per_writer + 1)),
        )
        self.assertFalse(lock_path_for(self.queue_path).exists())

    def test_concurrent_review_actions_on_different_items_are_all_kept(self) -> None:
        for n in range(6):
            self.run_cli(
                "evaluate", "policy.json", "--queue", "review.json",
                "--context", json.dumps({**GUEST, "n": n}),
            )
        processes = [
            subprocess.Popen(
                [sys.executable, "-m", "policy_engine", "review", "decide", f"esc-{n}",
                 "--queue", "review.json", "--deny", "--reviewer", "dana", "--reason", "no"],
                cwd=self.dir, env=dict(os.environ, PYTHONPATH=str(SRC)),
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            for n in range(1, 7)
        ]
        for p in processes:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
        queue = ReviewQueue.load(self.queue_path)
        self.assertEqual([i.status for i in queue.items], ["decided"] * 6)


class CliLockTests(LockCase):
    def test_cli_times_out_with_exit_2_and_changes_nothing(self) -> None:
        self.run_cli("evaluate", "policy.json", "--queue", "review.json", "--context", json.dumps(GUEST))
        before = self.queue_path.read_text()
        write_lock(self.queue_path, os.getpid())
        for args in (
            ["evaluate", "policy.json", "--queue", "review.json", "--context", json.dumps(GUEST)],
            ["review", "decide", "esc-1", "--queue", "review.json", "--deny", "--reviewer", "d", "--reason", "r"],
            ["review", "list", "--queue", "review.json"],
        ):
            with self.subTest(command=args[0:2]):
                result = self.run_cli(*args, env_extra={"POLICY_ENGINE_LOCK_TIMEOUT": "0.3"})
                self.assertEqual(result.returncode, 2)
                self.assertIn("review.json.lock", result.stderr)
                self.assertIn("Timed out", result.stderr)
        self.assertEqual(self.queue_path.read_text(), before)
        self.assertTrue(lock_path_for(self.queue_path).exists())

    def test_cli_releases_the_lock_after_an_error(self) -> None:
        result = self.run_cli("review", "show", "esc-1", "--queue", "missing.json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(lock_path_for(self.dir / "missing.json").exists())
        self.run_cli("evaluate", "policy.json", "--queue", "review.json", "--context", json.dumps(GUEST))
        result = self.run_cli("review", "decide", "esc-9", "--queue", "review.json", "--deny",
                              "--reviewer", "d", "--reason", "r")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(lock_path_for(self.queue_path).exists())

    def test_add_rule_failure_releases_lock_and_writes_nothing(self) -> None:
        self.run_cli("evaluate", "policy.json", "--queue", "review.json", "--context", json.dumps(GUEST))
        result = self.run_cli("review", "add-rule", "esc-1", "--queue", "review.json", "--policy", "policy.json",
                              "--outcome", "allow", "--when", "{}", "--reviewer", "d", "--reason", "r")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(lock_path_for(self.queue_path).exists())
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["policy.json", "review.json"])

    def test_add_rule_holds_the_lock_while_writing_the_policy(self) -> None:
        self.run_cli("evaluate", "policy.json", "--queue", "review.json", "--context", json.dumps(GUEST))
        seen: list[bool] = []
        original_replace = os.replace

        def spy(src, dst):
            if str(dst).endswith("policy.v1.1.json"):
                seen.append(lock_path_for(self.queue_path).exists())
            return original_replace(src, dst)

        os.replace = spy
        try:
            with ReviewQueue.locked(self.queue_path) as queue:
                queue.add_rule("esc-1", policy_file=self.policy, reviewer="dana", reason="ok", outcome="allow")
        finally:
            os.replace = original_replace
        self.assertEqual(seen, [True])
        self.assertFalse(lock_path_for(self.queue_path).exists())


if __name__ == "__main__":
    unittest.main()
