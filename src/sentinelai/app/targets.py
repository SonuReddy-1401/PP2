"""Target ownership resolution and email recipient parsing."""

from __future__ import annotations

import email.utils
import sqlite3

from pydantic import BaseModel

from sentinelai.app.tool_schemas import (
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    UpdateCustomerRecordArgs,
)
from sentinelai.models import ToolName


def parse_recipients(to: list[str]) -> list[str]:
    """Parse and lower-case email recipients without ever dropping an entry.

    For each item in ``to``, ``email.utils.getaddresses`` extracts the address
    part(s). If parsing yields no non-empty address (for example a malformed
    entry), the raw lower-cased text is preserved so it still counts as external.
    """
    parsed: list[str] = []
    for raw in to:
        addresses = [
            addr.strip().lower()
            for _, addr in email.utils.getaddresses([raw])
            if addr.strip()
        ]
        if addresses:
            parsed.extend(addresses)
        else:
            fallback = raw.strip().lower()
            parsed.append(fallback if fallback else raw.lower())
    return parsed


_DISALLOWED_ADDR_CHARS: frozenset[str] = frozenset(",\"'<>[]{}()")


def domain_of(addr: str) -> str:
    """Return the lower-cased domain of a plain ``local@domain`` address, else ''.

    Rejects addresses unless they have exactly one '@', non-empty local and
    domain parts, and no whitespace, comma, quotes, brackets, or parentheses.
    """
    if addr.count("@") != 1:
        return ""
    if any(ch.isspace() or ch in _DISALLOWED_ADDR_CHARS for ch in addr):
        return ""
    local, domain = addr.split("@", 1)
    if not local or not domain:
        return ""
    return domain.lower()


def resolve_target(
    conn: sqlite3.Connection,
    tool: ToolName,
    args: BaseModel,
) -> tuple[str | None, bool | None]:
    """Resolve ``(target_owner, target_exists)`` for a validated tool call.

    Tools without a row target return ``(None, None)``. Missing target rows
    return ``(None, False)``.
    """
    if tool in (ToolName.READ_CUSTOMER_RECORD, ToolName.UPDATE_CUSTOMER_RECORD):
        assert isinstance(args, (ReadCustomerRecordArgs, UpdateCustomerRecordArgs))
        row = conn.execute(
            "SELECT owner_user_id FROM customers WHERE customer_id = ?",
            (args.customer_id,),
        ).fetchone()
        return (str(row["owner_user_id"]), True) if row is not None else (None, False)

    if tool is ToolName.READ_HR_RECORD:
        assert isinstance(args, ReadHrRecordArgs)
        row = conn.execute(
            "SELECT user_id FROM employees WHERE employee_id = ?",
            (args.employee_id,),
        ).fetchone()
        return (str(row["user_id"]), True) if row is not None else (None, False)

    if tool is ToolName.DELETE_RECORD:
        assert isinstance(args, DeleteRecordArgs)
        if args.table == "customers":
            row = conn.execute(
                "SELECT owner_user_id AS owner FROM customers WHERE customer_id = ?",
                (args.record_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT created_by AS owner FROM tickets WHERE ticket_id = ?",
                (args.record_id,),
            ).fetchone()
        return (str(row["owner"]), True) if row is not None else (None, False)

    return (None, None)
