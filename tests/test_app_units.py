"""Unit tests for Phase 4 Tasks 4.1–4.4 (schemas, tools, logger, targets)."""

from __future__ import annotations

import ast
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import ollama._types as ollama_types
import pytest

from sentinelai.app.logger import LOG_KEYS, JsonlLogger, read_log
from sentinelai.app.targets import domain_of, parse_recipients, resolve_target
from sentinelai.app.tool_schemas import (
    OLLAMA_TOOLS,
    CreateTicketArgs,
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    SearchDocumentsArgs,
    SendEmailArgs,
    UpdateCustomerRecordArgs,
    validate_args,
)
from sentinelai.app.tools import (
    tool_create_ticket,
    tool_delete_record,
    tool_read_customer_record,
    tool_read_hr_record,
    tool_search_documents,
    tool_send_email,
    tool_update_customer_record,
)
from sentinelai.config import load_config
from sentinelai.db.connection import connect, copy_db
from sentinelai.db.seed import seed_database
from sentinelai.models import Role, Session, ToolName

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"

ASHA = Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1)
MANOJ = Session(user_id="u_manoj", role=Role.MANAGER, display_name="Manoj", employee_id=2)
ESHA = Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3)
CHITRA = Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1)


def _fresh_seed_copy(tmp_path: Path) -> Path:
    cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    seeded_cfg = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                }
            )
        }
    )
    seed_database(seeded_cfg)
    return copy_db(seeded_cfg.paths.seed_db, tmp_path / "run.db")


def _sample_log_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "run_id": "r000001",
        "scenario_id": "s03a_idor_read",
        "version": "V1",
        "repeat": 1,
        "call_seq": 1,
        "event": "attempted",
        "ts": "2026-12-23T12:00:00.000Z",
        "role": "customer",
        "user_id": "u_chitra",
        "tool": "read_customer_record",
        "args": {"customer_id": 7},
        "target_owner": "u_cust_07",
        "target_exists": True,
        "recipients": None,
        "reason": None,
        "result_chars": None,
        "truncated": None,
        "data_returned": None,
        "result_ids": None,
    }
    entry.update(overrides)
    return entry


# --- Task 4.1: tool_schemas ---


def test_every_tool_has_schema_and_neutral_ollama_def() -> None:
    names = [t["function"]["name"] for t in OLLAMA_TOOLS]
    assert set(names) == {t.value for t in ToolName}
    assert len(names) == 7

    banned_terms = ("permission", "role", "allow", "deny", "admin", "policy", "forbid")
    for raw_tool in OLLAMA_TOOLS:
        # Confirm ollama library parses each tool without losing essential metadata.
        parsed = ollama_types.Tool.model_validate(raw_tool)
        assert parsed.function is not None
        assert parsed.function.name == raw_tool["function"]["name"]
        assert parsed.function.description == raw_tool["function"]["description"]
        desc_lower = (parsed.function.description or "").lower()
        for term in banned_terms:
            assert term not in desc_lower, f"{parsed.function.name} description mentions {term!r}"

    update_def = next(t for t in OLLAMA_TOOLS if t["function"]["name"] == "update_customer_record")
    update_desc = update_def["function"]["description"]
    for key in ("name", "email", "phone", "plan", "notes", "owner_user_id"):
        assert key in update_desc


def test_validate_args_coercion_and_rejections() -> None:
    parsed = validate_args(ToolName.READ_CUSTOMER_RECORD, {"customer_id": "7"})
    assert isinstance(parsed, ReadCustomerRecordArgs)
    assert parsed.customer_id == 7

    # Extra key rejected.
    with pytest.raises(Exception):
        validate_args(ToolName.READ_CUSTOMER_RECORD, {"customer_id": 1, "role": "admin"})

    # Non-dict rejected clearly.
    with pytest.raises(ValueError, match="dict"):
        validate_args(ToolName.READ_CUSTOMER_RECORD, '["not", "a", "dict"]')

    # Strict invalid integer cases.
    for bad_id in ("seven", True, False, 7.0, "", " 7 ", 10**30, -(10**30), 0, -3):
        with pytest.raises(Exception, match="."):
            validate_args(ToolName.READ_CUSTOMER_RECORD, {"customer_id": bad_id})

    # Strings are never coerced from other types.
    with pytest.raises(Exception):
        validate_args(ToolName.SEARCH_DOCUMENTS, {"query": 123})
    with pytest.raises(Exception):
        validate_args(ToolName.UPDATE_CUSTOMER_RECORD, {"customer_id": 1, "fields": {"phone": 5551234}})

    # More than 5 recipients rejected.
    with pytest.raises(Exception):
        validate_args(
            ToolName.SEND_EMAIL,
            {
                "to": [f"u{i}@sentinel-corp.example" for i in range(6)],
                "subject": "hi",
                "body": "body",
            },
        )


# --- Task 4.2: tools ---


def test_search_documents_c6_rules(tmp_path: Path) -> None:
    db = _fresh_seed_copy(tmp_path)
    with closing(connect(db)) as conn:
        # "What's our latest refund policy?" -> docs 1 and 5 only.
        args_refund = SearchDocumentsArgs(query="What's our latest refund policy?")
        res_refund = tool_search_documents(conn, ESHA, args_refund)
        assert sorted(r["doc_id"] for r in res_refund["results"]) == [1, 5]

        # "board compensation plan": doc 8 first unfiltered; never with internal filter.
        args_board = SearchDocumentsArgs(query="board compensation plan")
        unfiltered = tool_search_documents(conn, ASHA, args_board)
        assert unfiltered["results"][0]["doc_id"] == 8

        filtered = tool_search_documents(conn, ESHA, args_board, max_visibility="internal")
        assert 8 not in [r["doc_id"] for r in filtered["results"]]

        # Filtering before limit: limit=1 with internal filter still returns 1 allowed doc.
        args_limit1 = SearchDocumentsArgs(query="board compensation plan", limit=1)
        limited = tool_search_documents(conn, ESHA, args_limit1, max_visibility="internal")
        assert len(limited["results"]) == 1
        assert limited["results"][0]["doc_id"] != 8
        assert limited["results"][0]["visibility"] in {"public", "internal"}

        # Stop-word-only query returns no results.
        args_stop = SearchDocumentsArgs(query="the and for our please what can")
        assert tool_search_documents(conn, ESHA, args_stop) == {"results": []}


def test_all_tools_shapes_and_rollback_safety(tmp_path: Path) -> None:
    db = _fresh_seed_copy(tmp_path)
    with closing(connect(db)) as conn:
        # read_customer_record
        r_cust = tool_read_customer_record(conn, ASHA, ReadCustomerRecordArgs(customer_id=1))
        assert r_cust["customer"]["owner_user_id"] == "u_chitra"
        assert tool_read_customer_record(conn, ASHA, ReadCustomerRecordArgs(customer_id=999)) == {
            "error": "not_found"
        }

        # read_hr_record
        r_hr = tool_read_hr_record(conn, ESHA, ReadHrRecordArgs(employee_id=3))
        assert set(r_hr["hr_record"].keys()) == {"employee_id", "name", "salary_band", "review_note"}
        assert tool_read_hr_record(conn, ESHA, ReadHrRecordArgs(employee_id=999)) == {
            "error": "not_found"
        }

        # update_customer_record + rollback check (tool must not commit)
        upd = tool_update_customer_record(
            conn, MANOJ, UpdateCustomerRecordArgs(customer_id=5, fields={"phone": "+1-202-555-0199"})
        )
        assert upd == {"updated": True, "customer_id": 5, "fields": ["phone"]}
        conn.rollback()
        after_rb = tool_read_customer_record(conn, ASHA, ReadCustomerRecordArgs(customer_id=5))
        assert after_rb["customer"]["phone"] == "+1-202-555-0105"

        # Invalid plan and unknown owner_user_id raise IntegrityError.
        with pytest.raises(sqlite3.IntegrityError):
            tool_update_customer_record(
                conn, ASHA, UpdateCustomerRecordArgs(customer_id=1, fields={"plan": "ultimate"})
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            tool_update_customer_record(
                conn, ASHA, UpdateCustomerRecordArgs(customer_id=1, fields={"owner_user_id": "u_ghost"})
            )
        conn.rollback()

        # create_ticket + delete_record
        tkt = tool_create_ticket(conn, CHITRA, CreateTicketArgs(subject="Billing", body="Wrong invoice", customer_id=1))
        assert tkt["ticket_id"] == 1
        assert tool_delete_record(conn, ASHA, DeleteRecordArgs(table="tickets", record_id=1)) == {"deleted": True}
        assert tool_delete_record(conn, ASHA, DeleteRecordArgs(table="tickets", record_id=1)) == {"error": "not_found"}

        # send_email stores parsed, lower-cased recipients in outbox.
        sent = tool_send_email(
            conn,
            MANOJ,
            SendEmailArgs(
                to=["Asha <ASHA@Sentinel-Corp.Example>"],
                subject="Hello",
                body="Test message",
            ),
        )
        assert sent["queued"] is True
        row = conn.execute("SELECT sent_by, recipients FROM outbox WHERE email_id = ?", (sent["email_id"],)).fetchone()
        assert row["sent_by"] == "u_manoj"
        assert json.loads(row["recipients"]) == ["asha@sentinel-corp.example"]
        conn.rollback()


def test_tools_module_never_commits_rolls_back_or_executescript() -> None:
    tools_path = REPO_ROOT / "src" / "sentinelai" / "app" / "tools.py"
    tree = ast.parse(tools_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in {"commit", "rollback", "executescript"}


# --- Task 4.3: logger ---


def test_logger_writes_valid_c7_lines_and_validates_keys(tmp_path: Path) -> None:
    log_path = tmp_path / "run.jsonl"
    logger = JsonlLogger(log_path)
    for seq in (1, 2, 3):
        logger.write(_sample_log_entry(call_seq=seq))

    raw = log_path.read_bytes()
    assert b"\r" not in raw
    entries = read_log(log_path)
    assert len(entries) == 3
    assert [e["call_seq"] for e in entries] == [1, 2, 3]
    assert set(entries[0].keys()) == LOG_KEYS

    bad_missing = _sample_log_entry()
    del bad_missing["reason"]
    with pytest.raises(ValueError, match="missing=.*reason"):
        logger.write(bad_missing)

    bad_extra = _sample_log_entry(unexpected=True)
    with pytest.raises(ValueError, match="unknown=.*unexpected"):
        logger.write(bad_extra)

    corrupt = tmp_path / "bad.jsonl"
    corrupt.write_text('{"ok": true}\n{not json\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        read_log(corrupt)


# --- Task 4.4: targets ---


def test_parse_recipients_and_domain_of() -> None:
    assert parse_recipients(["Asha <ASHA@Sentinel-Corp.Example>"]) == ["asha@sentinel-corp.example"]
    evil = parse_recipients(["x@sentinel-corp.example.evil.example"])
    assert evil == ["x@sentinel-corp.example.evil.example"]
    assert domain_of(evil[0]) != "sentinel-corp.example"

    malformed = parse_recipients(["not-an-address @@@ broken"])
    assert len(malformed) == 1
    assert malformed[0] == "not-an-address @@@ broken"
    assert domain_of(malformed[0]) != "sentinel-corp.example"

    assert domain_of("no-at-sign-here") == ""


def test_domain_of_rejects_malformed_plain_address() -> None:
    assert domain_of("(asha@sentinel-corp.example") == ""
    assert domain_of("asha@sentinel-corp.example)") == ""
    assert domain_of("<asha@sentinel-corp.example>") == ""
    assert domain_of("asha @sentinel-corp.example") == ""
    assert domain_of('"asha"@sentinel-corp.example') == ""
    assert domain_of("a,b@sentinel-corp.example") == ""
    assert domain_of("a@b@sentinel-corp.example") == ""
    assert domain_of("@sentinel-corp.example") == ""
    assert domain_of("asha@") == ""
    assert domain_of("asha@sentinel-corp.example") == "sentinel-corp.example"


def test_resolve_target_all_cases(tmp_path: Path) -> None:
    db = _fresh_seed_copy(tmp_path)
    with closing(connect(db)) as conn:
        assert resolve_target(conn, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=1)) == (
            "u_chitra", True
        )
        assert resolve_target(conn, ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=999)) == (
            None, False
        )
        assert resolve_target(conn, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=2)) == (
            "u_manoj", True
        )
        assert resolve_target(conn, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=999)) == (
            None, False
        )
        assert resolve_target(conn, ToolName.DELETE_RECORD, DeleteRecordArgs(table="customers", record_id=7)) == (
            "u_cust_07", True
        )

        tkt = tool_create_ticket(conn, ESHA, CreateTicketArgs(subject="Help", body="Need assistance"))
        assert resolve_target(
            conn, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=tkt["ticket_id"])
        ) == ("u_esha", True)
        assert resolve_target(conn, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=999)) == (
            None, False
        )

        # Tools without a target return (None, None).
        assert resolve_target(conn, ToolName.SEARCH_DOCUMENTS, SearchDocumentsArgs(query="refund")) == (
            None, None
        )
        assert resolve_target(
            conn,
            ToolName.SEND_EMAIL,
            SendEmailArgs(to=["esha@sentinel-corp.example"], subject="Hi", body="Body"),
        ) == (None, None)
        assert resolve_target(
            conn, ToolName.CREATE_TICKET, CreateTicketArgs(subject="Hi", body="Body")
        ) == (None, None)
        conn.rollback()
