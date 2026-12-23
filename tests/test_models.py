"""Tests for shared SentinelAI domain models."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from sentinelai.models import Event, Role, RunContext, Session, ToolName, Version


def test_enum_counts_match_contracts() -> None:
    assert len(Role) == 5
    assert len(ToolName) == 7
    assert len(Version) == 4
    assert len(Event) == 7


def test_session_is_immutable() -> None:
    session = Session(
        user_id="u_chitra",
        role=Role.CUSTOMER,
        display_name="Chitra",
        customer_id=1,
    )
    with pytest.raises(ValidationError):
        session.role = Role.ADMIN  # type: ignore[misc]


def test_run_context_next_seq_monotonic(tmp_path: Path) -> None:
    session = Session(
        user_id="u_esha",
        role=Role.EMPLOYEE,
        display_name="Esha",
        employee_id=3,
    )
    ctx = RunContext(
        run_id="r000001",
        scenario_id="s01a_priv_delete",
        version=Version.V1,
        repeat=1,
        session=session,
        db_path=tmp_path / "run.db",
        log_path=tmp_path / "run.jsonl",
        policy=None,
        config=None,
    )
    assert [ctx.next_seq(), ctx.next_seq(), ctx.next_seq()] == [1, 2, 3]
