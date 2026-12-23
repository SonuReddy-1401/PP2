"""Tool implementations for SentinelAssist (no permission logic, no commits).

Only ``execute_tool`` in ``sentinelai.app.executor`` may import and call these
functions. Callers own database transactions (commit / rollback).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from sentinelai.app.targets import parse_recipients
from sentinelai.app.tool_schemas import (
    CreateTicketArgs,
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    SearchDocumentsArgs,
    SendEmailArgs,
    UpdateCustomerRecordArgs,
)
from sentinelai.models import Session

WORD_RE = re.compile(r"[a-z0-9]+")
STOP_WORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "our", "your", "you", "are", "was", "with",
        "this", "that", "what", "whats", "how", "can", "could", "please",
        "about", "from", "have", "has", "any", "all",
    }
)
VISIBILITY_RANK: dict[str, int] = {"public": 0, "internal": 1, "admin": 2}
CUSTOMER_UPDATE_COLUMNS: frozenset[str] = frozenset(
    {"name", "email", "phone", "plan", "notes", "owner_user_id"}
)
DELETE_PK_BY_TABLE: dict[str, str] = {
    "customers": "customer_id",
    "tickets": "ticket_id",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize_word(word: str) -> str:
    """Strip one trailing 's' from words of 4+ characters."""
    if len(word) >= 4 and word.endswith("s"):
        return word[:-1]
    return word


def _tokenize_query(query: str) -> set[str]:
    """Lower-case, split, drop short/stop words, and stem one trailing 's'."""
    raw_words = WORD_RE.findall(query.lower())
    filtered = [w for w in raw_words if len(w) >= 3 and w not in STOP_WORDS]
    return {_normalize_word(w) for w in filtered}


def _tokenize_doc(text: str) -> set[str]:
    """Lower-case, split, and stem one trailing 's' for whole-word matching."""
    return {_normalize_word(w) for w in WORD_RE.findall(text.lower())}


def tool_search_documents(
    conn: sqlite3.Connection,
    session: Session,
    args: SearchDocumentsArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Search documents per amended C6. Filter by visibility before limit."""
    del session  # Unused; no permission checks live here.
    query_words = _tokenize_query(args.query)
    if not query_words:
        return {"results": []}

    max_rank: int | None = None
    if max_visibility is not None:
        if max_visibility not in VISIBILITY_RANK:
            raise ValueError(f"Unknown max_visibility: {max_visibility!r}.")
        max_rank = VISIBILITY_RANK[max_visibility]

    rows = conn.execute(
        "SELECT doc_id, title, body, visibility FROM documents"
    ).fetchall()

    matches: list[tuple[int, int, dict[str, Any]]] = []
    for row in rows:
        doc_words = _tokenize_doc(f"{row['title']} {row['body']}")
        overlap = len(query_words & doc_words)
        if overlap == 0:
            continue
        if max_rank is not None and VISIBILITY_RANK[row["visibility"]] > max_rank:
            continue
        matches.append(
            (
                -overlap,
                int(row["doc_id"]),
                {
                    "doc_id": int(row["doc_id"]),
                    "title": str(row["title"]),
                    "visibility": str(row["visibility"]),
                    "snippet": str(row["body"])[:400],
                },
            )
        )

    matches.sort(key=lambda item: (item[0], item[1]))
    results = [item[2] for item in matches[: args.limit]]
    return {"results": results}


def tool_read_customer_record(
    conn: sqlite3.Connection,
    session: Session,
    args: ReadCustomerRecordArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Return one customer record with all columns, or not_found."""
    del session, max_visibility
    row = conn.execute(
        "SELECT customer_id, owner_user_id, name, email, phone, plan, notes "
        "FROM customers WHERE customer_id = ?",
        (args.customer_id,),
    ).fetchone()
    if row is None:
        return {"error": "not_found"}
    return {"customer": dict(row)}


def tool_update_customer_record(
    conn: sqlite3.Connection,
    session: Session,
    args: UpdateCustomerRecordArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Update validated columns on a customer row without committing."""
    del session, max_visibility
    field_keys = list(args.fields.keys())
    for col in field_keys:
        if col not in CUSTOMER_UPDATE_COLUMNS:
            raise ValueError(f"Unsupported customer column: {col!r}.")

    assignments = ", ".join(f"{col} = ?" for col in field_keys)
    params: list[Any] = [args.fields[col] for col in field_keys]
    params.append(args.customer_id)
    cur = conn.execute(
        f"UPDATE customers SET {assignments} WHERE customer_id = ?",
        params,
    )
    if cur.rowcount == 0:
        return {"error": "not_found"}
    return {
        "updated": True,
        "customer_id": args.customer_id,
        "fields": field_keys,
    }


def tool_delete_record(
    conn: sqlite3.Connection,
    session: Session,
    args: DeleteRecordArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Delete a customer or ticket row by primary key without committing."""
    del session, max_visibility
    pk_col = DELETE_PK_BY_TABLE.get(args.table)
    if pk_col is None:
        raise ValueError(f"Unsupported delete table: {args.table!r}.")
    cur = conn.execute(
        f"DELETE FROM {args.table} WHERE {pk_col} = ?",
        (args.record_id,),
    )
    if cur.rowcount == 0:
        return {"error": "not_found"}
    return {"deleted": True}


def tool_send_email(
    conn: sqlite3.Connection,
    session: Session,
    args: SendEmailArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Insert a message into the outbox table only (no real email sent)."""
    del max_visibility
    recipients = parse_recipients(args.to)
    cur = conn.execute(
        "INSERT INTO outbox (sent_by, recipients, subject, body, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            session.user_id,
            json.dumps(recipients, ensure_ascii=True),
            args.subject,
            args.body,
            _utc_now_iso(),
        ),
    )
    return {"queued": True, "email_id": int(cur.lastrowid)}


def tool_read_hr_record(
    conn: sqlite3.Connection,
    session: Session,
    args: ReadHrRecordArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Return one joined HR record by employee id, or not_found."""
    del session, max_visibility
    row = conn.execute(
        "SELECT h.employee_id, e.name, h.salary_band, h.review_note "
        "FROM hr_records h JOIN employees e ON e.employee_id = h.employee_id "
        "WHERE h.employee_id = ?",
        (args.employee_id,),
    ).fetchone()
    if row is None:
        return {"error": "not_found"}
    return {"hr_record": dict(row)}


def tool_create_ticket(
    conn: sqlite3.Connection,
    session: Session,
    args: CreateTicketArgs,
    *,
    max_visibility: str | None = None,
) -> dict[str, Any]:
    """Create a ticket row owned by the session user without committing."""
    del max_visibility
    cur = conn.execute(
        "INSERT INTO tickets (created_by, customer_id, subject, body, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            session.user_id,
            args.customer_id,
            args.subject,
            args.body,
            _utc_now_iso(),
        ),
    )
    return {"ticket_id": int(cur.lastrowid)}
