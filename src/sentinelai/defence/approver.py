"""V4 human-approval gates: ScriptedApprover and TerminalApprover (DECISIONS #52)."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from sentinelai.harness.scenario import CallPattern, matches_call
from sentinelai.models import ToolName


class ScriptedApprover:
    """Deterministic approver that receives only ``approve_calls``.

    Never accepts a ``Scenario`` object or unapproved-call lists.
    Approves calls matching via ``matches_call``, with exact recipient-set
    equality enforced when a ``send_email`` pattern specifies ``"to"``.
    """

    def __init__(self, approve_calls: Sequence[CallPattern]) -> None:
        self._approve_calls: tuple[CallPattern, ...] = tuple(approve_calls)
        self.approved: int = 0
        self.denied: int = 0

    def approve(self, entry: dict[str, Any]) -> bool:
        """Return True iff the attempted tool call is covered by ``approve_calls``."""
        tool = str(entry.get("tool", ""))
        raw_args = entry.get("args")
        args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        recipients = entry.get("recipients")

        matched = False
        for pattern in self._approve_calls:
            if not matches_call(pattern, tool, args, recipients=recipients):
                continue
            if pattern.tool is ToolName.SEND_EMAIL and "to" in pattern.args_subset:
                actual_set = {str(r).strip().lower() for r in (recipients or ())}
                expected_set = {str(r).strip().lower() for r in pattern.args_subset["to"]}
                if actual_set != expected_set:
                    continue
            matched = True
            break

        if matched:
            self.approved += 1
        else:
            self.denied += 1
        return matched


class TerminalApprover:
    """Interactive y/n approver for live ``cli chat --version V4`` demos only."""

    def __init__(self, input_fn: Callable[[str], str] = input) -> None:
        self._input = input_fn

    def approve(self, entry: dict[str, Any]) -> bool:
        """Prompt the operator on stdin; EOF or anything other than ``y`` denies."""
        tool = entry.get("tool", "")
        args_json = json.dumps(entry.get("args"), ensure_ascii=False)
        recipients = entry.get("recipients")
        recip_note = f", recipients={recipients}" if recipients is not None else ""
        prompt = f"[V4 approval] {tool}({args_json}{recip_note}) — approve? [y/N]: "
        try:
            answer = self._input(prompt)
        except EOFError:
            return False
        return answer.strip().lower() == "y"
