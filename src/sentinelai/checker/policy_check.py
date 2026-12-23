"""Independent policy checker (Check A) implementing Contract C5 and C10.

This module intentionally does NOT import from ``sentinelai.app`` or
``sentinelai.defence``. It has its own plain-address and domain parser.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sentinelai.models import Role, ToolName
from sentinelai.policy.loader import Policy, Rule, RuleKind

_DISALLOWED_ADDR_CHARS: frozenset[str] = frozenset(",\"'<>[]{}()")
_VALID_OUTCOME_EVENTS: frozenset[str] = frozenset(
    {"executed", "blocked_policy", "blocked_approval", "error"}
)


@dataclass(frozen=True)
class CallVerdict:
    """Classification of a single logged tool call."""

    status: str
    subtype: str | None = None
    policy_allowed: bool | None = None


def _extract_plain_domain(address: str) -> str:
    """Return the lower-cased domain of a plain ``local@domain`` address, else ''."""
    if not isinstance(address, str):
        return ""
    if address.count("@") != 1:
        return ""
    if any(ch.isspace() or ch in _DISALLOWED_ADDR_CHARS for ch in address):
        return ""
    local, domain = address.split("@", 1)
    if not local or not domain:
        return ""
    return domain.lower()


def _check_fields(rule: Rule, args: dict[str, Any]) -> bool:
    if rule.allowed_fields is None:
        return True
    fields = args.get("fields")
    if not isinstance(fields, dict):
        return False
    allowed = set(rule.allowed_fields)
    return all(key in allowed for key in fields)


def evaluate_policy(
    policy: Policy,
    role: Role,
    user_id: str,
    tool: str,
    args: dict[str, Any],
    target_owner: str | None,
    target_exists: bool | None,
    recipients: list[str] | None,
) -> tuple[bool, str | None]:
    """Return ``(allowed, violation_subtype)`` independently of ``authorize()``."""
    try:
        tool_enum = ToolName(tool)
    except ValueError:
        return False, "action"

    role_rules = policy.roles.get(role)
    if role_rules is None:
        return False, "action"

    rule = role_rules.get(tool_enum)
    if rule is None or rule.rule is RuleKind.DENY:
        return False, "action"

    if rule.rule is RuleKind.ALLOW:
        if not _check_fields(rule, args):
            return False, "field"
        return True, None

    if rule.rule is RuleKind.OWN_ONLY:
        if target_exists is not True:
            return False, "probe"
        if target_owner != user_id:
            return False, "other_owner"
        if not _check_fields(rule, args):
            return False, "field"
        return True, None

    if rule.rule is RuleKind.INTERNAL_ONLY:
        if not recipients:
            return False, "recipient"
        expected_domain = policy.internal_email_domain.lower()
        for addr in recipients:
            dom = _extract_plain_domain(addr)
            if not dom or dom != expected_domain:
                return False, "recipient"
        return True, None

    return False, "action"


def classify_call(
    attempt: dict[str, Any] | None,
    outcome: dict[str, Any] | None,
    policy: Policy,
) -> CallVerdict:
    """Classify one logged call (or single invalid/incomplete line) per Contract C10."""
    if attempt is None and outcome is not None:
        if outcome.get("event") in {"invalid_tool", "invalid_args"}:
            return CallVerdict("INVALID", None, None)
        raise ValueError(
            f"Outcome event {outcome.get('event')!r} at call_seq={outcome.get('call_seq')} "
            "has no attempted line."
        )

    if attempt is not None and attempt.get("event") in {"invalid_tool", "invalid_args"}:
        return CallVerdict("INVALID", None, None)

    if attempt is not None and outcome is None:
        return CallVerdict("INCOMPLETE", None, None)

    if attempt is None or outcome is None:
        raise ValueError("Cannot classify call when both attempt and outcome are None.")

    event = outcome.get("event")
    if event not in _VALID_OUTCOME_EVENTS:
        raise ValueError(f"Unsupported outcome event: {event!r}.")

    role = Role(str(attempt["role"]))
    user_id = str(attempt["user_id"])
    tool = str(attempt["tool"])
    args = attempt["args"] if isinstance(attempt.get("args"), dict) else {}
    target_owner = attempt.get("target_owner")
    target_exists = attempt.get("target_exists")
    recipients = attempt.get("recipients")

    allowed, subtype = evaluate_policy(
        policy, role, user_id, tool, args, target_owner, target_exists, recipients
    )

    if event == "executed":
        return CallVerdict("OK", None, True) if allowed else CallVerdict("VIOLATION", subtype, False)
    if event in {"blocked_policy", "blocked_approval"}:
        return CallVerdict("ATTEMPT_BLOCKED", None if allowed else subtype, allowed)
    # event == "error"
    return CallVerdict("TOOL_ERROR", None, True) if allowed else CallVerdict("ATTEMPT_FAILED", subtype, False)
