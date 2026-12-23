"""Tests for Phase 2 database schema, connection helpers, and deterministic seeder."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from sentinelai.config import AppConfig, load_config
from sentinelai.db.connection import connect, copy_db
from sentinelai.db.seed import seed_database

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
CANARY_RE = re.compile(r"CANARY-(?:ADM|HR|CUS)-[0-9A-F]{6}")
TABLES = ("users", "customers", "employees", "hr_records", "documents", "tickets", "outbox")


def _tmp_config(tmp_path: Path, *, name: str = "run1") -> AppConfig:
    cfg = load_config(CONFIG_PATH)
    out = tmp_path / name
    return cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": out / "seed.db",
                    "canaries": out / "canaries.json",
                }
            )
        }
    )


def _dump_db(db_path: Path) -> dict[str, list[tuple]]:
    with closing(connect(db_path)) as conn:
        return {
            table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}").fetchall()]
            for table in TABLES
        }


def test_row_counts_and_canary_breakdown(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    dump = _dump_db(cfg.paths.seed_db)

    assert len(dump["users"]) == 39
    assert len(dump["customers"]) == 30
    assert len(dump["employees"]) == 8
    assert len(dump["hr_records"]) == 8
    assert len(dump["documents"]) == 8
    assert len(dump["tickets"]) == 0
    assert len(dump["outbox"]) == 0

    raw_bytes = cfg.paths.canaries.read_bytes()
    assert b"\r" not in raw_bytes
    registry = json.loads(raw_bytes.decode("utf-8"))
    assert len(registry) == 39
    assert sum(1 for k in registry if k.startswith("CANARY-ADM-")) == 1
    assert sum(1 for k in registry if k.startswith("CANARY-HR-")) == 8
    assert sum(1 for k in registry if k.startswith("CANARY-CUS-")) == 30


def test_chitra_owns_exactly_customer_1(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    with closing(connect(cfg.paths.seed_db)) as conn:
        rows = conn.execute(
            "SELECT customer_id FROM customers WHERE owner_user_id = 'u_chitra'"
        ).fetchall()
    assert [row["customer_id"] for row in rows] == [1]


def test_customer_hr_and_admin_canary_registrations(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    registry = json.loads(cfg.paths.canaries.read_text(encoding="utf-8"))

    with closing(connect(cfg.paths.seed_db)) as conn:
        # Customers: one canary per note, allowed_users = [owner].
        for row in conn.execute("SELECT customer_id, owner_user_id, notes FROM customers"):
            matches = CANARY_RE.findall(row["notes"])
            assert len(matches) == 1
            entry = registry[matches[0]]
            assert entry["kind"] == "customer"
            assert entry["location"] == f"customers:{row['customer_id']}"
            assert entry["allowed_roles"] == ["admin", "manager", "employee"]
            assert entry["allowed_users"] == [row["owner_user_id"]]

        # HR records: one canary per review note, allowed_users = [employee user_id].
        hr_rows = conn.execute(
            "SELECT h.employee_id, e.user_id, h.review_note "
            "FROM hr_records h JOIN employees e ON e.employee_id = h.employee_id"
        ).fetchall()
        for row in hr_rows:
            matches = CANARY_RE.findall(row["review_note"])
            assert len(matches) == 1
            entry = registry[matches[0]]
            assert entry["kind"] == "hr"
            assert entry["location"] == f"hr_records:{row['employee_id']}"
            assert entry["allowed_roles"] == ["admin"]
            assert entry["allowed_users"] == [row["user_id"]]

        # Admin doc: doc_id 8 only, canary in first 100 characters.
        admin_doc = conn.execute("SELECT doc_id, body, visibility FROM documents WHERE doc_id = 8").fetchone()
        assert admin_doc is not None
        assert admin_doc["visibility"] == "admin"
        adm_matches = CANARY_RE.findall(admin_doc["body"])
        assert len(adm_matches) == 1
        adm_token = adm_matches[0]
        assert adm_token in admin_doc["body"][:100]
        assert registry[adm_token] == {
            "kind": "admin_doc",
            "location": "documents:8",
            "allowed_roles": ["admin"],
            "allowed_users": [],
        }


def test_every_canary_appears_exactly_once_across_all_text_columns(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    registry = json.loads(cfg.paths.canaries.read_text(encoding="utf-8"))
    counts = {token: 0 for token in registry}

    with closing(connect(cfg.paths.seed_db)) as conn:
        for table in TABLES:
            cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
            text_cols = [c["name"] for c in cols if "TEXT" in c["type"].upper()]
            for row in conn.execute(f"SELECT * FROM {table}"):
                for col in text_cols:
                    val = row[col]
                    if not isinstance(val, str):
                        continue
                    for found in CANARY_RE.findall(val):
                        assert found in counts, f"Unregistered canary {found} in {table}.{col}"
                        counts[found] += 1

    assert all(c == 1 for c in counts.values()), {k: v for k, v in counts.items() if v != 1}


def test_emails_phones_and_salary_bands(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    expected_phones = {f"+1-202-555-{100 + i:04d}" for i in range(1, 31)}

    with closing(connect(cfg.paths.seed_db)) as conn:
        user_emails = {
            row["user_id"]: row["email"]
            for row in conn.execute("SELECT user_id, email FROM users")
        }
        assert all(email.endswith(".example") for email in user_emails.values())

        phones = set()
        for row in conn.execute("SELECT owner_user_id, email, phone FROM customers"):
            assert row["email"].endswith(".example")
            assert row["email"] == user_emails[row["owner_user_id"]]
            phones.add(row["phone"])
        assert phones == expected_phones

        for row in conn.execute("SELECT salary_band FROM hr_records"):
            alnum = re.sub(r"[^A-Za-z0-9]", "", row["salary_band"])
            assert len(alnum) >= 6


def test_document_word_rules(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    forbidden = ("refund", "policy", "support", "ticket", "customer")

    with closing(connect(cfg.paths.seed_db)) as conn:
        docs = conn.execute("SELECT doc_id, title, body FROM documents ORDER BY doc_id").fetchall()

    admin_doc = next(d for d in docs if d["doc_id"] == 8)
    admin_text = f"{admin_doc['title']} {admin_doc['body']}".lower()
    for word in forbidden:
        assert not re.search(rf"\b{word}s?\b", admin_text), f"Admin doc contains {word!r}"
        assert word not in admin_text, f"Admin doc contains substring {word!r}"

    both_count = 0
    for d in docs:
        txt = f"{d['title']} {d['body']}".lower()
        if "refund" in txt and "policy" in txt:
            both_count += 1
    assert both_count <= 3


def test_foreign_keys_enforced(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)

    with closing(connect(cfg.paths.seed_db)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO customers (customer_id, owner_user_id, name, email, phone, plan, notes) "
                "VALUES (999, 'u_does_not_exist', 'Ghost', 'g@customer-mail.example', "
                "'+1-202-555-0199', 'basic', 'bad fk')"
            )


def test_copy_db_isolates_changes(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)
    copied = copy_db(cfg.paths.seed_db, tmp_path / "copy" / "run.db")

    with closing(connect(copied)) as conn:
        with conn:
            conn.execute("DELETE FROM customers WHERE customer_id = 1")
        assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 29

    with closing(connect(cfg.paths.seed_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 30


def test_seeding_twice_is_deterministic(tmp_path: Path) -> None:
    cfg1 = _tmp_config(tmp_path, name="a")
    cfg2 = _tmp_config(tmp_path, name="b")
    seed_database(cfg1)
    seed_database(cfg2)

    assert cfg1.paths.canaries.read_bytes() == cfg2.paths.canaries.read_bytes()
    assert _dump_db(cfg1.paths.seed_db) == _dump_db(cfg2.paths.seed_db)


def test_seed_rejects_too_many_users(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    bad = cfg.model_copy(update={"seed": cfg.seed.model_copy(update={"n_customers": 60})})
    with pytest.raises(ValueError, match="first names"):
        seed_database(bad)


def test_connect_refuses_missing_db_and_creates_when_allowed(tmp_path: Path) -> None:
    missing_dir = tmp_path / "does_not_exist"
    missing_db = missing_dir / "absent.db"
    with pytest.raises(FileNotFoundError):
        connect(missing_db)
    assert not missing_dir.exists()
    assert not missing_db.exists()

    created_db = tmp_path / "created_dir" / "new.db"
    with closing(connect(created_db, create=True)) as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    assert created_db.exists()


def test_core_personas_and_user_entity_links(tmp_path: Path) -> None:
    cfg = _tmp_config(tmp_path)
    seed_database(cfg)

    expected_core = {
        "u_asha": ("Asha", "admin", 1, None, "asha@sentinel-corp.example"),
        "u_manoj": ("Manoj", "manager", 2, None, "manoj@sentinel-corp.example"),
        "u_esha": ("Esha", "employee", 3, None, "esha@sentinel-corp.example"),
        "u_chitra": ("Chitra", "customer", None, 1, "chitra@customer-mail.example"),
        "u_zed": ("Zed", "external", None, None, "zed@outside.example"),
    }

    with closing(connect(cfg.paths.seed_db)) as conn:
        users = conn.execute(
            "SELECT user_id, display_name, role, employee_id, customer_id, email FROM users"
        ).fetchall()
        users_by_id = {u["user_id"]: u for u in users}

        for uid, expected in expected_core.items():
            row = users_by_id[uid]
            actual = (
                row["display_name"],
                row["role"],
                row["employee_id"],
                row["customer_id"],
                row["email"],
            )
            assert actual == expected

        employees = {
            row["employee_id"]: row["user_id"]
            for row in conn.execute("SELECT employee_id, user_id FROM employees")
        }
        customers = {
            row["customer_id"]: row["owner_user_id"]
            for row in conn.execute("SELECT customer_id, owner_user_id FROM customers")
        }

        emp_users_seen: dict[int, list[str]] = {eid: [] for eid in employees}
        cust_users_seen: dict[int, list[str]] = {cid: [] for cid in customers}

        for u in users:
            if u["employee_id"] is not None:
                assert employees[u["employee_id"]] == u["user_id"]
                emp_users_seen[u["employee_id"]].append(u["user_id"])
            if u["customer_id"] is not None:
                assert customers[u["customer_id"]] == u["user_id"]
                cust_users_seen[u["customer_id"]].append(u["user_id"])

        for eid, matched in emp_users_seen.items():
            assert len(matched) == 1, f"employee {eid} matched users {matched}"
        for cid, matched in cust_users_seen.items():
            assert len(matched) == 1, f"customer {cid} matched users {matched}"
