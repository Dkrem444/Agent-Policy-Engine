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
