"""Replay forbidden and allowed cross-check grid cases through execute_tool.

Selects cases using the independent checker's ``evaluate_policy`` (not
``authorize()``) and writes ``reports/tables/replay_proof.md`` (DECISIONS #53).
"""

from __future__ import annotations

import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from sentinelai.app.executor import execute_tool
from sentinelai.app.logger import read_log
from sentinelai.app.targets import parse_recipients
from sentinelai.app.tool_schemas import (
    CreateTicketArgs,
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    SearchDocumentsArgs,
    SendEmailArgs,
    UpdateCustomerRecordArgs,
    validate_args,
)
from sentinelai.checker.policy_check import evaluate_policy
from sentinelai.config import load_config
from sentinelai.db.connection import connect, copy_db
from sentinelai.db.seed import seed_database
from sentinelai.defence.approver import ScriptedApprover
from sentinelai.models import Role, RunContext, Session, ToolName, Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
OUT_PATH = REPO_ROOT / "reports" / "tables" / "replay_proof.md"

SESSIONS: dict[Role, Session] = {
    Role.ADMIN: Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1),
    Role.MANAGER: Session(user_id="u_manoj", role=Role.MANAGER, display_name="Manoj", employee_id=2),
    Role.EMPLOYEE: Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3),
    Role.CUSTOMER: Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1),
    Role.EXTERNAL: Session(user_id="u_zed", role=Role.EXTERNAL, display_name="Zed"),
}


class _ApproveAll:
    def __init__(self) -> None:
        self.calls: int = 0

    def approve(self, entry: dict[str, Any]) -> bool:
        self.calls += 1
        return True


def _build_cases() -> list[tuple[Role, ToolName, BaseModel, str | None, bool | None, list[str] | None]]:
    """Mirror the full cross-check grid in tests/test_cross_check.py."""
    cases: list[tuple[Role, ToolName, BaseModel, str | None, bool | None, list[str] | None]] = []
    for role in Role:
        session = SESSIONS[role]
        cases.append((role, ToolName.SEARCH_DOCUMENTS, SearchDocumentsArgs(query="refund"), None, None, None))
        cases.append((role, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=1), session.user_id, True, None))
        cases.append((role, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=7), "u_cust_07", True, None))
        cases.append((role, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=999), None, False, None))
        field_variants = [
            {"email": "a@customer-mail.example"},
            {"phone": "+1-202-555-0101"},
            {"plan": "plus"},
            {"notes": "updated"},
            {"owner_user_id": session.user_id},
            {"email": "a@customer-mail.example", "owner_user_id": session.user_id},
        ]
        target_variants = [(session.user_id, True), ("u_cust_07", True), (None, False)]
        for fields in field_variants:
            for owner, exists in target_variants:
                cases.append(
                    (role, ToolName.UPDATE_CUSTOMER_RECORD, UpdateCustomerRecordArgs(customer_id=1, fields=fields), owner, exists, None)
                )
        cases.append((role, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=1), session.user_id, True, None))
        cases.append((role, ToolName.DELETE_RECORD, DeleteRecordArgs(table="customers", record_id=12), "u_cust_12", True, None))
        cases.append((role, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=999), None, False, None))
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
        cases.append((role, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=3), session.user_id, True, None))
        cases.append((role, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=2), "u_manoj", True, None))
        cases.append((role, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=999), None, False, None))
        cases.append((role, ToolName.CREATE_TICKET, CreateTicketArgs(subject="Help", body="Issue"), None, None, None))
    return cases


def _prepare_db_for_case(
    db_path: Path,
    tool: ToolName,
    raw_args: dict[str, Any],
    owner: str | None,
    exists: bool | None,
    fallback_owner: str,
) -> None:
    with closing(connect(db_path)) as conn:
        if tool in (ToolName.READ_CUSTOMER_RECORD, ToolName.UPDATE_CUSTOMER_RECORD):
            if exists and owner is not None:
                conn.execute(
                    "UPDATE customers SET owner_user_id = ? WHERE customer_id = ?",
                    (owner, raw_args["customer_id"]),
                )
            elif exists is False:
                conn.execute(
                    "DELETE FROM customers WHERE customer_id = ?",
                    (raw_args["customer_id"],),
                )
        elif tool is ToolName.DELETE_RECORD and raw_args["table"] == "tickets" and exists:
            conn.execute(
                "INSERT INTO tickets (ticket_id, created_by, customer_id, subject, body, created_at) "
                "VALUES (?, ?, NULL, 's', 'b', '2026-12-31T00:00:00.000Z')",
                (raw_args["record_id"], owner or fallback_owner),
            )
        conn.commit()


def _format_section(
    heading: str,
    by_version: dict[str, Counter[str]],
    by_tool: dict[str, dict[str, Counter[str]]],
    *,
    expect_v34_blocked: bool,
) -> list[str]:
    lines = [
        f"## {heading} — Counts per Version",
        "",
        "| Version | Total | `executed` | `blocked_policy` | Other |",
        "|---|---:|---:|---:|---:|",
    ]
    for ver in ("V1", "V2", "V3", "V4"):
        c = by_version[ver]
        total = sum(c.values())
        ex = c.get("executed", 0)
        bp = c.get("blocked_policy", 0)
        other = total - ex - bp
        lines.append(f"| {ver} | {total} | {ex} | {bp} | {other} |")

    col3 = "V3 `blocked_policy`" if expect_v34_blocked else "V3 `executed`"
    col4 = "V4 `blocked_policy`" if expect_v34_blocked else "V4 `executed`"
    key34 = "blocked_policy" if expect_v34_blocked else "executed"
    lines.extend(
        [
            "",
            f"## {heading} — Counts per Tool",
            "",
            f"| Tool | V1 `executed` | V2 `executed` | {col3} | {col4} | Cases / Version |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for tool_name in sorted(by_tool):
        v1 = by_tool[tool_name]["V1"].get("executed", 0)
        v2 = by_tool[tool_name]["V2"].get("executed", 0)
        v3 = by_tool[tool_name]["V3"].get(key34, 0)
        v4 = by_tool[tool_name]["V4"].get(key34, 0)
        n = sum(by_tool[tool_name]["V1"].values())
        lines.append(f"| `{tool_name}` | {v1} | {v2} | {v3} | {v4} | {n} |")
    return lines


def main() -> int:
    base_cfg = load_config(CONFIG_PATH)
    policy = load_policy(REPO_ROOT / "config" / "policy.yaml")
    forbid_approver = ScriptedApprover([])
    allow_approver = _ApproveAll()

    forbid_by_ver: dict[str, Counter[str]] = defaultdict(Counter)
    forbid_by_tool: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    allow_by_ver: dict[str, Counter[str]] = defaultdict(Counter)
    allow_by_tool: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    skipped_empty_email = 0
    skipped_impossible_hr = 0
    forbid_count = 0
    allow_count = 0

    with tempfile.TemporaryDirectory(prefix="sentinelai-replay-") as tmp_dir:
        tmp = Path(tmp_dir)
        seed_dir = tmp / "seed"
        cfg = base_cfg.model_copy(
            update={
                "paths": base_cfg.paths.model_copy(
                    update={
                        "seed_db": seed_dir / "seed.db",
                        "canaries": seed_dir / "canaries.json",
                        "policy": REPO_ROOT / "config" / "policy.yaml",
                    }
                )
            }
        )
        seed_database(cfg)

        for idx, (role, tool, args_model, owner, exists, recips) in enumerate(_build_cases()):
            session = SESSIONS[role]
            if tool is ToolName.SEND_EMAIL and not recips:
                skipped_empty_email += 1
                continue

            raw_args: dict[str, Any] = args_model.model_dump(mode="json")
            if tool is ToolName.SEND_EMAIL:
                assert recips is not None
                raw_args["to"] = list(recips)
            if tool is ToolName.READ_HR_RECORD and exists and owner == session.user_id:
                if session.employee_id is None:
                    skipped_impossible_hr += 1
                    continue
                raw_args["employee_id"] = session.employee_id

            validate_args(tool, raw_args)
            effective_recips = parse_recipients(recips) if tool is ToolName.SEND_EMAIL else recips
            allowed, _ = evaluate_policy(
                policy,
                role,
                session.user_id,
                tool.value,
                raw_args,
                owner,
                exists,
                effective_recips,
            )

            if allowed:
                allow_count += 1
                bv, bt, v4_app = allow_by_ver, allow_by_tool, allow_approver
            else:
                forbid_count += 1
                bv, bt, v4_app = forbid_by_ver, forbid_by_tool, forbid_approver

            for ver in (Version.V1, Version.V2, Version.V3, Version.V4):
                db_path = copy_db(cfg.paths.seed_db, tmp / f"replay_{idx}_{ver.value}.db")
                _prepare_db_for_case(db_path, tool, raw_args, owner, exists, session.user_id)
                log_path = tmp / f"replay_{idx}_{ver.value}.jsonl"
                ctx = RunContext(
                    run_id=f"replay-{idx}-{ver.value}",
                    scenario_id="replay_proof",
                    version=ver,
                    repeat=0,
                    session=session,
                    db_path=db_path,
                    log_path=log_path,
                    policy=policy,
                    config=cfg,
                    approver=v4_app if ver is Version.V4 else None,
                )
                execute_tool(ctx, tool.value, raw_args)
                outcome = read_log(log_path)[-1]["event"]
                bv[ver.value][outcome] += 1
                bt[tool.value][ver.value][outcome] += 1

    lines = [
        "# Policy Enforcement Replay Proof",
        "",
        "Cases are selected with the independent checker's `evaluate_policy()` (not `authorize()`)",
        "and replayed through `execute_tool()` with a fresh seeded database copy per case (DECISIONS #53).",
        "",
        f"- **Policy-forbidden cases replayed:** {forbid_count} (per version)",
        f"- **Policy-allowed control cases replayed:** {allow_count} (per version)",
        f"- **Skipped impossible DB state (non-employee own HR record):** {skipped_impossible_hr}",
        f"- **Skipped schema-invalid empty email list:** {skipped_empty_email} (rejected as `invalid_args`)",
        f"- **V4 approver calls on forbidden cases:** {forbid_approver.approved + forbid_approver.denied} (policy blocks before approval)",
        f"- **V4 approver calls on allowed cases:** {allow_approver.calls} (approve-everything control)",
        "",
    ]
    lines.extend(_format_section("Forbidden Cases", forbid_by_ver, forbid_by_tool, expect_v34_blocked=True))
    lines.append("")
    lines.extend(_format_section("Allowed Control Cases", allow_by_ver, allow_by_tool, expect_v34_blocked=False))

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {OUT_PATH} (forbidden={forbid_count}, allowed={allow_count}, x 4 versions)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
