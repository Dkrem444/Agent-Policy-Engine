"""Build a new policy file with one added rule. Nothing here edits a policy in place."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .engine import Policy, PolicyEngine, PolicyValidationError

_VERSION_SUFFIX = re.compile(r"\.v[0-9][0-9A-Za-z.\-]*$")


def bump_version(version: str) -> str:
    """Return the next version after adding a rule.

    Adding a rule is treated as a minor change:

    - ``"3"`` becomes ``"4"``
    - ``"1.0"`` becomes ``"1.1"`` and ``"1.9"`` becomes ``"1.10"``
    - ``"1.2.3"`` becomes ``"1.3.0"``

    Any other format raises ``ValueError``; pass an explicit new version instead.
    """
    parts = version.strip().split(".")
    if not 1 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        raise ValueError(
            f"Cannot bump policy version '{version}' automatically; "
            "give the new version explicitly."
        )
    numbers = [int(part) for part in parts]
    if len(numbers) == 1:
        return str(numbers[0] + 1)
    if len(numbers) == 2:
        return f"{numbers[0]}.{numbers[1] + 1}"
    return f"{numbers[0]}.{numbers[1] + 1}.0"


def default_output_path(policy_path: str | Path, new_version: str) -> Path:
    """Return ``<name>.v<new_version>.json`` next to the source policy.

    A version suffix already in the name is replaced, so
    ``policy.v1.1.json`` becomes ``policy.v1.2.json``, not ``policy.v1.1.v1.2.json``.
    """
    source = Path(policy_path)
    stem = _VERSION_SUFFIX.sub("", source.stem)
    return source.with_name(f"{stem}.v{new_version}.json")


def read_policy_file(path: str | Path) -> tuple[dict[str, Any], Policy]:
    """Return the raw policy JSON and the validated policy."""
    with Path(path).open(encoding="utf-8") as file:
        raw = json.load(file)
    policy = Policy.from_mapping(raw)
    return dict(raw), policy


def default_position(policy: Policy, context: Mapping[str, Any] | None, matched_rule_ids: tuple[str, ...] = ()) -> int:
    """Choose where a new rule goes so that it decides this request.

    Rules are first-match, so the new rule goes directly before the rule that
    decides the request under the current policy. Rules above it did not match
    the request and keep their priority. If no rule matches, the new rule is
    appended, so every existing rule keeps its priority over it.
    """
    rule_ids = [rule.rule_id for rule in policy.rules]
    if context is not None:
        current = PolicyEngine(policy).evaluate(context)
        if current.matched_rule_ids:
            return rule_ids.index(current.matched_rule_ids[0])
        return len(rule_ids)
    # Without the original request, fall back to the rule that matched it then.
    for rule_id in matched_rule_ids:
        if rule_id in rule_ids:
            return rule_ids.index(rule_id)
    return len(rule_ids)


def build_policy_with_rule(
    raw_policy: Mapping[str, Any],
    rule: Mapping[str, Any],
    *,
    position: int,
    new_version: str,
) -> tuple[dict[str, Any], Policy]:
    """Return a new raw policy and its validated form, with ``rule`` inserted."""
    rules = list(raw_policy.get("rules", []))
    if not isinstance(position, int) or isinstance(position, bool) or not 0 <= position <= len(rules):
        raise ValueError(f"Position must be a whole number from 0 to {len(rules)}.")
    existing_ids = {r.get("id") for r in rules if isinstance(r, Mapping)}
    if rule.get("id") in existing_ids:
        raise ValueError(f"Rule ID '{rule.get('id')}' already exists in the policy.")
    if not isinstance(new_version, str) or not new_version.strip():
        raise ValueError("New policy version must be a non-empty string.")
    if new_version.strip() == str(raw_policy.get("version", "")).strip():
        raise ValueError("New policy version must differ from the current version.")
    rules.insert(position, dict(rule))
    updated = dict(raw_policy)
    updated["version"] = new_version.strip()
    updated["rules"] = rules
    # The loader's checks, including the empty-'when' guard, apply to the result.
    try:
        policy = Policy.from_mapping(updated)
    except PolicyValidationError as error:
        raise PolicyValidationError(f"The updated policy is invalid: {error}") from None
    return updated, policy


def request_fields(context: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten a request into ``{dot.path: value}`` for every leaf value.

    Nested objects are followed; lists, scalars, and empty objects are leaves.
    """
    fields: dict[str, Any] = {}
    for key, value in context.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping) and value:
            fields.update(request_fields(value, path))
        else:
            fields[path] = value
    return fields


def unchecked_request_fields(
    conditions: Mapping[str, Any], context: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Return the request's fields that a rule's ``when`` does not check.

    A field counts as checked when a condition names it, or names an object
    that contains it (a condition on ``args`` checks ``args.path`` too).
    """
    if not isinstance(context, Mapping):
        return {}
    checked = [str(path) for path in conditions]
    return {
        path: value
        for path, value in request_fields(context).items()
        if not any(path == c or path.startswith(c + ".") for c in checked)
    }


def is_broad_rule(conditions: Mapping[str, Any], context: Mapping[str, Any] | None) -> bool:
    """Return whether a rule leaves out some field of the request it came from.

    A rule is **broad** when the queued request has at least one field that the
    rule's conditions do not check. Such a rule also matches other requests that
    differ only in those unchecked fields. If the original request was not
    stored with the item, this returns ``False``, because there is nothing to
    compare against.
    """
    return bool(unchecked_request_fields(conditions, context))


def _show(path: str, value: Any) -> str:
    return f"{path} == {json.dumps(value)}"


def _shell_quote(text: str) -> str:
    if "'" not in text:
        return f"'{text}'"
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def broad_rule_warning(
    rule: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    *,
    from_proposal: bool = False,
) -> str | None:
    """Return a plain-English warning if ``rule`` is broad, otherwise ``None``.

    ``rule`` is the rule as written to the new policy (``id``, ``outcome``,
    ``when``). ``from_proposal`` is true when the rule came from a pending
    proposal, which ``add-rule`` approves as recorded and cannot narrow with
    ``--when``.
    """
    conditions = rule.get("when", {})
    unchecked = unchecked_request_fields(conditions, context)
    if not unchecked:
        return None
    outcome = rule.get("outcome", "decide")
    where = " and ".join(_show(path, value) for path, value in conditions.items())
    skipped = " and ".join(_show(path, value) for path, value in unchecked.items())
    narrower = dict(conditions)
    narrower.update(unchecked)
    example = _shell_quote(json.dumps(narrower))
    lines = [
        f"Warning: this rule will {outcome} every request where {where}.",
        "  Conditions: " + json.dumps(dict(conditions)),
        f"  This request also has {skipped}, which the rule does not check,",
        "  so other requests that differ only there can match this rule too.",
    ]
    if from_proposal:
        lines.append(
            "  This rule came from a pending proposal, which add-rule approves as recorded."
        )
        lines.append(
            "  To narrow it, reject the proposal with `review reject` and add a narrower"
        )
        lines.append(f"  rule with --when, for example: --when {example}")
    else:
        lines.append(f"  To narrow it, add --when, for example: --when {example}")
    lines.append("  The rule was written anyway; this is only a warning.")
    return "\n".join(lines)
