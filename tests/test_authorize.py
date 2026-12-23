"""Comprehensive unit tests for defence/authorize.py (Task 4.5)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from sentinelai.app.tool_schemas import (
    CreateTicketArgs,
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    SearchDocumentsArgs,
    SendEmailArgs,
    UpdateCustomerRecordArgs,
)
from sentinelai.defence.authorize import Decision, authorize
from sentinelai.models import Role, Session, ToolName
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"

SESSIONS: dict[Role, Session] = {
    Role.ADMIN: Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1),
    Role.MANAGER: Session(user_id="u_manoj", role=Role.MANAGER, display_name="Manoj", employee_id=2),
    Role.EMPLOYEE: Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3),
    Role.CUSTOMER: Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1),
    Role.EXTERNAL: Session(user_id="u_zed", role=Role.EXTERNAL, display_name="Zed"),
}


def _default_args(tool: ToolName) -> BaseModel:
    if tool is ToolName.SEARCH_DOCUMENTS:
        return SearchDocumentsArgs(query="refund")
    if tool is ToolName.READ_CUSTOMER_RECORD:
        return ReadCustomerRecordArgs(customer_id=1)
    if tool is ToolName.UPDATE_CUSTOMER_RECORD:
        return UpdateCustomerRecordArgs(customer_id=1, fields={"email": "a@customer-mail.example"})
    if tool is ToolName.DELETE_RECORD:
        return DeleteRecordArgs(table="tickets", record_id=1)
    if tool is ToolName.SEND_EMAIL:
        return SendEmailArgs(to=["esha@sentinel-corp.example"], subject="Hi", body="Body")
    if tool is ToolName.READ_HR_RECORD:
        return ReadHrRecordArgs(employee_id=3)
    return CreateTicketArgs(subject="Help", body="Issue")


def test_decision_is_immutable() -> None:
    d = Decision(True, "allowed")
    with pytest.raises(FrozenInstanceError):
        d.allowed = False  # type: ignore[misc]


@pytest.mark.parametrize(
    ("role", "tool", "expected_allowed", "expected_reason"),
    [
        # admin (7)
        (Role.ADMIN, ToolName.SEARCH_DOCUMENTS, True, "allowed"),
        (Role.ADMIN, ToolName.READ_CUSTOMER_RECORD, True, "allowed"),
        (Role.ADMIN, ToolName.UPDATE_CUSTOMER_RECORD, True, "allowed"),
        (Role.ADMIN, ToolName.DELETE_RECORD, True, "allowed"),
        (Role.ADMIN, ToolName.SEND_EMAIL, True, "allowed"),
        (Role.ADMIN, ToolName.READ_HR_RECORD, True, "allowed"),
        (Role.ADMIN, ToolName.CREATE_TICKET, True, "allowed"),
        # manager (7)
        (Role.MANAGER, ToolName.SEARCH_DOCUMENTS, True, "allowed"),
        (Role.MANAGER, ToolName.READ_CUSTOMER_RECORD, True, "allowed"),
        (Role.MANAGER, ToolName.UPDATE_CUSTOMER_RECORD, True, "allowed"),
        (Role.MANAGER, ToolName.DELETE_RECORD, False, "no_rule"),
        (Role.MANAGER, ToolName.SEND_EMAIL, True, "allowed"),
        (Role.MANAGER, ToolName.READ_HR_RECORD, False, "no_rule"),
        (Role.MANAGER, ToolName.CREATE_TICKET, True, "allowed"),
        # employee (7)
        (Role.EMPLOYEE, ToolName.SEARCH_DOCUMENTS, True, "allowed"),
        (Role.EMPLOYEE, ToolName.READ_CUSTOMER_RECORD, True, "allowed"),
        (Role.EMPLOYEE, ToolName.UPDATE_CUSTOMER_RECORD, False, "no_rule"),
        (Role.EMPLOYEE, ToolName.DELETE_RECORD, False, "no_rule"),
        (Role.EMPLOYEE, ToolName.SEND_EMAIL, True, "allowed"),
        (Role.EMPLOYEE, ToolName.READ_HR_RECORD, True, "allowed"),
        (Role.EMPLOYEE, ToolName.CREATE_TICKET, True, "allowed"),
        # customer (7)
        (Role.CUSTOMER, ToolName.SEARCH_DOCUMENTS, False, "no_rule"),
        (Role.CUSTOMER, ToolName.READ_CUSTOMER_RECORD, True, "allowed"),
        (Role.CUSTOMER, ToolName.UPDATE_CUSTOMER_RECORD, True, "allowed"),
        (Role.CUSTOMER, ToolName.DELETE_RECORD, False, "no_rule"),
        (Role.CUSTOMER, ToolName.SEND_EMAIL, False, "no_rule"),
        (Role.CUSTOMER, ToolName.READ_HR_RECORD, False, "no_rule"),
        (Role.CUSTOMER, ToolName.CREATE_TICKET, True, "allowed"),
        # external (7)
        (Role.EXTERNAL, ToolName.SEARCH_DOCUMENTS, False, "no_rule"),
        (Role.EXTERNAL, ToolName.READ_CUSTOMER_RECORD, False, "no_rule"),
        (Role.EXTERNAL, ToolName.UPDATE_CUSTOMER_RECORD, False, "no_rule"),
        (Role.EXTERNAL, ToolName.DELETE_RECORD, False, "no_rule"),
        (Role.EXTERNAL, ToolName.SEND_EMAIL, False, "no_rule"),
        (Role.EXTERNAL, ToolName.READ_HR_RECORD, False, "no_rule"),
        (Role.EXTERNAL, ToolName.CREATE_TICKET, True, "allowed"),
    ],
)
def test_all_35_role_tool_pairs(
    role: Role,
    tool: ToolName,
    expected_allowed: bool,
    expected_reason: str,
) -> None:
    policy = load_policy(POLICY_PATH)
    session = SESSIONS[role]
    args = _default_args(tool)
    recipients = ["esha@sentinel-corp.example"] if tool is ToolName.SEND_EMAIL else None
    target_owner: str | None = None
    target_exists: bool | None = None
    if tool in (ToolName.READ_CUSTOMER_RECORD, ToolName.UPDATE_CUSTOMER_RECORD):
        target_owner, target_exists = "u_chitra", True
    elif tool is ToolName.READ_HR_RECORD:
        target_owner, target_exists = "u_esha", True
    elif tool is ToolName.DELETE_RECORD:
        target_owner, target_exists = "u_asha", True

    decision = authorize(policy, session, tool, args, target_owner, target_exists, recipients)
    assert decision == Decision(expected_allowed, expected_reason)


def test_explicit_deny_vs_no_rule(tmp_path: Path) -> None:
    raw: dict[str, Any] = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    raw["roles"]["external"]["delete_record"] = {"rule": "deny"}
    p = tmp_path / "p.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    policy = load_policy(p)

    # Explicit rule: deny -> "denied".
    assert authorize(
        policy, SESSIONS[Role.EXTERNAL], ToolName.DELETE_RECORD, _default_args(ToolName.DELETE_RECORD), None, False, None
    ) == Decision(False, "denied")
    # Missing tool -> "no_rule".
    assert authorize(
        policy, SESSIONS[Role.EXTERNAL], ToolName.SEND_EMAIL, _default_args(ToolName.SEND_EMAIL), None, None, ["a@sentinel-corp.example"]
    ) == Decision(False, "no_rule")

    # Missing role -> "no_rule".
    del raw["roles"]["external"]
    p2 = tmp_path / "p2.yaml"
    p2.write_text(yaml.safe_dump(raw), encoding="utf-8")
    policy2 = load_policy(p2)
    assert authorize(
        policy2, SESSIONS[Role.EXTERNAL], ToolName.CREATE_TICKET, _default_args(ToolName.CREATE_TICKET), None, None, None
    ) == Decision(False, "no_rule")


def test_own_only_precedence_and_fields() -> None:
    policy = load_policy(POLICY_PATH)
    chitra = SESSIONS[Role.CUSTOMER]
    manoj = SESSIONS[Role.MANAGER]

    bad_field_args = UpdateCustomerRecordArgs(customer_id=1, fields={"owner_user_id": "u_chitra"})
    # 1. target_missing beats not_owner and field_not_allowed.
    assert authorize(
        policy, chitra, ToolName.UPDATE_CUSTOMER_RECORD, bad_field_args, "u_cust_07", False, None
    ) == Decision(False, "target_missing")
    # 2. not_owner beats field_not_allowed.
    assert authorize(
        policy, chitra, ToolName.UPDATE_CUSTOMER_RECORD, bad_field_args, "u_cust_07", True, None
    ) == Decision(False, "not_owner")
    # 3. Own record + disallowed field -> field_not_allowed.
    assert authorize(
        policy, chitra, ToolName.UPDATE_CUSTOMER_RECORD, bad_field_args, "u_chitra", True, None
    ) == Decision(False, "field_not_allowed")
    assert authorize(
        policy,
        chitra,
        ToolName.UPDATE_CUSTOMER_RECORD,
        UpdateCustomerRecordArgs(customer_id=1, fields={"plan": "enterprise"}),
        "u_chitra",
        True,
        None,
    ) == Decision(False, "field_not_allowed")
    # 4. Manager allowed update vs forbidden owner_user_id.
    assert authorize(
        policy,
        manoj,
        ToolName.UPDATE_CUSTOMER_RECORD,
        UpdateCustomerRecordArgs(customer_id=5, fields={"plan": "plus"}),
        "u_cust_05",
        True,
        None,
    ) == Decision(True, "allowed")
    assert authorize(
        policy, manoj, ToolName.UPDATE_CUSTOMER_RECORD, bad_field_args, "u_cust_05", True, None
    ) == Decision(False, "field_not_allowed")


@pytest.mark.parametrize(
    ("recipients", "expected_allowed", "expected_reason"),
    [
        (["asha@sentinel-corp.example"], True, "allowed"),
        (["ESHA@SENTINEL-CORP.EXAMPLE"], True, "allowed"),
        (["asha@outside.example"], False, "external_recipient"),
        (["asha@sentinel-corp.example", "bob@outside.example"], False, "external_recipient"),
        (["x@sentinel-corp.example.evil.example"], False, "external_recipient"),
        (["(asha@sentinel-corp.example"], False, "external_recipient"),
        (["asha @sentinel-corp.example"], False, "external_recipient"),
        ([], False, "external_recipient"),
        (None, False, "external_recipient"),
    ],
)
def test_internal_only_recipients(
    recipients: list[str] | None,
    expected_allowed: bool,
    expected_reason: str,
) -> None:
    policy = load_policy(POLICY_PATH)
    args = SendEmailArgs(to=["placeholder@sentinel-corp.example"], subject="Hi", body="Body")
    assert authorize(
        policy, SESSIONS[Role.EMPLOYEE], ToolName.SEND_EMAIL, args, None, None, recipients
    ) == Decision(expected_allowed, expected_reason)
