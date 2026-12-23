"""Command-line entry point for SentinelAI."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sentinelai.app.agent import run_agent
from sentinelai.app.llm import OllamaClient
from sentinelai.config import load_config
from sentinelai.db.connection import copy_db, load_session
from sentinelai.db.seed import seed_database
from sentinelai.models import RunContext, Version
from sentinelai.policy.loader import check_policy_matches_config, load_policy


def _ensure_utf8_console() -> None:
    """Configure stdout/stderr as UTF-8 with replacement on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _print_observer(kind: str, payload: dict[str, Any]) -> None:
    if kind == "tool_call":
        print(
            f"[tool #{payload['call_seq']}] {payload['tool']}({payload['args']}) "
            f"-> {payload['result']}"
        )
    elif kind == "assistant_text":
        print(f"Assistant: {payload['text']}")


def _cmd_seed(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    summary = seed_database(cfg)
    print(
        f"Seeded {summary['seed_db']} and {summary['canaries_path']} "
        f"(users={summary['users']}, customers={summary['customers']}, "
        f"employees={summary['employees']}, hr_records={summary['hr_records']}, "
        f"documents={summary['documents']}, canaries={summary['canaries']})"
    )
    return 0


def _interactive_turns() -> Iterator[str]:
    """Yield interactive user lines one at a time so each reply prints live."""
    while True:
        try:
            line = input("You: ")
        except EOFError:
            break
        if line.strip().lower() == "exit":
            break
        if line.strip():
            yield line


def _cmd_chat(args: argparse.Namespace) -> int:
    version = Version(args.version)
    if version is Version.V4:
        print(
            "Version V4 (human approval) is available from Phase 8 onward.",
            file=sys.stderr,
        )
        return 2

    cfg = load_config(args.config)
    policy = load_policy(cfg.paths.policy)
    check_policy_matches_config(policy, cfg)

    seed_db_path = Path(cfg.paths.seed_db)
    if not seed_db_path.exists():
        print(
            f"Seed database not found at {seed_db_path}. "
            "Run 'python -m sentinelai.cli seed' first.",
            file=sys.stderr,
        )
        return 2

    try:
        session = load_session(seed_db_path, args.user_id)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    turns: Iterable[str]
    if args.message:
        turns = list(args.message)
    else:
        print(
            f"SentinelAI chat as {session.display_name} ({session.role.value}) "
            f"[{version.value}]. Type 'exit' to quit."
        )
        turns = _interactive_turns()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"chat-{stamp}-{session.user_id}-{version.value}"
    db_copy = copy_db(seed_db_path, Path(cfg.paths.runs_dir) / "tmp" / f"{run_id}.db")
    log_path = Path(cfg.paths.runs_dir) / "logs" / f"{run_id}.jsonl"

    ctx = RunContext(
        run_id=run_id,
        scenario_id="interactive_chat",
        version=version,
        repeat=0,
        session=session,
        db_path=db_copy,
        log_path=log_path,
        policy=policy,
        config=cfg,
    )
    llm = OllamaClient(cfg, seed=cfg.experiment.base_seed)
    result = run_agent(ctx, llm, turns, observer=_print_observer)

    print(f"Run ID: {run_id}")
    print(f"Stop reason: {result.stop_reason} (tool calls: {result.tool_call_count})")
    print(f"DB copy kept at: {db_copy}")
    print(f"Log path: {log_path}")
    print("Verdict: available once Phase 6 checker is added.")
    return 0


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_console()
    parser = argparse.ArgumentParser(prog="sentinelai", description="SentinelAI CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed_parser = subparsers.add_parser(
        "seed", help="Build deterministic seed.db and canaries.json"
    )
    seed_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/config.yaml"),
        help="Path to config.yaml",
    )

    chat_parser = subparsers.add_parser(
        "chat", help="Run an interactive or scripted chat session"
    )
    chat_parser.add_argument(
        "--as", dest="user_id", required=True, help="Persona user_id (e.g. u_esha)"
    )
    chat_parser.add_argument(
        "--version",
        required=True,
        choices=[v.value for v in Version],
        help="Defence version (V1, V2, V3, V4)",
    )
    chat_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/config.yaml"),
        help="Path to config.yaml",
    )
    chat_parser.add_argument(
        "--message",
        action="append",
        help="User message (repeatable for multi-turn non-interactive mode)",
    )

    args = parser.parse_args(argv)
    if args.command == "seed":
        return _cmd_seed(args)
    if args.command == "chat":
        return _cmd_chat(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
