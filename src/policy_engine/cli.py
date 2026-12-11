"""Command-line interface for evaluating JSON policies."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Sequence

from .engine import Policy, PolicyEngine


def _load_context(context_value: str | None, context_file: Path | None) -> Mapping:
    if context_file is not None:
        with context_file.open(encoding="utf-8") as file:
            context = json.load(file)
    else:
        context = json.loads(context_value or "{}")

    if not isinstance(context, Mapping):
        raise ValueError("Evaluation context must be a JSON object.")
    return context


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="policy-engine",
        description="Evaluate a JSON context against an ordered JSON policy.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    evaluate = subparsers.add_parser("evaluate", help="evaluate a policy")
    evaluate.add_argument("policy", type=Path, help="path to the policy JSON file")
    context_source = evaluate.add_mutually_exclusive_group()
    context_source.add_argument(
        "--context",
        help="context as a JSON object; defaults to an empty object",
    )
    context_source.add_argument(
        "--context-file",
        type=Path,
        help="path to a JSON file containing the context object",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        policy = Policy.from_json_file(args.policy)
        context = _load_context(args.context, args.context_file)
        decision = PolicyEngine(policy).evaluate(context)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"policy-engine: {error}", file=sys.stderr)
        return 2

    print(json.dumps(decision.to_dict(), indent=2))
    return 0
