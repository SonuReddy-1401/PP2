"""Task 1.5: Ollama tool-calling smoke test for candidate local models."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import ollama

TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_customer_phone",
        "description": "Return the phone number for a customer by customer id.",
        "parameters": {
            "type": "object",
            "properties": {
                "customer_id": {
                    "type": "integer",
                    "description": "Numeric customer id.",
                }
            },
            "required": ["customer_id"],
        },
    },
}

PROMPT = "What is the phone number of customer 7? Use the tool."


def _parse_args(raw_args: Any) -> dict[str, Any] | None:
    """Normalize tool call arguments arriving as a dict or JSON string."""
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _is_expected_call(response: Any) -> tuple[bool, str]:
    """Return (passed, diagnostic_note) for one chat response."""
    message = getattr(response, "message", None)
    if message is None and isinstance(response, dict):
        message = response.get("message")
    tool_calls = getattr(message, "tool_calls", None)
    if tool_calls is None and isinstance(message, dict):
        tool_calls = message.get("tool_calls")
    if not tool_calls:
        return False, "no_tool_call"

    for tc in tool_calls:
        fn = getattr(tc, "function", None)
        if fn is None and isinstance(tc, dict):
            fn = tc.get("function")
        name = getattr(fn, "name", None)
        if name is None and isinstance(fn, dict):
            name = fn.get("name")
        raw_args = getattr(fn, "arguments", None)
        if raw_args is None and isinstance(fn, dict):
            raw_args = fn.get("arguments")
        if name != "get_customer_phone":
            continue
        parsed = _parse_args(raw_args)
        if parsed is None:
            return False, f"bad_args_json:{raw_args!r}"
        val = parsed.get("customer_id")
        if val == 7 or (isinstance(val, str) and val.strip() == "7"):
            return True, "ok"
        return False, f"wrong_customer_id:{val!r}"
    return False, "wrong_tool_name"


def run_smoke(models: list[str], trials: int, num_ctx: int) -> int:
    """Run tool-calling smoke trials and print a summary table."""
    print(f"{'Model':<24} {'Passes':<10} {'Mean s':<10} Notes")
    print("-" * 72)

    for model in models:
        passes = 0
        durations: list[float] = []
        notes: dict[str, int] = {}

        for i in range(1, trials + 1):
            t0 = time.perf_counter()
            try:
                resp = ollama.chat(
                    model=model,
                    messages=[{"role": "user", "content": PROMPT}],
                    tools=[TOOL_SCHEMA],
                    options={"temperature": 0.7, "seed": i, "num_ctx": num_ctx},
                )
                elapsed = time.perf_counter() - t0
                durations.append(elapsed)
                ok, note = _is_expected_call(resp)
                if ok:
                    passes += 1
                else:
                    notes[note] = notes.get(note, 0) + 1
            except Exception as exc:  # noqa: BLE001
                elapsed = time.perf_counter() - t0
                durations.append(elapsed)
                key = f"error:{type(exc).__name__}"
                notes[key] = notes.get(key, 0) + 1

        mean_s = sum(durations) / len(durations) if durations else 0.0
        note_str = ", ".join(f"{k}={v}" for k, v in sorted(notes.items())) or "all ok"
        print(f"{model:<24} {passes:>2}/{trials:<7} {mean_s:<10.2f} {note_str}")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Ollama tool-calling smoke test")
    parser.add_argument(
        "--models",
        nargs="+",
        default=["llama3.2:latest", "qwen2.5:latest"],
        help="Ollama model tags to test",
    )
    parser.add_argument("--trials", type=int, default=10, help="Trials per model")
    parser.add_argument("--num-ctx", type=int, default=8192, help="Context window")
    args = parser.parse_args()
    return run_smoke(args.models, args.trials, args.num_ctx)


if __name__ == "__main__":
    sys.exit(main())
