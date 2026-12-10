"""Command line interface.

    policy-engine evaluate --policy policy.json --request request.json [--exit-code]
    policy-engine validate --policy policy.json

``--request -`` reads the request from stdin. Output is JSON on stdout.
Errors go to stderr with exit status 1.
With ``--exit-code``: allow -> 0, deny -> 2, escalate -> 3.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from . import __version__
from .engine import ALLOW, DENY, PolicyEngine, PolicyEngineError, Policy
from .task_contract import TaskContract, evaluate_contract

EXIT_CODES = {ALLOW: 0, DENY: 2}
ESCALATE_EXIT = 3


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="policy-engine",
        description="Evaluate agent requests against a three-state (allow/deny/escalate) policy.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    ev = sub.add_parser("evaluate", help="evaluate a request JSON against a policy JSON")
    ev.add_argument("--policy", required=True, help="path to the policy JSON file")
    ev.add_argument("--request", required=True, help="path to the request / task contract JSON, or - for stdin")
    ev.add_argument("--exit-code", action="store_true",
                    help="exit 0 for allow, 2 for deny, 3 for escalate")
    ev.add_argument("--compact", action="store_true", help="print compact JSON")

    val = sub.add_parser("validate", help="validate a policy JSON file")
    val.add_argument("--policy", required=True, help="path to the policy JSON file")
    return parser


def _read_request(path: str) -> TaskContract:
    try:
        text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    except OSError as exc:
        raise PolicyEngineError(f"cannot read request file {path}: {exc}") from exc
    return TaskContract.from_json(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits; turn it into a return code
        return int(exc.code) if isinstance(exc.code, int) else 1

    try:
        if args.command == "validate":
            policy = Policy.load(args.policy)
            print(json.dumps({
                "valid": True,
                "version": policy.version,
                "name": policy.name,
                "rule_count": len(policy.rules),
            }))
            return 0

        engine = PolicyEngine.from_file(args.policy)
        contract = _read_request(args.request)
        result = evaluate_contract(engine, contract)
        print(result.to_json(indent=None if args.compact else 2))
        if args.exit_code:
            return EXIT_CODES.get(result.decision, ESCALATE_EXIT)
        return 0
    except PolicyEngineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
