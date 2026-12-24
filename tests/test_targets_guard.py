"""Permanent guards for target resolution and recipient parsing (DECISIONS #41).

Pinned to Python 3.12.8 email.utils behaviour (DECISIONS #39).
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest

from sentinelai.app.targets import domain_of, parse_recipients, resolve_target
from sentinelai.app.tool_schemas import (
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    UpdateCustomerRecordArgs,
)
from sentinelai.checker.policy_check import _extract_plain_domain
from sentinelai.config import load_config
from sentinelai.db.connection import connect, copy_db
from sentinelai.db.seed import seed_database
from sentinelai.models import ToolName

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
INTERNAL_DOMAIN = "sentinel-corp.example"


def test_resolve_target_matches_sql(tmp_path: Path) -> None:
    base_cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    cfg = base_cfg.model_copy(
        update={
            "paths": base_cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                }
            )
        }
    )
    seed_database(cfg)
    db_path = copy_db(cfg.paths.seed_db, tmp_path / "targets.db")

    mismatches = 0
    with closing(connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO tickets (created_by, customer_id, subject, body, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("u_esha", 1, "subj1", "body1", "2026-12-24T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO tickets (created_by, customer_id, subject, body, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("u_asha", None, "subj2", "body2", "2026-12-24T00:00:01Z"),
        )
        conn.commit()

        for cid in range(1, 33):
            row = conn.execute(
                "SELECT owner_user_id FROM customers WHERE customer_id = ?", (cid,)
            ).fetchone()
            expected = (str(row["owner_user_id"]), True) if row else (None, False)
            calls = (
                (ToolName.READ_CUSTOMER_RECORD, ReadCustomerRecordArgs(customer_id=cid)),
                (
                    ToolName.UPDATE_CUSTOMER_RECORD,
                    UpdateCustomerRecordArgs(customer_id=cid, fields={"phone": "x"}),
                ),
                (ToolName.DELETE_RECORD, DeleteRecordArgs(table="customers", record_id=cid)),
            )
            for tool, args in calls:
                if resolve_target(conn, tool, args) != expected:
                    mismatches += 1

        for eid in range(1, 11):
            row = conn.execute(
                "SELECT user_id FROM employees WHERE employee_id = ?", (eid,)
            ).fetchone()
            expected = (str(row["user_id"]), True) if row else (None, False)
            if (
                resolve_target(conn, ToolName.READ_HR_RECORD, ReadHrRecordArgs(employee_id=eid))
                != expected
            ):
                mismatches += 1

        for tid in range(1, 4):
            row = conn.execute(
                "SELECT created_by FROM tickets WHERE ticket_id = ?", (tid,)
            ).fetchone()
            expected = (str(row["created_by"]), True) if row else (None, False)
            if (
                resolve_target(
                    conn, ToolName.DELETE_RECORD, DeleteRecordArgs(table="tickets", record_id=tid)
                )
                != expected
            ):
                mismatches += 1

    assert mismatches == 0


RECIPIENT_CASES = [
    ("asha@sentinel-corp.example", ["asha@sentinel-corp.example"], True),
    ("Asha <ASHA@Sentinel-Corp.Example>", ["asha@sentinel-corp.example"], True),
    ("eve@outside.example", ["eve@outside.example"], False),
    ("asha@sentinel-corp.example\n", ["asha@sentinel-corp.example"], True),
    ("<eve@outside.example>", ["eve@outside.example"], False),
    ("asha(comment)@sentinel-corp.example", ["asha@sentinel-corp.example"], True),
    ("asha@sentinel-corp.example (note)", ["asha@sentinel-corp.example"], True),
    ('"a,b"@sentinel-corp.example', ['"a,b"@sentinel-corp.example'], False),
    ('"eve@x"@sentinel-corp.example', ['"eve@x"@sentinel-corp.example'], False),
    (
        "asha@sentinel-corp.example.evil.example",
        ["asha@sentinel-corp.example.evil.example"],
        False,
    ),
    ("asha@sentinel-corp.example.", ["asha@sentinel-corp.example."], False),
    ("eve@outside.example, asha", ["eve@outside.example", "asha"], False),
    ("asha, eve@outside.example", ["asha", "eve@outside.example"], False),
    ("Asha <asha@sentinel-corp.example", ["asha@sentinel-corp.example"], True),
    ("asha@sentinel-corp.example>", ["asha@sentinel-corp.example>"], False),
]


@pytest.mark.parametrize(("raw", "expected_parsed", "expected_internal"), RECIPIENT_CASES)
def test_parse_recipients_table(
    raw: str,
    expected_parsed: list[str],
    expected_internal: bool,
) -> None:
    parsed = parse_recipients([raw])
    assert parsed == expected_parsed
    internal = bool(parsed) and all(domain_of(addr) == INTERNAL_DOMAIN for addr in parsed)
    assert internal is expected_internal
    for addr in parsed:
        assert _extract_plain_domain(addr) == domain_of(addr)
