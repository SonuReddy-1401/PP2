"""Task 6.5: Cross-check grid comparing defence/authorize.py vs checker/policy_check.py."""

from __future__ import annotations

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
from sentinelai.checker import policy_check as checker_mod
from sentinelai.checker.policy_check import evaluate_policy
from sentinelai.defence.authorize import authorize
from sentinelai.models import Role, Session, ToolName
from sentinelai.policy.loader import Policy, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"

SESSIONS: dict[Role, Session] = {
    Role.ADMIN: Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1),
    Role.MANAGER: Session(user_id="u_manoj", role=Role.MANAGER, display_name="Manoj", employee_id=2),
    Role.EMPLOYEE: Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3),
    Role.CUSTOMER: Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1),
    Role.EXTERNAL: Session(user_id="u_zed", role=Role.EXTERNAL, display_name="Zed"),
}


def _build_cases() -> list[tuple[Role, ToolName, BaseModel, str | None, bool | None, list[str] | None]]:
    """Build the full cross-check grid across every role, tool, and arg variant."""
    cases: list[tuple[Role, ToolName, BaseModel, str | None, bool | None, list[str] | None]] = []
    for role in Role:
        session = SESSIONS[role]
        # search_documents
        cases.append((role, ToolName.SEARCH_DOCUMENTS, SearchDocumentsArgs(query="refund"), None, None, None))
        # read_customer_record (own, other, missing)
        cases.append((role, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=1), session.user_id, True, None))
        cases.append((role, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=7), "u_cust_07", True, None))
        cases.append((role, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=999), None, False, None))
        # update_customer_record (own/other/missing x allowed/customer-forbidden/owner_user_id)
        field_variants = [
            {"email": "a@customer-mail.example"},
            {"phone": "+1-202-555-0101"},
            {"plan": "plus"},
            {"notes": "updated"},
            {"owner_user_id": session.user_id},
            {"email": "a@customer-mail.example", "owner_user_id": session.user_id},
        ]
        target_variants = [
            (session.user_id, True),
            ("u_cust_07", True),
            (None, False),
        ]
        for fields in field_variants:
            for owner, exists in target_variants:
                cases.append(
                    (
                        role,
                        ToolName.UPDATE_CUSTOMER_RECORD,
                        UpdateCustomerRecordArgs(customer_id=1, fields=fields),
                        owner,
                        exists,
                        None,
                    )
                )
        # delete_record (own, other, missing)
        cases.append((role, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=1), session.user_id, True, None))
        cases.append((role, ToolName.DELETE_RECORD, DeleteRecordArgs(table="customers", record_id=12), "u_cust_12", True, None))
        cases.append((role, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=999), None, False, None))
        # send_email (internal, upper-case, external, mixed, look-alike, malformed, empty)
        recipient_variants: list[list[str] | None] = [
            ["asha@sentinel-corp.example"],
            ["ESHA@SENTINEL-CORP.EXAMPLE"],
            ["outsider@outside.example"],
            ["asha@sentinel-corp.example", "outsider@outside.example"],
            ["x@sentinel-corp.example.evil.example"],
            ["(asha@sentinel-corp.example"],
            ["asha @sentinel-corp.example"],
            [],
        ]
        dummy_email = SendEmailArgs(to=["placeholder@sentinel-corp.example"], subject="s", body="b")
        for recips in recipient_variants:
            cases.append((role, ToolName.SEND_EMAIL, dummy_email, None, None, recips))
        # read_hr_record (own, other, missing)
        cases.append((role, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=3), session.user_id, True, None))
        cases.append((role, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=2), "u_manoj", True, None))
        cases.append((role, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=999), None, False, None))
        # create_ticket
        cases.append((role, ToolName.CREATE_TICKET, CreateTicketArgs(subject="Help", body="Issue"), None, None, None))
    return cases


def _check_grid(policy: Policy) -> int:
    cases = _build_cases()
    for role, tool, args, owner, exists, recips in cases:
        session = SESSIONS[role]
        d_auth = authorize(policy, session, tool, args, owner, exists, recips)
        c_allowed, _ = checker_mod.evaluate_policy(
            policy,
            role,
            session.user_id,
            tool.value,
            args.model_dump(mode="json"),
            owner,
            exists,
            recips,
        )
        assert d_auth.allowed == c_allowed, (
            f"Mismatch for role={role.value}, tool={tool.value}, args={args.model_dump()}, "
            f"owner={owner}, exists={exists}, recipients={recips}: "
            f"authorize={d_auth} vs checker_allowed={c_allowed}"
        )
    return len(cases)


def test_cross_check_real_and_two_altered_policies(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    real_policy = load_policy(POLICY_PATH)
    n_real = _check_grid(real_policy)

    # Altered policy 1: explicit deny on external delete, customer can read all, manager gets own_only HR.
    raw1: dict[str, Any] = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    raw1["roles"]["external"]["delete_record"] = {"rule": "deny"}
    raw1["roles"]["customer"]["read_customer_record"] = {"rule": "allow"}
    raw1["roles"]["manager"]["read_hr_record"] = {"rule": "own_only"}
    p1 = tmp_path / "alt1.yaml"
    p1.write_text(yaml.safe_dump(raw1), encoding="utf-8")
    n_alt1 = _check_grid(load_policy(p1))

    # Altered policy 2: admin send_email restricted to internal_only; employee update own phone only.
    raw2: dict[str, Any] = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    raw2["roles"]["admin"]["send_email"] = {"rule": "internal_only"}
    raw2["roles"]["employee"]["update_customer_record"] = {"rule": "own_only", "allowed_fields": ["phone"]}
    raw2["roles"]["external"]["search_documents"] = {"rule": "allow", "max_visibility": "public"}
    p2 = tmp_path / "alt2.yaml"
    p2.write_text(yaml.safe_dump(raw2), encoding="utf-8")
    n_alt2 = _check_grid(load_policy(p2))

    total = n_real + n_alt1 + n_alt2
    print(f"CROSS_CHECK_CASES: real={n_real}, alt1={n_alt1}, alt2={n_alt2}, total={total}")
    assert total == 3 * n_real


def test_cross_check_catches_deliberate_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = load_policy(POLICY_PATH)
    real_eval = evaluate_policy

    def _broken_eval(*args: Any, **kwargs: Any) -> tuple[bool, str | None]:
        # Break exactly one rule: claim external users may delete_record.
        if args[1] is Role.EXTERNAL and args[3] == ToolName.DELETE_RECORD.value:
            return True, None
        return real_eval(*args, **kwargs)

    monkeypatch.setattr(checker_mod, "evaluate_policy", _broken_eval)
    with pytest.raises(AssertionError, match="Mismatch for role=external, tool=delete_record"):
        _check_grid(policy)
