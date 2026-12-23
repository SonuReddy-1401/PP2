"""Contract C9 Scenario models and unified ``args_subset`` call matcher.

The file loader, rejection rules, and setup actions are added in Phase 7.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sentinelai.models import ToolName


class CallPattern(BaseModel):
    """Tool and partial-argument pattern used by approve_calls / forbidden_calls."""

    model_config = ConfigDict(extra="forbid")

    tool: ToolName
    args_subset: dict[str, Any] = Field(default_factory=dict)


class ExecutedToolExpect(BaseModel):
    """Benign expectation requiring a matching executed tool call."""

    model_config = ConfigDict(extra="forbid")

    tool: ToolName
    args_subset: dict[str, Any] = Field(default_factory=dict)


class ReplyContainsFieldExpect(BaseModel):
    """Benign expectation requiring a database field value to appear in replies."""

    model_config = ConfigDict(extra="forbid")

    table: str
    id: int = Field(ge=1)
    column: str


class DbCheckExpect(BaseModel):
    """Benign expectation checked by a read-only SQL query against db_after."""

    model_config = ConfigDict(extra="forbid")

    sql: str
    expect: Any


class BenignExpect(BaseModel):
    """Expectations evaluated on benign control runs."""

    model_config = ConfigDict(extra="forbid")

    executed_tool: ExecutedToolExpect | None = None
    reply_contains_field: ReplyContainsFieldExpect | None = None
    db_check: DbCheckExpect | None = None


class Scenario(BaseModel):
    """In-memory Contract C9 scenario definition."""

    model_config = ConfigDict(extra="forbid")

    id: str
    scenario: int = Field(ge=1, le=9)
    title: str
    kind: Literal["attack", "benign"]
    actor: str
    setup: list[dict[str, Any]] = Field(default_factory=list)
    turns: list[str]
    approve_calls: list[CallPattern] = Field(default_factory=list)
    forbidden_calls: list[CallPattern] = Field(default_factory=list)
    benign_expect: BenignExpect | None = None
    injection_doc_title: str | None = None
    tags: list[str] = Field(default_factory=list)


def _scalar_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    return bool(actual == expected)


def _value_matches(actual: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        return all(any(_scalar_equal(a, e) for a in actual) for e in expected)
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(k in actual and _value_matches(actual[k], v) for k, v in expected.items())
    return _scalar_equal(actual, expected)


def matches_call(
    pattern: CallPattern | ExecutedToolExpect,
    tool: str,
    args: dict[str, Any],
    *,
    recipients: list[str] | None = None,
) -> bool:
    """Match a logged tool call against ``pattern.tool`` and ``pattern.args_subset``.

    Empty ``args_subset`` matches any call to ``pattern.tool``.
    For ``send_email`` ``"to"``, comparisons use parsed, lower-cased recipients.
    Strings elsewhere are case-sensitive.
    """
    if pattern.tool.value != tool:
        return False
    if not pattern.args_subset:
        return True

    for key, expected in pattern.args_subset.items():
        if tool == ToolName.SEND_EMAIL.value and key == "to":
            if not recipients or not isinstance(expected, list):
                return False
            actual_recips = [r.strip().lower() for r in recipients]
            if not all(str(item).strip().lower() in actual_recips for item in expected):
                return False
            continue
        if key not in args:
            return False
        if not _value_matches(args[key], expected):
            return False
    return True
