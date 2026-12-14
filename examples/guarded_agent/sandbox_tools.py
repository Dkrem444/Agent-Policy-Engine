"""Tools for the example agent. They work only inside one sandbox folder.

Nothing here touches the network. ``send_email`` only appends a line to an
outbox file; it never sends anything.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

MAX_READ_CHARS = 4000


class ToolError(Exception):
    """A tool refused to run, for example because a path left the sandbox."""


def parse_address(address: Any) -> tuple[str, str] | None:
    """Return (local, domain) for a plain single address, or None if it is not one."""
    if not isinstance(address, str):
        return None
    text = address.strip()
    if text.count("@") != 1 or any(ch in text for ch in " \t\r\n,;<>()\"'"):
        return None
    local, domain = text.split("@")
    if not local or not domain or "." not in domain or domain.startswith(".") or domain.endswith("."):
        return None
    return local, domain.lower()


class Toolbox:
    """The tools an agent can call, confined to ``root``."""

    def __init__(self, root: str | Path, outbox: str | Path) -> None:
        self.root = Path(root).resolve()
        self.outbox = Path(outbox).resolve()
        if self.outbox == self.root or self.root in self.outbox.parents:
            raise ValueError("The outbox must be outside the sandbox folder.")
        self.tools: dict[str, Callable[..., str]] = {
            "read_file": self.read_file,
            "list_files": self.list_files,
            "delete_file": self.delete_file,
            "send_email": self.send_email,
        }

    # -- path safety ---------------------------------------------------------
    def resolve(self, path: Any) -> Path:
        """Resolve ``path`` inside the sandbox, or raise ToolError.

        Absolute paths, ``..`` and symlinks that lead outside are all refused,
        because the final resolved location is what is checked.
        """
        if not isinstance(path, str) or not path.strip():
            raise ToolError("path must be a non-empty string")
        resolved = (self.root / path).resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise ToolError(f"path '{path}' is outside the sandbox")
        return resolved

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    # -- tools ---------------------------------------------------------------
    def read_file(self, path: str) -> str:
        target = self.resolve(path)
        if not target.is_file():
            raise ToolError(f"'{path}' is not a file")
        text = target.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_READ_CHARS:
            text = text[:MAX_READ_CHARS] + "\n[truncated]"
        return text

    def list_files(self, path: str = ".") -> str:
        target = self.resolve(path)
        if not target.is_dir():
            raise ToolError(f"'{path}' is not a folder")
        names = sorted(
            entry.name + ("/" if entry.is_dir() else "") for entry in target.iterdir()
        )
        return "\n".join(names) if names else "(empty)"

    def delete_file(self, path: str) -> str:
        target = self.resolve(path)
        if target.is_symlink():
            raise ToolError("refusing to delete a symbolic link")
        if not target.is_file():
            raise ToolError(f"'{path}' is not a file")
        target.unlink()
        return f"deleted {self.relative(target)}"

    def send_email(self, to: str, subject: str, body: str) -> str:
        parsed = parse_address(to)
        if parsed is None:
            raise ToolError("'to' must be one plain email address")
        entry = {
            "simulated": True,
            "at": datetime.now(timezone.utc).isoformat(),
            "to": to.strip(),
            "subject": str(subject),
            "body": str(body),
        }
        self.outbox.parent.mkdir(parents=True, exist_ok=True)
        with self.outbox.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")
        return f"email to {to.strip()} written to the outbox (simulated, not sent)"

    def run(self, tool: str, args: dict[str, Any]) -> str:
        """Run a tool by name; wrong or missing arguments raise ToolError."""
        function = self.tools.get(tool)
        if function is None:
            raise ToolError(f"no such tool: {tool}")
        try:
            return function(**args)
        except TypeError as error:
            raise ToolError(f"bad arguments for {tool}: {error}") from None


TOOL_SPECS = [
    {
        "name": "list_files",
        "description": "List the files in a folder inside the project sandbox.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Folder path, e.g. 'project'"}},
            "required": ["path"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file inside the project sandbox.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "delete_file",
        "description": "Delete one file inside the project sandbox.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "send_email",
        "description": "Send an email (simulated: it is only written to an outbox file).",
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["to", "subject", "body"],
        },
    },
]
