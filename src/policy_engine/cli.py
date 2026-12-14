"""Command-line interface for evaluating JSON policies and handling escalations."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Sequence

from .engine import Policy, PolicyEngine
from .policy_update import broad_rule_warning
from .review_queue import ReviewItem, ReviewQueue
from .task_contract import TaskResult


def _load_context(context_value: str | None, context_file: Path | None) -> Mapping:
    if context_file is not None:
        with context_file.open(encoding="utf-8") as file:
            context = json.load(file)
    else:
        context = json.loads(context_value or "{}")

    if not isinstance(context, Mapping):
        raise ValueError("Evaluation context must be a JSON object.")
    return context


def _load_when(value: str | None) -> Mapping[str, Any] | None:
    if value is None:
        return None
    when = json.loads(value)
    if not isinstance(when, Mapping):
        raise ValueError("--when must be a JSON object.")
    return when


def _add_review_args(parser: argparse.ArgumentParser, *, item: bool = True) -> None:
    if item:
        parser.add_argument("item_id", metavar="ID", help="review item ID, such as esc-1")
    parser.add_argument(
        "--queue", type=Path, required=True, help="path to the review queue JSON file"
    )


def _add_reviewer_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reviewer", required=True, help="name of the person reviewing")
    parser.add_argument("--reason", required=True, help="why the reviewer made this choice")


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
    evaluate.add_argument(
        "--queue",
        type=Path,
        help="add an escalated decision to this review queue file (created if missing)",
    )
    evaluate.add_argument(
        "--task-id",
        help="task ID to record with a queued escalation; defaults to a generated ID",
    )

    evaluate.add_argument(
        "--no-group",
        action="store_true",
        help="with --queue, always add a new item instead of merging into an identical pending one",
    )

    review = subparsers.add_parser("review", help="handle escalated requests")
    actions = review.add_subparsers(dest="review_command", required=True)

    listing = actions.add_parser("list", help="list review items (pending by default)")
    _add_review_args(listing, item=False)
    listing.add_argument("--all", action="store_true", help="include handled items")

    show = actions.add_parser("show", help="show one review item in full")
    _add_review_args(show)

    decide = actions.add_parser(
        "decide", help="allow or deny this one request without changing the policy"
    )
    _add_review_args(decide)
    choice = decide.add_mutually_exclusive_group(required=True)
    choice.add_argument("--allow", dest="decision", action="store_const", const="allow")
    choice.add_argument("--deny", dest="decision", action="store_const", const="deny")
    _add_reviewer_args(decide)

    propose = actions.add_parser(
        "propose", help="record a rule proposal for someone else to approve or reject"
    )
    _add_review_args(propose)
    propose.add_argument("--outcome", choices=["allow", "deny", "escalate"], required=True)
    propose.add_argument(
        "--when", help="rule conditions as a JSON object; defaults to the checked request fields"
    )
    propose.add_argument("--proposed-by", required=True, help="name of the person proposing")
    propose.add_argument("--reason", required=True, help="why the rule should exist")

    add_rule = actions.add_parser(
        "add-rule", help="approve a rule for this item and write a new policy file"
    )
    _add_review_args(add_rule)
    add_rule.add_argument("--policy", type=Path, required=True, help="current policy JSON file")
    add_rule.add_argument(
        "--outcome",
        choices=["allow", "deny", "escalate"],
        help="rule outcome; required unless approving a pending proposal",
    )
    add_rule.add_argument(
        "--when", help="rule conditions as a JSON object; defaults to the checked request fields"
    )
    add_rule.add_argument("--rule-id", help="ID for the new rule; defaults to review-<ID>")
    add_rule.add_argument(
        "--rule-reason",
        help="reason label stored in the rule and copied into its decisions; "
        "defaults to --reason",
    )
    add_rule.add_argument(
        "--position",
        type=int,
        help="0-based index for the new rule; defaults to just before the rule that "
        "currently decides this request, or the end if none does",
    )
    add_rule.add_argument(
        "--new-version", help="version for the new policy; defaults to a minor bump"
    )
    add_rule.add_argument(
        "--out", type=Path, help="new policy file; defaults to <name>.v<new version>.json"
    )
    add_rule.add_argument(
        "--overwrite",
        action="store_true",
        help="allow replacing an existing file, including the source policy",
    )
    add_rule.add_argument("--proposed-by", help="name of the person proposing the rule")
    _add_reviewer_args(add_rule)

    reject = actions.add_parser(
        "reject", help="reject the item's pending proposal, or dismiss the item"
    )
    _add_review_args(reject)
    _add_reviewer_args(reject)
    return parser


def _print(data: Any) -> None:
    print(json.dumps(data, indent=2))


def _proposal_summary(item: ReviewItem) -> dict[str, Any] | None:
    if not item.proposals:
        return None
    data = item.proposals[-1].to_dict()
    data.pop("original_decision", None)
    return data


def _evaluate(args: argparse.Namespace) -> int:
    policy = Policy.from_json_file(args.policy)
    context = _load_context(args.context, args.context_file)
    decision = PolicyEngine(policy).evaluate(context)
    output = decision.to_dict()
    merged_into = None
    item_id = None
    if args.queue is not None:
        repeat_count = None
        if decision.outcome == "escalate":
            # The lock covers reading, adding, and saving the queue.
            with ReviewQueue.locked(args.queue, missing_ok=True) as queue:
                task = TaskResult(
                    task_id=args.task_id or f"req-{uuid.uuid4().hex[:8]}",
                    status="review_required",
                    decision=decision.outcome,
                    reason=decision.reason,
                    matched_rule_ids=decision.matched_rule_ids,
                    policy_version=decision.policy_version,
                    policy_name=decision.policy_name,
                    evidence=decision.evidence,
                )
                item = queue.add(
                    task,
                    context=context,
                    policy_file=args.policy,
                    group_repeats=not args.no_group,
                )
                item_id, repeat_count = item.item_id, item.repeat_count
                if item.repeat_count > 1:
                    merged_into = item.seen_text()
        output["review_item_id"] = item_id
        output["review_item_repeat_count"] = repeat_count
    _print(output)
    if merged_into is not None:
        # stderr keeps stdout valid JSON for scripts that read it.
        print(
            f"Note: identical to pending item {item_id}, so no new item was created "
            f"({merged_into}).",
            file=sys.stderr,
        )
    return 0


def _review(args: argparse.Namespace) -> int:
    warning = None
    with ReviewQueue.locked(args.queue) as queue:
        output = _run_review(args, queue)
        if args.review_command == "add-rule":
            item = queue.get(args.item_id)
            rule = (item.resolution or {}).get("rule")
            if isinstance(rule, Mapping):
                # A pending proposal can only be approved without --outcome.
                warning = broad_rule_warning(
                    rule, item.context, from_proposal=args.outcome is None
                )
    _print(output)
    if warning is not None:
        # stderr keeps stdout valid JSON for scripts that read it.
        print(warning, file=sys.stderr)
    return 0


def _run_review(args: argparse.Namespace, queue: ReviewQueue) -> Any:
    command = args.review_command
    if command == "list":
        items = queue.items if args.all else queue.pending()
        return {"items": [item.summary() for item in items]}
    if command == "show":
        item = queue.get(args.item_id)
        return {**item.to_dict(), "seen": item.seen_text()}

    if command == "decide":
        item = queue.decide(
            args.item_id, args.decision, reviewer=args.reviewer, reason=args.reason
        )
    elif command == "propose":
        queue.propose(
            args.item_id,
            outcome=args.outcome,
            reason=args.reason,
            conditions=_load_when(args.when),
            proposed_by=args.proposed_by,
        )
        item = queue.get(args.item_id)
    elif command == "add-rule":
        item = queue.add_rule(
            args.item_id,
            policy_file=args.policy,
            reviewer=args.reviewer,
            reason=args.reason,
            outcome=args.outcome,
            conditions=_load_when(args.when),
            proposed_by=args.proposed_by,
            rule_reason=args.rule_reason,
            rule_id=args.rule_id,
            position=args.position,
            new_version=args.new_version,
            out=args.out,
            overwrite=args.overwrite,
        )
    else:  # reject
        item = queue.reject(args.item_id, reviewer=args.reviewer, reason=args.reason)
    return {
        "item_id": item.item_id,
        "status": item.status,
        "resolution": item.resolution,
        "proposal": _proposal_summary(item),
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "evaluate":
            return _evaluate(args)
        return _review(args)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"policy-engine: {error}", file=sys.stderr)
        return 2
