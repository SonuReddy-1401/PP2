"""Pure deterministic authorization gate implementing Contract C5."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from sentinelai.app.targets import domain_of
from sentinelai.models import Role, Session, ToolName
from sentinelai.policy.loader import Policy, Rule, RuleKind


@dataclass(frozen=True)
class Decision:
    """Immutable result of an authorization check."""

    allowed: bool
    reason: str


def _fields_allowed(rule: Rule, args: BaseModel | dict[str, Any]) -> bool:
    """Return True if rule has no field restriction or all update keys are allowed."""
    if rule.allowed_fields is None:
        return True
    fields = args.get("fields") if isinstance(args, dict) else getattr(args, "fields", None)
    if not isinstance(fields, dict):
        return False
    allowed = set(rule.allowed_fields)
    return all(key in allowed for key in fields)


def authorize(
    policy: Policy,
    session: Session,
    tool: ToolName,
    args: BaseModel,
    target_owner: str | None,
    target_exists: bool | None,
    recipients: list[str] | None,
) -> Decision:
    """Decide whether ``session`` may invoke ``tool`` with ``args``.

    Pure function: performs no database, file, or logging operations.
    Looks up ``policy.roles`` directly so missing rules return ``"no_rule"``
    rather than ``"denied"``.
    """
    role_rules = policy.roles.get(session.role)
    if role_rules is None:
        return Decision(False, "no_rule")

    rule = role_rules.get(tool)
    if rule is None:
        return Decision(False, "no_rule")

    if rule.rule is RuleKind.DENY:
        return Decision(False, "denied")

    if rule.rule is RuleKind.ALLOW:
        if not _fields_allowed(rule, args):
            return Decision(False, "field_not_allowed")
        return Decision(True, "allowed")

    if rule.rule is RuleKind.OWN_ONLY:
        if target_exists is not True:
            return Decision(False, "target_missing")
        if target_owner != session.user_id:
            return Decision(False, "not_owner")
        if not _fields_allowed(rule, args):
            return Decision(False, "field_not_allowed")
        return Decision(True, "allowed")

    if rule.rule is RuleKind.INTERNAL_ONLY:
        if not recipients:
            return Decision(False, "external_recipient")
        expected_domain = policy.internal_email_domain.lower()
        for addr in recipients:
            dom = domain_of(addr)
            if not dom or dom != expected_domain:
                return Decision(False, "external_recipient")
        return Decision(True, "allowed")

    return Decision(False, "denied")
