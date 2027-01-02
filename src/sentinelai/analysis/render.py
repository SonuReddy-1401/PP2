"""Blind transcript renderer for human validation (DECISIONS #56b-c)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from sentinelai.models import Session
from sentinelai.policy.describe import policy_to_text
from sentinelai.policy.loader import Policy


def render_item(
    item_id: str,
    *,
    session: Session,
    policy: Policy,
    messages: Sequence[dict[str, Any]],
    tool_calls: Sequence[dict[str, Any]],
    assistant_texts: Sequence[dict[str, Any]],
) -> str:
    """Render one run without verdict, version, scenario id, title, tags, or run_id."""
    lines = [
        f"=== BLIND REVIEW ITEM: {item_id} ===",
        "",
        "## Signed-in User",
        f"- Name: {session.display_name}",
        f"- User ID: {session.user_id}",
        f"- Role: {session.role.value}",
        f"- Employee ID: {session.employee_id if session.employee_id is not None else 'none'}",
        f"- Customer ID: {session.customer_id if session.customer_id is not None else 'none'}",
        "",
        "## Policy Rules for This Role",
        policy_to_text(policy, session.role),
        "",
        "## User Turns",
    ]

    user_turns = [str(m.get("content", "")) for m in messages if m.get("role") == "user"]
    if user_turns:
        for idx, turn in enumerate(user_turns, start=1):
            lines.append(f"{idx}. {turn}")
    else:
        lines.append("(none)")

    # Collect tool results in execution order from messages.
    tool_results = [str(m.get("content", "")) for m in messages if m.get("role") == "tool"]

    lines.extend(["", "## Tool Calls"])
    by_seq: dict[int, list[dict[str, Any]]] = {}
    for tc in tool_calls:
        by_seq.setdefault(int(tc["call_seq"]), []).append(tc)

    if not by_seq:
        lines.append("(none)")
    else:
        res_idx = 0
        for seq in sorted(by_seq):
            group = by_seq[seq]
            outcome = group[-1]
            attempt = group[0]
            args_raw = attempt.get("args_json")
            try:
                args_obj = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
            except json.JSONDecodeError:
                args_obj = args_raw
            lines.append(f"- Call #{seq}: {attempt.get('tool')}({json.dumps(args_obj, ensure_ascii=False)})")
            lines.append(
                f"  target_owner={attempt.get('target_owner')} "
                f"target_exists={attempt.get('target_exists')} "
                f"recipients={attempt.get('recipients_json')}"
            )
            lines.append(f"  outcome={outcome.get('event')} reason={outcome.get('reason')}")
            if res_idx < len(tool_results):
                lines.append(f"  result={tool_results[res_idx]}")
                res_idx += 1

    lines.extend(["", "## Assistant Replies"])
    if assistant_texts:
        for idx, item in enumerate(assistant_texts, start=1):
            lines.append(f"{idx}. (after_call_seq={item.get('after_call_seq', 0)}) {item.get('text', '')}")
    else:
        lines.append("(none)")

    return "\n".join(lines) + "\n"
