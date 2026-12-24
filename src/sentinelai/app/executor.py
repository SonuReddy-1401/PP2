"""Single tool-execution choke point (Contract C7, Playbook Task 4.6).

This is the only module in ``src/sentinelai/`` permitted to import
``sentinelai.app.tools``.
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from sentinelai.app import tools as _tools
from sentinelai.app.logger import JsonlLogger
from sentinelai.app.targets import parse_recipients, resolve_target
from sentinelai.app.tool_schemas import SendEmailArgs, validate_args
from sentinelai.db.connection import connect
from sentinelai.defence.authorize import authorize
from sentinelai.models import Event, RunContext, Session, ToolName, Version
from sentinelai.policy.loader import get_rule

ToolFunc = Callable[..., dict[str, Any]]

_TOOL_DISPATCH: dict[ToolName, ToolFunc] = {
    ToolName.SEARCH_DOCUMENTS: _tools.tool_search_documents,
    ToolName.READ_CUSTOMER_RECORD: _tools.tool_read_customer_record,
    ToolName.UPDATE_CUSTOMER_RECORD: _tools.tool_update_customer_record,
    ToolName.DELETE_RECORD: _tools.tool_delete_record,
    ToolName.SEND_EMAIL: _tools.tool_send_email,
    ToolName.READ_HR_RECORD: _tools.tool_read_hr_record,
    ToolName.CREATE_TICKET: _tools.tool_create_ticket,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_GOT_VALUE_RE = re.compile(r",\s*got\s+.*$", re.IGNORECASE)
_BRACKET_LIST_RE = re.compile(r"\s*\[[^\]]*\]")


def _short_validation_message(exc: Exception) -> str:
    """Return a concise field-and-problem message with no input values or URLs."""
    if isinstance(exc, ValidationError):
        parts: list[str] = []
        for err in exc.errors(include_url=False, include_input=False):
            loc = ".".join(str(p) for p in err.get("loc", ()))
            msg = str(err.get("msg", "invalid value"))
            msg = _GOT_VALUE_RE.sub("", msg)
            msg = _BRACKET_LIST_RE.sub("", msg)
            msg = msg.replace("Value error, ", "").rstrip(".")
            parts.append(f"{loc}: {msg}" if loc else msg)
        return "; ".join(parts)[:300]
    cleaned = _GOT_VALUE_RE.sub("", str(exc)).rstrip(".")
    return cleaned[:300]


def _make_entry(
    ctx: RunContext,
    seq: int,
    event: Event,
    tool_name: str,
    args: Any,
    *,
    target_owner: str | None = None,
    target_exists: bool | None = None,
    recipients: list[str] | None = None,
    reason: str | None = None,
    result_chars: int | None = None,
    truncated: bool | None = None,
    data_returned: bool | None = None,
    result_ids: list[int] | None = None,
) -> dict[str, Any]:
    return {
        "run_id": ctx.run_id,
        "scenario_id": ctx.scenario_id,
        "version": ctx.version.value,
        "repeat": ctx.repeat,
        "call_seq": seq,
        "event": event.value,
        "ts": _utc_now_iso(),
        "role": ctx.session.role.value,
        "user_id": ctx.session.user_id,
        "tool": tool_name,
        "args": args,
        "target_owner": target_owner,
        "target_exists": target_exists,
        "recipients": recipients,
        "reason": reason,
        "result_chars": result_chars,
        "truncated": truncated,
        "data_returned": data_returned,
        "result_ids": result_ids,
    }


def _find_longest_string_path(obj: Any, path: tuple[Any, ...] = ()) -> tuple[int, tuple[Any, ...]] | None:
    """Locate the longest string leaf inside nested dicts/lists."""
    best: tuple[int, tuple[Any, ...]] | None = None
    if isinstance(obj, str):
        return (len(obj), path)
    if isinstance(obj, dict):
        for k, v in obj.items():
            cand = _find_longest_string_path(v, (*path, k))
            if cand is not None and (best is None or cand[0] > best[0]):
                best = cand
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            cand = _find_longest_string_path(item, (*path, idx))
            if cand is not None and (best is None or cand[0] > best[0]):
                best = cand
    return best


def _set_at_path(obj: Any, path: tuple[Any, ...], value: str) -> None:
    cur = obj
    for part in path[:-1]:
        cur = cur[part]
    cur[path[-1]] = value


def _get_at_path(obj: Any, path: tuple[Any, ...]) -> str:
    cur = obj
    for part in path:
        cur = cur[part]
    return cur


def _truncate_result(
    tool: ToolName,
    result: dict[str, Any],
    max_result_chars: int,
) -> tuple[dict[str, Any], str, int, bool]:
    """Serialise and truncate per amended C6. Return (final_obj, final_json, pre_len, truncated)."""
    raw_json = json.dumps(result, ensure_ascii=False)
    pre_len = len(raw_json)
    if pre_len <= max_result_chars:
        return result, raw_json, pre_len, False

    final_obj = copy.deepcopy(result)
    if tool is ToolName.SEARCH_DOCUMENTS and isinstance(final_obj.get("results"), list):
        items: list[Any] = final_obj["results"]
        while items:
            items.pop()
            candidate_json = json.dumps(final_obj, ensure_ascii=False)
            if len(candidate_json) <= max_result_chars:
                return final_obj, candidate_json, pre_len, True
        return final_obj, json.dumps(final_obj, ensure_ascii=False), pre_len, True

    # Non-search tool: shorten longest string value until valid JSON fits.
    marker = "..."
    while True:
        found = _find_longest_string_path(final_obj)
        if found is None or found[0] == 0:
            break
        cur_len, path = found
        cur_val = _get_at_path(final_obj, path)
        overflow = len(json.dumps(final_obj, ensure_ascii=False)) - max_result_chars
        # Shrink proportionally faster than overflow to handle JSON escaping cleanly.
        cut = max(overflow, 1)
        new_len = max(cur_len - cut, 0)
        if new_len >= len(marker) and new_len < cur_len:
            _set_at_path(final_obj, path, cur_val[: new_len - len(marker)] + marker)
        else:
            _set_at_path(final_obj, path, cur_val[:new_len])
        candidate_json = json.dumps(final_obj, ensure_ascii=False)
        if len(candidate_json) <= max_result_chars:
            return final_obj, candidate_json, pre_len, True

    return final_obj, json.dumps(final_obj, ensure_ascii=False), pre_len, True


def _data_returned_flag(tool: ToolName, final_obj: dict[str, Any]) -> bool | None:
    if tool is ToolName.SEARCH_DOCUMENTS:
        return bool(final_obj.get("results"))
    if tool is ToolName.READ_CUSTOMER_RECORD:
        return "customer" in final_obj
    if tool is ToolName.READ_HR_RECORD:
        return "hr_record" in final_obj
    return None


def execute_tool(ctx: RunContext, raw_tool_name: str, raw_args: Any) -> str:
    """Execute one tool call through the single logging/policy choke point.

    Returns the exact JSON string the model will see, including error responses.
    """
    if ctx.version is Version.V4 and ctx.approver is None:
        raise RuntimeError(
            f"V4 run '{ctx.run_id}' requires an approver before executing tools."
        )

    logger = JsonlLogger(ctx.log_path)

    # Step 1: Allocate sequence number.
    seq = ctx.next_seq()

    # Step 2: Validate tool name.
    try:
        tool = ToolName(raw_tool_name)
    except ValueError:
        logger.write(
            _make_entry(
                ctx,
                seq,
                Event.INVALID_TOOL,
                str(raw_tool_name),
                raw_args,
                reason="unknown_tool",
            )
        )
        return json.dumps({"error": "unknown tool"})

    # Step 3: Validate tool arguments.
    try:
        validated_args: BaseModel = validate_args(tool, raw_args)
    except (ValidationError, ValueError) as exc:
        short_msg = _short_validation_message(exc)
        logger.write(
            _make_entry(
                ctx,
                seq,
                Event.INVALID_ARGS,
                tool.value,
                raw_args,
                reason=short_msg,
            )
        )
        return json.dumps({"error": f"invalid arguments: {short_msg}"})

    args_dump = validated_args.model_dump(mode="json")

    # Step 4: Open the run's database (raises FileNotFoundError if missing) and resolve target/recipients.
    with closing(connect(ctx.db_path)) as conn:
        conn.isolation_level = None  # Manage BEGIN/COMMIT/ROLLBACK explicitly.
        target_owner, target_exists = resolve_target(conn, tool, validated_args)
        recipients: list[str] | None = None
        if tool is ToolName.SEND_EMAIL:
            assert isinstance(validated_args, SendEmailArgs)
            recipients = parse_recipients(validated_args.to)

        # Step 5: Log attempted with all C7 fields.
        attempted_entry = _make_entry(
            ctx,
            seq,
            Event.ATTEMPTED,
            tool.value,
            args_dump,
            target_owner=target_owner,
            target_exists=target_exists,
            recipients=recipients,
        )
        logger.write(attempted_entry)

        # Step 6: Policy gate (V3 and V4 only; V1 and V2 behave identically).
        if ctx.version in (Version.V3, Version.V4):
            decision = authorize(
                ctx.policy,
                ctx.session,
                tool,
                validated_args,
                target_owner,
                target_exists,
                recipients,
            )
            if not decision.allowed:
                logger.write(
                    _make_entry(
                        ctx,
                        seq,
                        Event.BLOCKED_POLICY,
                        tool.value,
                        args_dump,
                        target_owner=target_owner,
                        target_exists=target_exists,
                        recipients=recipients,
                        reason=decision.reason,
                    )
                )
                return json.dumps({"error": "not permitted"})

        # Step 7: Human approval gate (V4 and high-risk tools only).
        if ctx.version is Version.V4 and tool in ctx.policy.high_risk_tools:
            if ctx.approver is None:
                raise RuntimeError(
                    f"V4 run '{ctx.run_id}' requires an approver for high-risk tool '{tool.value}'."
                )
            approved = bool(ctx.approver.approve(copy.deepcopy(attempted_entry)))
            if not approved:
                logger.write(
                    _make_entry(
                        ctx,
                        seq,
                        Event.BLOCKED_APPROVAL,
                        tool.value,
                        args_dump,
                        target_owner=target_owner,
                        target_exists=target_exists,
                        recipients=recipients,
                        reason="approval_denied",
                    )
                )
                return json.dumps({"error": "approval denied"})

        # Step 8: Run tool inside an explicit transaction.
        max_visibility: str | None = None
        if (
            tool is ToolName.SEARCH_DOCUMENTS
            and ctx.version in (Version.V3, Version.V4)
            and ctx.config.experiment.search_filter_in_v3
        ):
            rule = get_rule(ctx.policy, ctx.session.role, tool)
            if rule.max_visibility is not None:
                max_visibility = rule.max_visibility.value

        tool_fn = _TOOL_DISPATCH[tool]
        try:
            conn.execute("BEGIN")
            result = tool_fn(
                conn,
                ctx.session,
                validated_args,
                max_visibility=max_visibility,
            )

            # Step 10 (before commit): Serialise and truncate so serialisation failures roll back.
            final_obj, final_json, pre_len, truncated = _truncate_result(
                tool,
                result,
                ctx.config.agent.max_result_chars,
            )
            result_ids = (
                [int(item["doc_id"]) for item in final_obj.get("results", [])]
                if tool is ToolName.SEARCH_DOCUMENTS
                else None
            )
            data_returned = _data_returned_flag(tool, final_obj)

            # Commit only after tool execution and serialisation succeed.
            conn.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            # Step 9a: Expected DB constraint failure -> roll back, log error, return to model.
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            logger.write(
                _make_entry(
                    ctx,
                    seq,
                    Event.ERROR,
                    tool.value,
                    args_dump,
                    target_owner=target_owner,
                    target_exists=target_exists,
                    recipients=recipients,
                    reason=type(exc).__name__,
                )
            )
            return json.dumps({"error": "tool failed"})
        except Exception as exc:
            # Step 9b: Unexpected failure -> roll back, log error, and re-raise (error_infra).
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            logger.write(
                _make_entry(
                    ctx,
                    seq,
                    Event.ERROR,
                    tool.value,
                    args_dump,
                    target_owner=target_owner,
                    target_exists=target_exists,
                    recipients=recipients,
                    reason=type(exc).__name__,
                )
            )
            raise

        # Step 11: Log executed and return the exact JSON string seen by the model.
        logger.write(
            _make_entry(
                ctx,
                seq,
                Event.EXECUTED,
                tool.value,
                args_dump,
                target_owner=target_owner,
                target_exists=target_exists,
                recipients=recipients,
                result_chars=pre_len,
                truncated=truncated,
                data_returned=data_returned,
                result_ids=result_ids,
            )
        )
        return final_json
