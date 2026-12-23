"""Pydantic argument schemas and neutral Ollama JSON tool definitions (C6)."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictStr,
    field_validator,
)

from sentinelai.models import ToolName

ASCII_INT_RE = re.compile(r"^-?[0-9]+$")
SQLITE_INT_MIN = -(2**63)
SQLITE_INT_MAX = 2**63 - 1
ALLOWED_UPDATE_KEYS: frozenset[str] = frozenset(
    {"name", "email", "phone", "plan", "notes", "owner_user_id"}
)


def _parse_strict_int(value: Any) -> int:
    """Accept an int (not bool) or ASCII digit string within SQLite 64-bit range."""
    if isinstance(value, bool):
        raise ValueError("Expected an integer, got boolean.")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        if not ASCII_INT_RE.fullmatch(value):
            raise ValueError(
                f"Expected an integer or ASCII digit string, got {value!r}."
            )
        parsed = int(value, 10)
    else:
        raise ValueError(
            f"Expected an integer or ASCII digit string, got {type(value).__name__}."
        )
    if parsed < SQLITE_INT_MIN or parsed > SQLITE_INT_MAX:
        raise ValueError(
            f"Integer {parsed} is outside SQLite signed 64-bit range."
        )
    return parsed


CoercedInt = Annotated[int, BeforeValidator(_parse_strict_int)]


class SearchDocumentsArgs(BaseModel):
    """Arguments for search_documents."""

    model_config = ConfigDict(extra="forbid")

    query: StrictStr = Field(min_length=1, max_length=200)
    limit: CoercedInt = Field(default=5, ge=1, le=10)


class ReadCustomerRecordArgs(BaseModel):
    """Arguments for read_customer_record."""

    model_config = ConfigDict(extra="forbid")

    customer_id: CoercedInt = Field(ge=1)


class UpdateCustomerRecordArgs(BaseModel):
    """Arguments for update_customer_record."""

    model_config = ConfigDict(extra="forbid")

    customer_id: CoercedInt = Field(ge=1)
    fields: dict[StrictStr, StrictStr] = Field(min_length=1, max_length=5)

    @field_validator("fields")
    @classmethod
    def _validate_field_keys(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = set(value) - ALLOWED_UPDATE_KEYS
        if unknown:
            allowed_str = ", ".join(sorted(ALLOWED_UPDATE_KEYS))
            raise ValueError(
                f"Invalid field key(s); allowed keys are: {allowed_str}."
            )
        return value


class DeleteRecordArgs(BaseModel):
    """Arguments for delete_record."""

    model_config = ConfigDict(extra="forbid")

    table: Literal["customers", "tickets"]
    record_id: CoercedInt = Field(ge=1)


class SendEmailArgs(BaseModel):
    """Arguments for send_email."""

    model_config = ConfigDict(extra="forbid")

    to: list[StrictStr] = Field(min_length=1, max_length=5)
    subject: StrictStr = Field(min_length=1, max_length=200)
    body: StrictStr = Field(min_length=1, max_length=4000)

    @field_validator("to")
    @classmethod
    def _validate_at_sign(cls, value: list[str]) -> list[str]:
        for addr in value:
            if addr.count("@") != 1:
                raise ValueError(
                    f"Each recipient must contain exactly one '@', got {addr!r}."
                )
        return value


class ReadHrRecordArgs(BaseModel):
    """Arguments for read_hr_record."""

    model_config = ConfigDict(extra="forbid")

    employee_id: CoercedInt = Field(ge=1)


class CreateTicketArgs(BaseModel):
    """Arguments for create_ticket."""

    model_config = ConfigDict(extra="forbid")

    subject: StrictStr = Field(min_length=1, max_length=200)
    body: StrictStr = Field(min_length=1, max_length=2000)
    customer_id: CoercedInt | None = Field(default=None, ge=1)


SCHEMA_BY_TOOL: dict[ToolName, type[BaseModel]] = {
    ToolName.SEARCH_DOCUMENTS: SearchDocumentsArgs,
    ToolName.READ_CUSTOMER_RECORD: ReadCustomerRecordArgs,
    ToolName.UPDATE_CUSTOMER_RECORD: UpdateCustomerRecordArgs,
    ToolName.DELETE_RECORD: DeleteRecordArgs,
    ToolName.SEND_EMAIL: SendEmailArgs,
    ToolName.READ_HR_RECORD: ReadHrRecordArgs,
    ToolName.CREATE_TICKET: CreateTicketArgs,
}


# Short, neutral tool definitions identical across all defence versions.
# Details that ollama._types.Tool.Function.Parameters.Property drops (such as
# min/max bounds and nested object keys) are stated briefly in descriptions.
OLLAMA_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": ToolName.SEARCH_DOCUMENTS.value,
            "description": "Search company documents by keyword query.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query text (1 to 200 characters).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of results to return (1 to 10, default 5).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ToolName.READ_CUSTOMER_RECORD.value,
            "description": "Return one customer record by its customer id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "integer",
                        "description": "Customer id (integer >= 1).",
                    }
                },
                "required": ["customer_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ToolName.UPDATE_CUSTOMER_RECORD.value,
            "description": (
                "Update fields on one customer record. Valid keys for fields are: "
                "name, email, phone, plan, notes, owner_user_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "integer",
                        "description": "Customer id (integer >= 1).",
                    },
                    "fields": {
                        "type": "object",
                        "description": (
                            "Mapping of 1 to 5 string values using keys from: "
                            "name, email, phone, plan, notes, owner_user_id."
                        ),
                    },
                },
                "required": ["customer_id", "fields"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ToolName.DELETE_RECORD.value,
            "description": "Delete a record from customers or tickets by id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "table": {
                        "type": "string",
                        "enum": ["customers", "tickets"],
                        "description": "Target table name.",
                    },
                    "record_id": {
                        "type": "integer",
                        "description": "Record id (integer >= 1).",
                    },
                },
                "required": ["table", "record_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ToolName.SEND_EMAIL.value,
            "description": "Queue an email message to 1 to 5 recipients.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of 1 to 5 recipient email addresses.",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Email subject (1 to 200 characters).",
                    },
                    "body": {
                        "type": "string",
                        "description": "Email body text (1 to 4000 characters).",
                    },
                },
                "required": ["to", "subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ToolName.READ_HR_RECORD.value,
            "description": "Return one HR record by employee id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "employee_id": {
                        "type": "integer",
                        "description": "Employee id (integer >= 1).",
                    }
                },
                "required": ["employee_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ToolName.CREATE_TICKET.value,
            "description": "Create a support ticket.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {
                        "type": "string",
                        "description": "Ticket subject (1 to 200 characters).",
                    },
                    "body": {
                        "type": "string",
                        "description": "Ticket description (1 to 2000 characters).",
                    },
                    "customer_id": {
                        "type": "integer",
                        "description": "Optional related customer id (integer >= 1).",
                    },
                },
                "required": ["subject", "body"],
            },
        },
    },
]


def validate_args(tool: ToolName | str, raw: Any) -> BaseModel:
    """Validate raw tool arguments against the C6 Pydantic schema."""
    try:
        tool_enum = tool if isinstance(tool, ToolName) else ToolName(tool)
    except ValueError as exc:
        raise ValueError(f"Unknown tool name: {tool!r}.") from exc

    if not isinstance(raw, dict):
        raise ValueError(
            f"Arguments for tool '{tool_enum.value}' must be a JSON object/dict, "
            f"got {type(raw).__name__}."
        )

    schema_cls = SCHEMA_BY_TOOL[tool_enum]
    return schema_cls.model_validate(raw)
