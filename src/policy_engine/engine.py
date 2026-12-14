"""Simple, versioned policy evaluation with explainable decisions."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Outcome = Literal["allow", "deny", "escalate"]
_OUTCOMES = {"allow", "deny", "escalate"}


class PolicyValidationError(ValueError):
    """Raised when policy data does not follow the supported format."""


def _read_outcome(value: Any, location: str) -> Outcome:
    if not isinstance(value, str) or value not in _OUTCOMES:
        raise PolicyValidationError(
            f"{location} must be 'allow', 'deny', or 'escalate'."
        )
    return value


def _read_field(context: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    """Read a dot-separated field path, preserving whether it was present."""
    current: Any = context
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None
        current = current[part]
    return True, current


@dataclass(frozen=True)
class Rule:
    """One ordered rule with exact-value conditions."""

    rule_id: str
    outcome: Outcome
    conditions: Mapping[str, Any]
    reason: str

    def __post_init__(self) -> None:
        # Keep the three-outcome contract even when callers build rules directly.
        _read_outcome(self.outcome, f"Rule '{self.rule_id}' 'outcome'")
        # A rule with no conditions would match every request, so it is rejected.
        if not self.conditions:
            raise PolicyValidationError(
                f"Rule '{self.rule_id}' 'when' must contain at least one condition; "
                "an empty 'when' would match every request."
            )

    def evaluate(self, context: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Return whether this rule matches and evidence for every condition."""
        condition_evidence = []
        matched = True

        for path, expected in self.conditions.items():
            present, actual = _read_field(context, path)
            condition_matches = present and actual == expected
            condition_evidence.append(
                {
                    "path": path,
                    "expected": expected,
                    "present": present,
                    "actual": actual,
                    "matched": condition_matches,
                }
            )
            matched = matched and condition_matches

        return matched, {
            "rule_id": self.rule_id,
            "matched": matched,
            "conditions": condition_evidence,
        }

    def matches(self, context: Mapping[str, Any]) -> bool:
        """Check this rule without returning its evidence."""
        return self.evaluate(context)[0]


@dataclass(frozen=True)
class Policy:
    """A validated, versioned policy with ordered rules."""

    name: str
    version: str
    rules: tuple[Rule, ...]

    def __post_init__(self) -> None:
        # Decisions must always carry a real policy version.
        if not isinstance(self.version, str) or not self.version.strip():
            raise PolicyValidationError("Policy 'version' must be a non-empty string.")

    @classmethod
    def from_mapping(cls, data: Any) -> Policy:
        if not isinstance(data, Mapping):
            raise PolicyValidationError("Policy must be a JSON object.")

        unknown = set(data) - {"name", "version", "rules"}
        if unknown:
            fields = ", ".join(sorted(map(str, unknown)))
            raise PolicyValidationError(f"Unknown policy field(s): {fields}.")

        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PolicyValidationError("Policy 'name' must be a non-empty string.")

        version = data.get("version")
        if not isinstance(version, str) or not version.strip():
            raise PolicyValidationError("Policy 'version' must be a non-empty string.")

        raw_rules = data.get("rules")
        if not isinstance(raw_rules, list):
            raise PolicyValidationError("Policy 'rules' must be a list.")

        rules: list[Rule] = []
        seen_ids: set[str] = set()
        for index, raw_rule in enumerate(raw_rules):
            location = f"Rule at index {index}"
            if not isinstance(raw_rule, Mapping):
                raise PolicyValidationError(f"{location} must be a JSON object.")

            unknown_fields = set(raw_rule) - {"id", "outcome", "reason", "when"}
            if unknown_fields:
                fields = ", ".join(sorted(map(str, unknown_fields)))
                raise PolicyValidationError(f"{location} has unknown field(s): {fields}.")

            rule_id = raw_rule.get("id")
            if not isinstance(rule_id, str) or not rule_id.strip():
                raise PolicyValidationError(f"{location} 'id' must be a non-empty string.")
            if rule_id in seen_ids:
                raise PolicyValidationError(f"Rule ID '{rule_id}' is duplicated.")
            seen_ids.add(rule_id)

            outcome = _read_outcome(raw_rule.get("outcome"), f"{location} 'outcome'")
            reason = raw_rule.get("reason", f"matched_rule:{rule_id}")
            if not isinstance(reason, str) or not reason.strip():
                raise PolicyValidationError(
                    f"{location} 'reason' must be a non-empty string."
                )

            conditions = raw_rule.get("when")
            if not isinstance(conditions, Mapping):
                raise PolicyValidationError(
                    f"{location} 'when' is required and must be a JSON object."
                )
            if not conditions:
                raise PolicyValidationError(
                    f"{location} 'when' must contain at least one condition; "
                    "an empty 'when' would match every request."
                )
            for path in conditions:
                if (
                    not isinstance(path, str)
                    or not path.strip()
                    or any(not part for part in path.split("."))
                ):
                    raise PolicyValidationError(
                        f"{location} condition keys must be non-empty dot-separated paths."
                    )

            rules.append(
                Rule(rule_id, outcome, dict(conditions), reason.strip())
            )

        return cls(name.strip(), version.strip(), tuple(rules))

    @classmethod
    def from_json_file(cls, path: str | Path) -> Policy:
        """Load and validate a policy from a UTF-8 JSON file."""
        with Path(path).open(encoding="utf-8") as file:
            return cls.from_mapping(json.load(file))


@dataclass(frozen=True)
class Decision:
    """A policy outcome, reason, matched rule IDs, version, and evidence."""

    outcome: Outcome
    reason: str
    matched_rule_ids: tuple[str, ...]
    policy_version: str
    evidence: Mapping[str, Any]
    policy_name: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready representation with a stable field shape."""
        return {
            "outcome": self.outcome,
            "reason": self.reason,
            "matched_rule_ids": list(self.matched_rule_ids),
            "policy_version": self.policy_version,
            "policy": self.policy_name,
            "evidence": dict(self.evidence),
        }


class PolicyEngine:
    """Evaluate rules in order; the first matching rule determines the outcome."""

    def __init__(self, policy: Policy) -> None:
        self.policy = policy

    def evaluate(self, context: Mapping[str, Any]) -> Decision:
        if not isinstance(context, Mapping):
            raise TypeError("Evaluation context must be a JSON object.")

        # Keep evidence for each checked rule so decisions can be audited.
        evaluated_rules = []
        for rule in self.policy.rules:
            matched, rule_evidence = rule.evaluate(context)
            evaluated_rules.append(rule_evidence)
            if matched:
                return Decision(
                    outcome=rule.outcome,
                    reason=rule.reason,
                    matched_rule_ids=(rule.rule_id,),
                    policy_version=self.policy.version,
                    evidence={"evaluated_rules": evaluated_rules},
                    policy_name=self.policy.name,
                )

        # Unmatched requests are never implicitly allowed or denied.
        return Decision(
            outcome="escalate",
            reason="no_matching_rule",
            matched_rule_ids=(),
            policy_version=self.policy.version,
            evidence={"evaluated_rules": evaluated_rules},
            policy_name=self.policy.name,
        )
