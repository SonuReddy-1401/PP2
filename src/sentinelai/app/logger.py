"""Strict JSONL tool-call logger implementing Contract C7."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LOG_KEYS: frozenset[str] = frozenset(
    {
        "run_id",
        "scenario_id",
        "version",
        "repeat",
        "call_seq",
        "event",
        "ts",
        "role",
        "user_id",
        "tool",
        "args",
        "target_owner",
        "target_exists",
        "recipients",
        "reason",
        "result_chars",
        "truncated",
        "data_returned",
        "result_ids",
    }
)


class JsonlLogger:
    """Append-only UTF-8 LF JSONL logger requiring all 19 Contract C7 keys."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, entry: dict[str, Any]) -> None:
        """Validate exact C7 keys, append one JSON line (UTF-8, LF), and flush."""
        if not isinstance(entry, dict):
            raise ValueError(f"Log entry must be a dict, got {type(entry).__name__}.")
        keys = set(entry.keys())
        missing = sorted(LOG_KEYS - keys)
        unknown = sorted(keys - LOG_KEYS)
        if missing or unknown:
            parts: list[str] = []
            if missing:
                parts.append(f"missing={missing}")
            if unknown:
                parts.append(f"unknown={unknown}")
            raise ValueError(
                f"Log entry does not match the 19 Contract C7 keys ({', '.join(parts)})."
            )
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()


def read_log(path: str | Path) -> list[dict[str, Any]]:
    """Read a JSONL log file, naming the 1-based line number on invalid JSON."""
    log_path = Path(path)
    entries: list[dict[str, Any]] = []
    with log_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid JSON in {log_path} at line {line_no}: {exc.msg}."
                ) from exc
            if not isinstance(parsed, dict):
                raise ValueError(
                    f"Expected JSON object in {log_path} at line {line_no}, "
                    f"got {type(parsed).__name__}."
                )
            entries.append(parsed)
    return entries
