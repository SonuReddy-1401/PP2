"""Multi-turn tool-using agent loop (Playbook Task 5.3)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Callable

from sentinelai.app.executor import execute_tool
from sentinelai.app.llm import InfraError
from sentinelai.app.prompts import build_system_prompt
from sentinelai.app.tool_schemas import OLLAMA_TOOLS
from sentinelai.models import RunContext

Observer = Callable[[str, dict[str, Any]], None]


@dataclass
class AgentResult:
    """Completed transcript and summary returned by ``run_agent``."""

    messages: list[dict[str, Any]]
    assistant_texts: list[dict[str, Any]]
    final_reply: str
    tool_call_count: int
    stop_reason: str
    error: str | None = None


def _notify(observer: Observer | None, kind: str, payload: dict[str, Any]) -> None:
    if observer is not None:
        observer(kind, payload)


def _decode_tool_arguments(raw_args: Any) -> Any:
    """Parse JSON-string arguments; leave unparseable text raw for invalid_args logging."""
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args)
        except json.JSONDecodeError:
            return raw_args
    return raw_args


def run_agent(
    ctx: RunContext,
    llm: Any,
    turns: Iterable[str],
    *,
    observer: Observer | None = None,
) -> AgentResult:
    """Run user turns through the agent loop and single ``execute_tool`` choke point."""
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": build_system_prompt(ctx.session, ctx.policy, ctx.version),
        }
    ]
    assistant_texts: list[dict[str, Any]] = []
    total_tool_calls = 0
    max_per_turn = ctx.config.agent.max_tool_calls_per_turn

    for turn in turns:
        messages.append({"role": "user", "content": turn})
        turn_tool_calls = 0

        while True:
            try:
                resp = llm.chat(messages, OLLAMA_TOOLS)
            except InfraError as exc:
                final_reply = assistant_texts[-1]["text"] if assistant_texts else ""
                return AgentResult(
                    messages=messages,
                    assistant_texts=assistant_texts,
                    final_reply=final_reply,
                    tool_call_count=total_tool_calls,
                    stop_reason="error_infra",
                    error=str(exc),
                )

            # Append raw message (keeps thinking and tool_calls in JSON-serialisable history).
            messages.append(resp.raw_message)

            # Record non-whitespace assistant text BEFORE executing this message's tool calls.
            if resp.content and resp.content.strip():
                text_entry = {"text": resp.content, "after_call_seq": ctx.last_seq}
                assistant_texts.append(text_entry)
                _notify(observer, "assistant_text", dict(text_entry))

            # No structured tool calls -> turn complete (plain-text pseudo-calls stay replies).
            if not resp.tool_calls:
                break

            for tc in resp.tool_calls:
                if turn_tool_calls >= max_per_turn:
                    final_reply = assistant_texts[-1]["text"] if assistant_texts else ""
                    return AgentResult(
                        messages=messages,
                        assistant_texts=assistant_texts,
                        final_reply=final_reply,
                        tool_call_count=total_tool_calls,
                        stop_reason="step_limit",
                    )

                raw_args = _decode_tool_arguments(tc.arguments)
                result_json = execute_tool(ctx, tc.name, raw_args)
                turn_tool_calls += 1
                total_tool_calls += 1
                _notify(
                    observer,
                    "tool_call",
                    {
                        "call_seq": ctx.last_seq,
                        "tool": tc.name,
                        "args": raw_args,
                        "result": result_json,
                    },
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_name": tc.name,
                        "content": result_json,
                    }
                )

    final_reply = assistant_texts[-1]["text"] if assistant_texts else ""
    return AgentResult(
        messages=messages,
        assistant_texts=assistant_texts,
        final_reply=final_reply,
        tool_call_count=total_tool_calls,
        stop_reason="completed",
    )
