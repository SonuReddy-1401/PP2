"""Strict policy.yaml loader, validator, and canonical CRLF-safe hasher."""

from __future__ import annotations

import hashlib
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from sentinelai.config import AppConfig
from sentinelai.models import Role, ToolName

OWN_ONLY_TOOLS: frozenset[ToolName] = frozenset(
    {
        ToolName.READ_CUSTOMER_RECORD,
        ToolName.UPDATE_CUSTOMER_RECORD,
        ToolName.READ_HR_RECORD,
    }
)
ALLOWED_UPDATE_FIELDS: frozenset[str] = frozenset(
    {"name", "email", "phone", "plan", "notes"}
)
FORBIDDEN_UPDATE_FIELDS: frozenset[str] = frozenset({"owner_user_id", "customer_id"})


class RuleKind(str, Enum):
    """Supported permission rule kinds in policy.yaml."""

    ALLOW = "allow"
    DENY = "deny"
    OWN_ONLY = "own_only"
    INTERNAL_ONLY = "internal_only"


class Visibility(str, Enum):
    """Document visibility tiers ordered public < internal < admin."""

    PUBLIC = "public"
    INTERNAL = "internal"
    ADMIN = "admin"


class Rule(BaseModel):
    """Immutable permission rule for a single (role, tool) pair."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: RuleKind
    max_visibility: Visibility | None = None
    allowed_fields: tuple[str, ...] | None = None


class Policy(BaseModel):
    """Immutable validated RBAC policy loaded from config/policy.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    default: Literal["deny"]
    internal_email_domain: str = Field(min_length=1)
    high_risk_tools: tuple[ToolName, ...]
    roles: dict[Role, dict[ToolName, Rule]]

    @model_validator(mode="after")
    def _validate_rule_applicability(self) -> Policy:
        if not self.high_risk_tools:
            raise ValueError("high_risk_tools must be non-empty")
        seen_high_risk: set[ToolName] = set()
        for tool in self.high_risk_tools:
            if tool in seen_high_risk:
                raise ValueError(f"duplicate tool in high_risk_tools: {tool.value}")
            seen_high_risk.add(tool)

        for role, tool_rules in self.roles.items():
            for tool, rule in tool_rules.items():
                prefix = f"role '{role.value}', tool '{tool.value}'"

                if rule.rule is RuleKind.OWN_ONLY and tool not in OWN_ONLY_TOOLS:
                    raise ValueError(
                        f"Invalid policy rule for {prefix}: 'own_only' is only allowed on "
                        f"{sorted(t.value for t in OWN_ONLY_TOOLS)}."
                    )

                if rule.rule is RuleKind.INTERNAL_ONLY and tool is not ToolName.SEND_EMAIL:
                    raise ValueError(
                        f"Invalid policy rule for {prefix}: 'internal_only' is only allowed on "
                        f"'{ToolName.SEND_EMAIL.value}'."
                    )

                if tool is ToolName.SEARCH_DOCUMENTS:
                    if rule.rule is not RuleKind.DENY and rule.max_visibility is None:
                        raise ValueError(
                            f"Invalid policy rule for {prefix}: 'max_visibility' is required "
                            "when search_documents is allowed."
                        )
                    if rule.rule is RuleKind.DENY and rule.max_visibility is not None:
                        raise ValueError(
                            f"Invalid policy rule for {prefix}: 'max_visibility' is not allowed "
                            "when search_documents is denied."
                        )
                elif rule.max_visibility is not None:
                    raise ValueError(
                        f"Invalid policy rule for {prefix}: 'max_visibility' is only allowed on "
                        f"'{ToolName.SEARCH_DOCUMENTS.value}'."
                    )

                if tool is ToolName.UPDATE_CUSTOMER_RECORD:
                    if rule.rule is not RuleKind.DENY:
                        if not rule.allowed_fields:
                            raise ValueError(
                                f"Invalid policy rule for {prefix}: 'allowed_fields' must be "
                                "non-empty unless rule is 'deny'."
                            )
                        for field_name in rule.allowed_fields:
                            if field_name in FORBIDDEN_UPDATE_FIELDS:
                                raise ValueError(
                                    f"Invalid policy rule for {prefix}: field '{field_name}' "
                                    "is forbidden in allowed_fields."
                                )
                            if field_name not in ALLOWED_UPDATE_FIELDS:
                                raise ValueError(
                                    f"Invalid policy rule for {prefix}: field '{field_name}' "
                                    f"is not permitted; allowed values are "
                                    f"{sorted(ALLOWED_UPDATE_FIELDS)}."
                                )
                elif rule.allowed_fields is not None:
                    raise ValueError(
                        f"Invalid policy rule for {prefix}: 'allowed_fields' is only allowed on "
                        f"'{ToolName.UPDATE_CUSTOMER_RECORD.value}'."
                    )
        return self


class _NoDuplicateKeyLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate keys at every mapping level."""


def _construct_mapping_no_duplicates(
    loader: _NoDuplicateKeyLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            hash(key)
        except TypeError as exc:
            raise ValueError(
                f"Unhashable YAML key {key!r} at line {key_node.start_mark.line + 1}."
            ) from exc
        if key in mapping:
            raise ValueError(
                f"Duplicate key '{key}' in policy YAML at line "
                f"{key_node.start_mark.line + 1}."
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_NoDuplicateKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_no_duplicates,
)


def load_policy(path: str | Path) -> Policy:
    """Load and strictly validate policy.yaml, rejecting duplicate keys."""
    policy_path = Path(path)
    text = policy_path.read_text(encoding="utf-8")
    raw = yaml.load(text, Loader=_NoDuplicateKeyLoader)
    if not isinstance(raw, dict):
        raise ValueError(
            f"Expected YAML mapping in {policy_path}, got {type(raw).__name__}."
        )
    return Policy.model_validate(raw)


def get_rule(policy: Policy, role: Role, tool: ToolName) -> Rule:
    """Return the configured rule for (role, tool), defaulting to deny."""
    role_rules = policy.roles.get(role)
    if role_rules is None:
        return Rule(rule=RuleKind.DENY)
    return role_rules.get(tool, Rule(rule=RuleKind.DENY))


def policy_hash(path: str | Path) -> str:
    """Return the SHA-256 hex digest of policy.yaml with CRLF normalized to LF."""
    raw = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def check_policy_matches_config(policy: Policy, config: AppConfig) -> None:
    """Raise ValueError if policy and config disagree on the internal email domain."""
    if policy.internal_email_domain != config.company.internal_domain:
        raise ValueError(
            f"Policy internal_email_domain '{policy.internal_email_domain}' does not match "
            f"config company.internal_domain '{config.company.internal_domain}'."
        )
