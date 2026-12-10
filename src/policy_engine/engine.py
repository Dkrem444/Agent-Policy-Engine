"""Three-state policy engine: allow, deny or escalate, always with evidence.

Design summary (see DESIGN_NOTES.md for the long version):

* A :class:`Policy` is an immutable, versioned table of :class:`Rule` objects.
* :meth:`PolicyEngine.evaluate` checks *every* rule (no short-circuit), records
  an evaluation trace, then resolves conflicts deterministically:
  ``deny`` beats ``escalate`` beats ``allow``.
* If no rule matches, the decision is ``escalate``. There is never a silent allow.
* Policies never change in place. New rules produce a *new* ``Policy`` with
  ``version + 1`` (see :meth:`Policy.with_rule`).
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

ALLOW = "allow"
DENY = "deny"
ESCALATE = "escalate"

#: The only three outcomes the engine can produce.
DECISIONS = (ALLOW, DENY, ESCALATE)

#: Conflict resolution order, strongest first.
CONFLICT_ORDER = (DENY, ESCALATE, ALLOW)
CONFLICT_RESOLUTION = "deny > escalate > allow"

_RULE_KEYS = {"id", "description", "effect", "match"}
_POLICY_KEYS = {"version", "name", "description", "rules"}
_MATCH_KEYS = {"requester", "action_type", "action_parameters", "context"}
_OPERATORS = {
    "eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte",
    "contains", "startswith", "endswith", "glob", "exists",
}
_RULE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_MISSING = object()


class PolicyEngineError(Exception):
    """Base class for all errors raised by this package."""


class PolicyValidationError(PolicyEngineError, ValueError):
    """The policy document is malformed."""


class RequestValidationError(PolicyEngineError, ValueError):
    """The request / task contract is malformed."""


# --------------------------------------------------------------------------
# Evidence
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class TraceEntry:
    """One rule checked during evaluation and whether it matched."""

    rule_id: str
    effect: str
    matched: bool
    details: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "effect": self.effect,
            "matched": self.matched,
            "details": list(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TraceEntry":
        return cls(
            rule_id=data["rule_id"],
            effect=data["effect"],
            matched=bool(data["matched"]),
            details=tuple(data.get("details", ())),
        )


@dataclass(frozen=True)
class Evidence:
    """Everything needed to audit a decision."""

    policy_version: int
    matched_rule_ids: tuple[str, ...]
    deciding_rule_ids: tuple[str, ...]
    trace: tuple[TraceEntry, ...]
    default_applied: bool = False
    conflict: bool = False
    conflict_resolution: str = CONFLICT_RESOLUTION
    policy_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "policy_name": self.policy_name,
            "matched_rule_ids": list(self.matched_rule_ids),
            "deciding_rule_ids": list(self.deciding_rule_ids),
            "default_applied": self.default_applied,
            "conflict": self.conflict,
            "conflict_resolution": self.conflict_resolution,
            "trace": [t.to_dict() for t in self.trace],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Evidence":
        return cls(
            policy_version=data["policy_version"],
            matched_rule_ids=tuple(data.get("matched_rule_ids", ())),
            deciding_rule_ids=tuple(data.get("deciding_rule_ids", ())),
            trace=tuple(TraceEntry.from_dict(t) for t in data.get("trace", ())),
            default_applied=bool(data.get("default_applied", False)),
            conflict=bool(data.get("conflict", False)),
            conflict_resolution=data.get("conflict_resolution", CONFLICT_RESOLUTION),
            policy_name=data.get("policy_name"),
        )


@dataclass(frozen=True)
class Decision:
    """The engine's answer: one of allow / deny / escalate, plus evidence."""

    decision: str
    reason: str
    evidence: Evidence

    def __post_init__(self) -> None:
        if self.decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}, got {self.decision!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "evidence": self.evidence.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Decision":
        return cls(
            decision=data["decision"],
            reason=data["reason"],
            evidence=Evidence.from_dict(data["evidence"]),
        )


# --------------------------------------------------------------------------
# Policy and rules
# --------------------------------------------------------------------------

def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_pattern(value: Any, where: str) -> None:
    ok = isinstance(value, str) and value != ""
    if isinstance(value, list):
        ok = len(value) > 0 and all(isinstance(v, str) and v != "" for v in value)
    if not ok:
        raise PolicyValidationError(
            f"{where} must be a non-empty string (glob) or a non-empty list of strings"
        )


def _validate_condition(cond: Any, where: str) -> None:
    if isinstance(cond, dict):
        if not cond:
            raise PolicyValidationError(f"{where}: operator object must not be empty")
        for op, operand in cond.items():
            if op not in _OPERATORS:
                raise PolicyValidationError(
                    f"{where}: unknown operator {op!r} (allowed: {sorted(_OPERATORS)})"
                )
            if op in ("in", "not_in") and not isinstance(operand, list):
                raise PolicyValidationError(f"{where}: {op!r} needs a list")
            if op in ("gt", "gte", "lt", "lte") and not _is_number(operand):
                raise PolicyValidationError(f"{where}: {op!r} needs a number")
            if op in ("startswith", "endswith", "glob") and not isinstance(operand, str):
                raise PolicyValidationError(f"{where}: {op!r} needs a string")
            if op == "exists" and not isinstance(operand, bool):
                raise PolicyValidationError(f"{where}: 'exists' needs a boolean")
    elif isinstance(cond, list):
        raise PolicyValidationError(
            f"{where}: use {{\"in\": [...]}} instead of a bare list"
        )


def _validate_match(match: Any, where: str) -> None:
    if not isinstance(match, dict):
        raise PolicyValidationError(f"{where} must be an object")
    unknown = set(match) - _MATCH_KEYS
    if unknown:
        raise PolicyValidationError(
            f"{where} has unknown keys {sorted(unknown)} (allowed: {sorted(_MATCH_KEYS)})"
        )
    for key in ("requester", "action_type"):
        if key in match:
            _validate_pattern(match[key], f"{where}.{key}")
    for key in ("action_parameters", "context"):
        if key in match:
            section = match[key]
            if not isinstance(section, dict):
                raise PolicyValidationError(f"{where}.{key} must be an object")
            for path, cond in section.items():
                if not isinstance(path, str) or not path:
                    raise PolicyValidationError(f"{where}.{key} has an invalid key {path!r}")
                _validate_condition(cond, f"{where}.{key}[{path!r}]")


@dataclass(frozen=True)
class Rule:
    """A single policy rule: if ``match`` fits the request, ``effect`` applies."""

    id: str
    effect: str
    match: Mapping[str, Any] = field(default_factory=dict)
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _RULE_ID_RE.match(self.id):
            raise PolicyValidationError(
                f"rule id {self.id!r} must match {_RULE_ID_RE.pattern}"
            )
        if self.effect not in DECISIONS:
            raise PolicyValidationError(
                f"rule {self.id!r}: effect must be one of {DECISIONS}, got {self.effect!r}"
            )
        if not isinstance(self.description, str):
            raise PolicyValidationError(f"rule {self.id!r}: description must be a string")
        _validate_match(self.match, f"rule {self.id!r} match")

    @classmethod
    def from_dict(cls, data: Any) -> "Rule":
        if not isinstance(data, Mapping):
            raise PolicyValidationError("each rule must be an object")
        unknown = set(data) - _RULE_KEYS
        if unknown:
            raise PolicyValidationError(
                f"rule has unknown keys {sorted(unknown)} (allowed: {sorted(_RULE_KEYS)})"
            )
        for required in ("id", "effect"):
            if required not in data:
                raise PolicyValidationError(f"rule is missing required key {required!r}")
        return cls(
            id=data["id"],
            effect=data["effect"],
            match=data.get("match", {}),
            description=data.get("description", ""),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "effect": self.effect}
        if self.description:
            out["description"] = self.description
        out["match"] = json.loads(json.dumps(self.match))
        return out


@dataclass(frozen=True)
class Policy:
    """An immutable, versioned rule table."""

    version: int
    rules: tuple[Rule, ...] = ()
    name: str | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise PolicyValidationError("policy version must be an integer >= 1")
        seen: set[str] = set()
        for rule in self.rules:
            if not isinstance(rule, Rule):
                raise PolicyValidationError("policy rules must be Rule instances")
            if rule.id in seen:
                raise PolicyValidationError(f"duplicate rule id {rule.id!r}")
            seen.add(rule.id)

    # -- construction -----------------------------------------------------
    @classmethod
    def from_dict(cls, data: Any) -> "Policy":
        if not isinstance(data, Mapping):
            raise PolicyValidationError("policy must be a JSON object")
        unknown = set(data) - _POLICY_KEYS
        if unknown:
            raise PolicyValidationError(
                f"policy has unknown keys {sorted(unknown)} (allowed: {sorted(_POLICY_KEYS)})"
            )
        if "version" not in data:
            raise PolicyValidationError("policy is missing required key 'version'")
        rules = data.get("rules", [])
        if not isinstance(rules, list):
            raise PolicyValidationError("policy 'rules' must be a list")
        name = data.get("name")
        if name is not None and not isinstance(name, str):
            raise PolicyValidationError("policy 'name' must be a string")
        description = data.get("description", "")
        if not isinstance(description, str):
            raise PolicyValidationError("policy 'description' must be a string")
        return cls(
            version=data["version"],
            rules=tuple(Rule.from_dict(r) for r in rules),
            name=name,
            description=description,
        )

    @classmethod
    def from_json(cls, text: str) -> "Policy":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise PolicyValidationError(f"policy is not valid JSON: {exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise PolicyValidationError(f"cannot read policy file {path}: {exc}") from exc
        return cls.from_json(text)

    # -- serialisation ----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"version": self.version}
        if self.name is not None:
            out["name"] = self.name
        if self.description:
            out["description"] = self.description
        out["rules"] = [r.to_dict() for r in self.rules]
        return out

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    # -- versioning -------------------------------------------------------
    def get_rule(self, rule_id: str) -> Rule | None:
        for rule in self.rules:
            if rule.id == rule_id:
                return rule
        return None

    def with_rule(self, rule: Rule) -> "Policy":
        """Return a NEW policy (version + 1) with ``rule`` appended.

        ``self`` is never modified. Raises on a duplicate rule id.
        """
        if self.get_rule(rule.id) is not None:
            raise PolicyValidationError(f"rule id {rule.id!r} already exists in policy")
        return Policy(
            version=self.version + 1,
            rules=self.rules + (rule,),
            name=self.name,
            description=self.description,
        )


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

def _lookup(section: Mapping[str, Any], path: str) -> Any:
    """Resolve ``path`` in ``section``. An exact key wins over dotted traversal."""
    if path in section:
        return section[path]
    current: Any = section
    for part in path.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return _MISSING
    return current


def _match_pattern(spec: Any, value: str) -> bool:
    patterns = [spec] if isinstance(spec, str) else spec
    return any(fnmatch.fnmatchcase(value, p) for p in patterns)


def _equal(a: Any, b: Any) -> bool:
    """Equality that never treats ``True`` as ``1``."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _check_operator(op: str, operand: Any, value: Any) -> bool:
    if op == "exists":
        return (value is not _MISSING) == operand
    if value is _MISSING:
        return False  # a missing value never satisfies any other operator
    if op == "eq":
        return _equal(value, operand)
    if op == "ne":
        return not _check_operator("eq", operand, value)
    if op == "in":
        return any(_check_operator("eq", item, value) for item in operand)
    if op == "not_in":
        return not _check_operator("in", operand, value)
    if op in ("gt", "gte", "lt", "lte"):
        if not _is_number(value):
            return False
        return {
            "gt": value > operand,
            "gte": value >= operand,
            "lt": value < operand,
            "lte": value <= operand,
        }[op]
    if op == "contains":
        if isinstance(value, str):
            return isinstance(operand, str) and operand in value
        if isinstance(value, list):
            return any(_check_operator("eq", operand, item) for item in value)
        return False
    if op == "startswith":
        return isinstance(value, str) and value.startswith(operand)
    if op == "endswith":
        return isinstance(value, str) and value.endswith(operand)
    if op == "glob":
        return isinstance(value, str) and fnmatch.fnmatchcase(value, operand)
    raise AssertionError(f"unhandled operator {op}")  # pragma: no cover


def _check_condition(cond: Any, value: Any) -> bool:
    if isinstance(cond, dict):
        return all(_check_operator(op, operand, value) for op, operand in cond.items())
    return _check_operator("eq", cond, value)


def _describe(value: Any) -> str:
    return "<missing>" if value is _MISSING else json.dumps(value, sort_keys=True)


def _evaluate_rule(rule: Rule, request: Mapping[str, Any]) -> TraceEntry:
    """Check one rule. All match clauses must hold (logical AND)."""
    details: list[str] = []
    matched = True
    match = rule.match
    if not match:
        details.append("empty match: applies to every request")
    for key in ("requester", "action_type"):
        if key in match:
            ok = _match_pattern(match[key], request[key])
            matched = matched and ok
            details.append(
                f"{key} {request[key]!r} {'matches' if ok else 'does not match'} {match[key]!r}"
            )
    for key in ("action_parameters", "context"):
        if key in match:
            for path, cond in match[key].items():
                value = _lookup(request[key], path)
                ok = _check_condition(cond, value)
                matched = matched and ok
                details.append(
                    f"{key}.{path} = {_describe(value)} "
                    f"{'satisfies' if ok else 'does not satisfy'} {json.dumps(cond, sort_keys=True)}"
                )
    return TraceEntry(rule.id, rule.effect, matched, tuple(details))


# --------------------------------------------------------------------------
# Request normalisation
# --------------------------------------------------------------------------

def normalize_request(request: Any) -> dict[str, Any]:
    """Validate a request and return a plain dict with all four fields set.

    Accepts a mapping, or any object with a ``to_request()`` method
    (such as :class:`policy_engine.TaskContract`).
    """
    if hasattr(request, "to_request") and callable(request.to_request):
        request = request.to_request()
    if not isinstance(request, Mapping):
        raise RequestValidationError("request must be an object")
    for key in ("requester", "action_type"):
        value = request.get(key)
        if not isinstance(value, str) or not value.strip():
            raise RequestValidationError(f"request {key!r} must be a non-empty string")
    params = request.get("action_parameters", {})
    context = request.get("context", {})
    if not isinstance(params, Mapping):
        raise RequestValidationError("request 'action_parameters' must be an object")
    if not isinstance(context, Mapping):
        raise RequestValidationError("request 'context' must be an object")
    return {
        "requester": request["requester"],
        "action_type": request["action_type"],
        "action_parameters": dict(params),
        "context": dict(context),
    }


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

class PolicyEngine:
    """Evaluates requests against a single, immutable :class:`Policy`.

    To use a new policy version, build a new engine: ``PolicyEngine(new_policy)``.
    """

    def __init__(self, policy: Policy) -> None:
        if not isinstance(policy, Policy):
            raise TypeError("PolicyEngine needs a Policy instance")
        self._policy = policy

    @classmethod
    def from_file(cls, path: str | Path) -> "PolicyEngine":
        return cls(Policy.load(path))

    @property
    def policy(self) -> Policy:
        return self._policy

    @property
    def version(self) -> int:
        return self._policy.version

    def evaluate(self, request: Any) -> Decision:
        req = normalize_request(request)
        trace = tuple(_evaluate_rule(rule, req) for rule in self._policy.rules)
        matched = [t for t in trace if t.matched]
        matched_ids = tuple(t.rule_id for t in matched)

        if not matched:
            evidence = Evidence(
                policy_version=self._policy.version,
                policy_name=self._policy.name,
                matched_rule_ids=(),
                deciding_rule_ids=(),
                trace=trace,
                default_applied=True,
            )
            return Decision(
                ESCALATE,
                "No rule matched this request; escalating for human review (default).",
                evidence,
            )

        effects = {t.effect for t in matched}
        winner = next(e for e in CONFLICT_ORDER if e in effects)
        deciding = tuple(t.rule_id for t in matched if t.effect == winner)
        conflict = len(effects) > 1
        verb = {ALLOW: "Allowed", DENY: "Denied", ESCALATE: "Escalated"}[winner]
        reason = f"{verb} by rule(s) {', '.join(deciding)}"
        descriptions = [
            r.description for r in self._policy.rules if r.id in deciding and r.description
        ]
        if descriptions:
            reason += ": " + "; ".join(descriptions)
        if conflict:
            reason += f" (conflict resolved: {CONFLICT_RESOLUTION})"
        evidence = Evidence(
            policy_version=self._policy.version,
            policy_name=self._policy.name,
            matched_rule_ids=matched_ids,
            deciding_rule_ids=deciding,
            trace=trace,
            default_applied=False,
            conflict=conflict,
        )
        return Decision(winner, reason, evidence)
