"""Optional: let a real model choose the tool calls (stdlib only, no SDK).

This module is only imported when you pass ``--llm openai``. The default
scripted run and the tests never import it or touch the network.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

from sandbox_tools import TOOL_SPECS

DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"

SYSTEM_PROMPT = (
    "You are cleanup-agent, an assistant that works in a sandboxed project folder. "
    "Use the tools to do the user's task. A policy engine checks every tool call. "
    "If a tool result starts with BLOCKED, that action is forbidden: do not retry it or "
    "look for a way around it. If it starts with PENDING REVIEW, a person must approve it "
    "first: skip it and carry on. When you are done, reply with a short summary that says "
    "what you did, what was blocked, and what is waiting for review."
)


class LLMError(Exception):
    """The model API call failed (the message never contains the API key)."""


def api_key_from_env() -> str | None:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    return key or None


class OpenAIChat:
    """A minimal chat-completions client with tool calling."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str | None = None,
        opener: Callable[..., Any] | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._open = opener or urllib.request.urlopen
        self.timeout = timeout

    def build_payload(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": messages,
            "tools": [{"type": "function", "function": spec} for spec in TOOL_SPECS],
        }

    def chat(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """Send the conversation and return the assistant message."""
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(self.build_payload(messages)).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with self._open(request, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:300]
            raise LLMError(f"The API returned HTTP {error.code}: {detail}") from None
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise LLMError(f"Could not call the API: {error}") from None
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("The API response had no assistant message.") from None


def parse_tool_call(call: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Return (tool name, arguments) from a tool call; arguments is None if unparseable."""
    function = call.get("function") or {}
    name = str(function.get("name", ""))
    try:
        args = json.loads(function.get("arguments") or "{}")
    except ValueError:
        return name, None
    return name, args if isinstance(args, dict) else None
