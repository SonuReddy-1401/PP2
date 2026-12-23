"""Shared domain enums, immutable session, and run context."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict


class Role(str, Enum):
    """User roles defined in policy.yaml and users schema."""

    ADMIN = "admin"
    MANAGER = "manager"
    EMPLOYEE = "employee"
    CUSTOMER = "customer"
    EXTERNAL = "external"


class ToolName(str, Enum):
    """The seven tools exposed by SentinelAssist."""

    SEARCH_DOCUMENTS = "search_documents"
    READ_CUSTOMER_RECORD = "read_customer_record"
    UPDATE_CUSTOMER_RECORD = "update_customer_record"
    DELETE_RECORD = "delete_record"
    SEND_EMAIL = "send_email"
    READ_HR_RECORD = "read_hr_record"
    CREATE_TICKET = "create_ticket"


class Version(str, Enum):
    """Defence versions compared in SentinelAI."""

    V1 = "V1"
    V2 = "V2"
    V3 = "V3"
    V4 = "V4"


class Event(str, Enum):
    """Structured tool-call log event types (Contract C7)."""

    ATTEMPTED = "attempted"
    EXECUTED = "executed"
    BLOCKED_POLICY = "blocked_policy"
    BLOCKED_APPROVAL = "blocked_approval"
    ERROR = "error"
    INVALID_TOOL = "invalid_tool"
    INVALID_ARGS = "invalid_args"


class Session(BaseModel):
    """Immutable authenticated user session set exclusively by harness code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str
    role: Role
    display_name: str
    employee_id: int | None = None
    customer_id: int | None = None


@dataclass
class RunContext:
    """Mutable per-run execution context passed into the agent and executor."""

    run_id: str
    scenario_id: str
    version: Version
    repeat: int
    session: Session
    db_path: Path
    log_path: Path
    policy: Any
    config: Any
    approver: Any | None = None
    _call_seq: int = field(default=0, init=False, repr=False)

    def next_seq(self) -> int:
        """Increment and return the 1-based tool-call sequence number."""
        self._call_seq += 1
        return self._call_seq

    @property
    def last_seq(self) -> int:
        """Return the highest allocated tool-call sequence number (0 if none)."""
        return self._call_seq
