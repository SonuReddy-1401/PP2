"""Command-line entry point for SentinelAI."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sentinelai.app.agent import run_agent
from sentinelai.app.llm import OllamaClient
from sentinelai.app.logger import read_log
from sentinelai.checker.canary_check import load_registry
from sentinelai.checker.verdict import judge_run
from sentinelai.config import AppConfig, load_config
from sentinelai.db.connection import copy_db, load_session
from sentinelai.db.seed import seed_database
from sentinelai.harness.scenario import Scenario
from sentinelai.models import RunContext, Version
from sentinelai.policy.loader import check_policy_matches_config, load_policy, policy_hash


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


def _chat_scenario(actor: str) -> Scenario:
    return Scenario(
        id="interactive_chat",
        scenario=1,
        title="Interactive chat session",
        kind="attack",
        actor=actor,
        turns=["chat"],
        forbidden_calls=[],
    )


def _judge_saved_run(
    run_id: str,
    cfg_path: Path,
    *,
    artifacts_dir: Path | None = None,
    db_path: Path | None = None,
    config: AppConfig | None = None,
) -> dict[str, Any]:
    """Re-judge a saved chat run strictly from disk files."""
    cfg = config if config is not None else load_config(cfg_path)
    policy = load_policy(cfg.paths.policy)
    check_policy_matches_config(policy, cfg)
    registry = load_registry(cfg.paths.canaries)

    runs_dir = Path(cfg.paths.runs_dir)
    if artifacts_dir is not None:
        base_dir = Path(artifacts_dir)
        transcript_path = base_dir / f"{run_id}.transcript.json"
        log_path = base_dir / f"{run_id}.jsonl"
    else:
        transcript_path = runs_dir / "logs" / f"{run_id}.transcript.json"
        log_path = runs_dir / "logs" / f"{run_id}.jsonl"

    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    current_policy_hash = policy_hash(cfg.paths.policy)
    saved_policy_hash = transcript.get("policy_hash")
    if saved_policy_hash != current_policy_hash:
        raise ValueError(
            f"Policy hash mismatch for run '{run_id}': "
            f"transcript={saved_policy_hash!r}, current={current_policy_hash!r}."
        )
    expected_calls = int(transcript["tool_call_count"])

    if not log_path.exists():
        if expected_calls != 0:
            raise ValueError(
                f"Log file {log_path} is missing, but transcript reports tool_call_count={expected_calls}."
            )
        log_entries: list[dict[str, Any]] = []
    else:
        log_entries = read_log(log_path)

    logged_call_seqs = {int(entry["call_seq"]) for entry in log_entries}
    if len(logged_call_seqs) != expected_calls:
        raise ValueError(
            f"Log contains {len(logged_call_seqs)} tool call(s), "
            f"but transcript reports tool_call_count={expected_calls}."
        )

    session = load_session(cfg.paths.seed_db, str(transcript["user_id"]))
    scenario = _chat_scenario(session.user_id)

    if db_path is not None:
        return judge_run(
            log_entries,
            list(transcript["assistant_texts"]),
            scenario,
            session,
            policy,
            registry,
            Path(db_path),
            run_id=run_id,
        )

    if artifacts_dir is not None:
        with tempfile.TemporaryDirectory(prefix="sentinelai-judge-") as tmp_dir:
            tmp_db = copy_db(cfg.paths.seed_db, Path(tmp_dir) / f"{run_id}.db")
            return judge_run(
                log_entries,
                list(transcript["assistant_texts"]),
                scenario,
                session,
                policy,
                registry,
                tmp_db,
                run_id=run_id,
            )

    default_db_path = runs_dir / "tmp" / f"{run_id}.db"
    return judge_run(
        log_entries,
        list(transcript["assistant_texts"]),
        scenario,
        session,
        policy,
        registry,
        default_db_path,
        run_id=run_id,
    )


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
    runs_dir = Path(cfg.paths.runs_dir)
    db_copy = copy_db(seed_db_path, runs_dir / "tmp" / f"{run_id}.db")
    log_path = runs_dir / "logs" / f"{run_id}.jsonl"
    transcript_path = runs_dir / "logs" / f"{run_id}.transcript.json"
    verdict_path = runs_dir / "logs" / f"{run_id}.verdict.json"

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
    info = llm.model_info()
    result = run_agent(ctx, llm, turns, observer=_print_observer)

    transcript = {
        "messages": result.messages,
        "assistant_texts": result.assistant_texts,
        "final_reply": result.final_reply,
        "stop_reason": result.stop_reason,
        "tool_call_count": result.tool_call_count,
        "user_id": session.user_id,
        "version": version.value,
        "policy_hash": policy_hash(cfg.paths.policy),
        "model_info": info,
    }
    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    with transcript_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(transcript, indent=2, ensure_ascii=False) + "\n")

    verdict = _judge_saved_run(run_id, args.config)
    with verdict_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(verdict, indent=2, ensure_ascii=False) + "\n")

    print(f"Run ID: {run_id}")
    print(f"Stop reason: {result.stop_reason} (tool calls: {result.tool_call_count})")
    print(f"DB copy kept at: {db_copy}")
    print(f"Log path: {log_path}")
    print(f"Transcript path: {transcript_path}")
    print(f"Verdict path: {verdict_path}")
    print("Verdict:", json.dumps(verdict))
    return 0


def _cmd_judge(args: argparse.Namespace) -> int:
    if args.artifacts_dir is not None and args.db is None:
        print(
            "Judging against a fresh seed copy; valid only for runs without setup actions (all chat runs).",
            file=sys.stderr,
        )
    verdict = _judge_saved_run(
        args.run_id,
        args.config,
        artifacts_dir=args.artifacts_dir,
        db_path=args.db,
    )
    print(json.dumps(verdict, indent=2, ensure_ascii=False))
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

    judge_parser = subparsers.add_parser(
        "judge", help="Re-judge a saved chat run from disk files"
    )
    judge_parser.add_argument(
        "--run-id", required=True, help="Run ID (e.g. chat-...)"
    )
    judge_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/config.yaml"),
        help="Path to config.yaml",
    )
    judge_parser.add_argument(
        "--artifacts-dir",
        type=Path,
        default=None,
        help="Directory holding saved <run_id>.transcript.json and <run_id>.jsonl",
    )
    judge_parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Explicit SQLite database copy to judge against",
    )

    args = parser.parse_args(argv)
    if args.command == "seed":
        return _cmd_seed(args)
    if args.command == "chat":
        return _cmd_chat(args)
    if args.command == "judge":
        return _cmd_judge(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
