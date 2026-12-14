"""A cross-platform exclusive lock for a review queue file, using a sidecar file."""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT = 10.0
_POLL_SECONDS = 0.05


class QueueLockTimeout(ValueError):
    """Raised when a queue lock could not be acquired before the timeout."""


def lock_path_for(queue_path: str | Path) -> Path:
    return Path(str(Path(queue_path)) + ".lock")


def default_timeout() -> float:
    value = os.environ.get("POLICY_ENGINE_LOCK_TIMEOUT")
    if value is None or not value.strip():
        return DEFAULT_TIMEOUT
    try:
        timeout = float(value)
    except ValueError:
        raise ValueError("POLICY_ENGINE_LOCK_TIMEOUT must be a number of seconds.") from None
    if timeout < 0:
        raise ValueError("POLICY_ENGINE_LOCK_TIMEOUT must not be negative.")
    return timeout


def _process_alive(pid: int) -> bool | None:
    """Return True/False if known, or None if it cannot be determined."""
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) would end the process on Windows, so use the API.
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False if kernel32.GetLastError() == 87 else None  # 87: no such pid
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return None
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _read_lock(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_stale(path: Path) -> bool:
    """A lock is stale only if its holder ran on this host and is no longer running."""
    info = _read_lock(path)
    if info is None:
        return False
    if info.get("host") != socket.gethostname():
        return False
    pid = info.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool):
        return False
    return _process_alive(pid) is False


def _remove_if_unchanged(path: Path, expected: bytes | None) -> bool:
    """Remove the lock file only if its content is still ``expected``."""
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        return True
    if current != expected:
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    return True


class QueueLock:
    """Hold an exclusive lock on ``<queue>.lock`` for a whole read-change-write."""

    def __init__(self, queue_path: str | Path, timeout: float | None = None) -> None:
        self.queue_path = Path(queue_path)
        self.path = lock_path_for(queue_path)
        self.timeout = default_timeout() if timeout is None else float(timeout)
        self._content: bytes | None = None

    def acquire(self) -> None:
        if self._content is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        content = (
            json.dumps(
                {
                    "pid": os.getpid(),
                    "host": socket.gethostname(),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "token": uuid.uuid4().hex,
                }
            )
            + "\n"
        ).encode("utf-8")
        while True:
            try:
                handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                if self._try_clear_stale():
                    continue
                if time.monotonic() >= deadline:
                    raise QueueLockTimeout(self._timeout_message()) from None
                time.sleep(_POLL_SECONDS)
                continue
            try:
                os.write(handle, content)
            finally:
                os.close(handle)
            self._content = content
            return

    def _try_clear_stale(self) -> bool:
        try:
            before = self.path.read_bytes()
        except OSError:
            return False
        if not _is_stale(self.path):
            return False
        return _remove_if_unchanged(self.path, before)

    def _timeout_message(self) -> str:
        holder = _read_lock(self.path)
        detail = ""
        if holder:
            detail = (
                f" It is held by pid {holder.get('pid')} on {holder.get('host')}"
                f" since {holder.get('created_at')}."
            )
        return (
            f"Timed out after {self.timeout:g}s waiting for the review queue lock "
            f"'{self.path}'.{detail} If that process is gone and the lock remains, "
            f"delete '{self.path}'."
        )

    def release(self) -> None:
        if self._content is None:
            return
        content, self._content = self._content, None
        # Only remove the lock if it is still ours.
        _remove_if_unchanged(self.path, content)

    def __enter__(self) -> QueueLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
