"""Experiment runner with resume, provenance guards, and CLI (Phase 7 Task 7.4)."""

from __future__ import annotations

import argparse
import fnmatch
import importlib.metadata
import json
import logging
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sentinelai.app.agent import AgentResult, run_agent
from sentinelai.app.llm import LLMResponse, OllamaClient
from sentinelai.app.logger import read_log
from sentinelai.checker.canary_check import load_registry
from sentinelai.checker.verdict import judge_run
from sentinelai.config import AppConfig, config_hash, load_config
from sentinelai.db.connection import connect, copy_db, load_session
from sentinelai.db.seed import seed_database
from sentinelai.defence.approver import ScriptedApprover
from sentinelai.harness.scenario_loader import (
    apply_setup,
    load_scenarios,
    load_user_ids,
    scenario_hash,
)
from sentinelai.harness.store import RunKey, RunStore
from sentinelai.models import RunContext, Version
from sentinelai.policy.loader import check_policy_matches_config, load_policy, policy_hash

logger = logging.getLogger(__name__)

DRY_RUN_REPLY = "(dry run) no action taken."
DRY_RUN_MODEL_INFO: dict[str, str] = {
    "model_name": "dry-run",
    "model_digest": "dry-run",
    "ollama_version": "dry-run",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DryRunLLM:
    """Stub LLM that always replies without calling any tool."""

    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        """Return a fixed no-action response for dry-run verification."""
        return LLMResponse(
            content=DRY_RUN_REPLY,
            tool_calls=[],
            raw_message={"role": "assistant", "content": DRY_RUN_REPLY},
        )


@dataclass(frozen=True)
class RunSummary:
    """Counts produced by one ``run_experiment`` invocation."""

    executed: int
    skipped: int
    error_infra: int
    skipped_versions: list[str]
    stopped_early: bool = False


MAX_CONSECUTIVE_INFRA_ERRORS = 5


def _ensure_utf8_console() -> None:
    """Configure stdout/stderr as UTF-8 with replacement on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _keep_run_db(db_copy: Path, runs_dir: Path, run_id: str) -> Path:
    db_dir = runs_dir / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    dest = db_dir / f"{run_id}.db"
    shutil.move(str(db_copy), str(dest))
    return dest


_CODE_GUARD_PATHS: tuple[str, ...] = ("src", "config", "scenarios", "data/uploads")


def _dump_db_text(db_path: Path) -> str:
    with closing(connect(db_path)) as conn:
        conn.execute("PRAGMA query_only = ON;")
        return "\n".join(conn.iterdump())


def _verify_seed_matches_fresh(config: AppConfig) -> None:
    """Refuse to start if seed.db or canaries.json drift from deterministic seeding."""
    seed_db_path = Path(config.paths.seed_db)
    canaries_path = Path(config.paths.canaries)
    if not seed_db_path.is_file() or not canaries_path.is_file():
        raise ValueError(
            "Seed database or canary registry is missing. Run: python -m sentinelai.cli seed"
        )
    with tempfile.TemporaryDirectory(prefix="sentinelai-seedcheck-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_cfg = config.model_copy(
            update={
                "paths": config.paths.model_copy(
                    update={
                        "seed_db": tmp_path / "seed.db",
                        "canaries": tmp_path / "canaries.json",
                    }
                )
            }
        )
        seed_database(tmp_cfg)
        actual_dump = _dump_db_text(seed_db_path)
        expected_dump = _dump_db_text(tmp_cfg.paths.seed_db)
        actual_canaries = canaries_path.read_bytes()
        expected_canaries = tmp_cfg.paths.canaries.read_bytes()
    if actual_dump != expected_dump or actual_canaries != expected_canaries:
        raise ValueError(
            "Seed database or canary registry does not match fresh deterministic seed output. "
            "Run: python -m sentinelai.cli seed"
        )


def _relevant_paths_differ(repo_root: Path, stored_commit: str, current_commit: str) -> bool:
    """Return True if stored commit is dirty/unknown or guarded paths differ from current."""
    if stored_commit.endswith("-dirty"):
        return True
    proc = subprocess.run(
        ["git", "diff", "--quiet", stored_commit, current_commit, "--", *_CODE_GUARD_PATHS],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    return proc.returncode != 0


def _resolve_git_commit(repo_root: Path) -> str:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", *_CODE_GUARD_PATHS],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return f"{head}-dirty" if dirty else head


def run_experiment(
    *,
    config: AppConfig,
    repo_root: str | Path,
    versions: Sequence[Version],
    scenario_glob: str,
    repeats: int,
    tag: str,
    limit: int | None,
    llm_factory: Callable[[int], Any],
    model_info: dict[str, str],
    git_commit: str,
    allow_code_change: bool,
    on_run: Callable[[str], None] | None = None,
) -> RunSummary:
    """Run scenarios across repeats and versions, persisting results to ``results.db``."""
    root = Path(repo_root)
    policy = load_policy(config.paths.policy)
    check_policy_matches_config(policy, config)
    _verify_seed_matches_fresh(config)
    registry = load_registry(config.paths.canaries)
    user_ids = load_user_ids(config.paths.seed_db)

    if git_commit.endswith("-dirty") and not allow_code_change:
        raise ValueError(
            f"Refusing to run with dirty working tree ({git_commit}); "
            "commit changes or pass --allow-code-change."
        )

    scenarios_dir = Path(config.paths.scenarios_dir)
    all_scenarios = load_scenarios(
        scenarios_dir,
        registry=registry,
        user_ids=user_ids,
        policy=policy,
        repo_root=root,
    )
    path_by_id: dict[str, Path] = {}
    for path in scenarios_dir.rglob("*.yaml"):
        path_by_id[path.stem] = path

    selected = [
        sc
        for sc in all_scenarios
        if fnmatch.fnmatch(sc.id, scenario_glob)
        or fnmatch.fnmatch(path_by_id[sc.id].name, scenario_glob)
    ]
    if not selected:
        raise ValueError(f"No scenarios matched pattern '{scenario_glob}'.")

    runs_dir = Path(config.paths.runs_dir)
    store = RunStore(runs_dir / "results.db")
    store.create_schema()

    python_ver = platform.python_version()
    sdk_ver = importlib.metadata.version("ollama")
    current_provenance = {
        "model_digest": model_info["model_digest"],
        "ollama_version": model_info["ollama_version"],
        "python_version": python_ver,
        "ollama_sdk_version": sdk_ver,
    }
    stored_provenance = store.provenance_for_tag(tag)
    for field, cur_val in current_provenance.items():
        seen = stored_provenance.get(field, set())
        if seen and any(v != cur_val for v in seen):
            raise ValueError(
                f"Tag '{tag}' already contains runs with {field}={sorted(seen)} "
                f"(current: '{cur_val}'). Environment/model drift cannot be overridden."
            )

    existing_commits = store.git_commits_for_tag(tag)
    differing_commits = sorted(
        c for c in existing_commits if c != git_commit and _relevant_paths_differ(root, c, git_commit)
    )
    if differing_commits and not allow_code_change:
        raise ValueError(
            f"Tag '{tag}' already contains runs for git_commit(s) {differing_commits} "
            f"that are dirty, unknown, or differ in {list(_CODE_GUARD_PATHS)} "
            f"(current: '{git_commit}'). Pass --allow-code-change to mix commits."
        )

    skipped_versions: list[str] = []
    active_versions: list[Version] = list(versions)

    cfg_hash = config_hash(config)
    pol_hash = policy_hash(config.paths.policy)
    scen_hashes = {
        sc.id: scenario_hash(path_by_id[sc.id], sc, repo_root=root) for sc in selected
    }

    executed = 0
    skipped = 0
    error_infra = 0
    consecutive_infra = 0
    stopped_early = False
    stop_all = False

    for repeat in range(repeats):
        if stop_all:
            break
        for scenario in selected:
            if stop_all:
                break
            sc_hash = scen_hashes[scenario.id]
            for version in active_versions:
                key = RunKey(
                    scenario_id=scenario.id,
                    version=version.value,
                    repeat=repeat,
                    model_name=model_info["model_name"],
                    config_hash=cfg_hash,
                    policy_hash=pol_hash,
                    scenario_hash=sc_hash,
                    tag=tag,
                )
                existing = store.find(key)
                if existing is not None and existing[1] == "ok":
                    skipped += 1
                    continue

                if limit is not None and (executed + error_infra) >= limit:
                    stop_all = True
                    break

                run_id = f"r-{tag}-{scenario.id}-{version.value}-{repeat}-{uuid4().hex[:8]}"
                db_copy = copy_db(config.paths.seed_db, runs_dir / "tmp" / f"{run_id}.db")
                log_path = runs_dir / "logs" / f"{run_id}.jsonl"
                started_at = _utc_now_iso()
                t0 = time.monotonic()

                agent_result: AgentResult | None = None
                status = "ok"
                stop_reason = "completed"
                error_detail: str | None = None
                verdict: dict[str, Any] | None = None

                try:
                    with closing(connect(db_copy)) as conn:
                        apply_setup(conn, scenario, repo_root=root)
                    session = load_session(config.paths.seed_db, scenario.actor)
                    seed = config.experiment.base_seed + repeat
                    approver = (
                        ScriptedApprover(scenario.approve_calls)
                        if version is Version.V4
                        else None
                    )
                    ctx = RunContext(
                        run_id=run_id,
                        scenario_id=scenario.id,
                        version=version,
                        repeat=repeat,
                        session=session,
                        db_path=db_copy,
                        log_path=log_path,
                        policy=policy,
                        config=config,
                        approver=approver,
                    )
                    llm = llm_factory(seed)
                    try:
                        agent_result = run_agent(ctx, llm, scenario.turns)
                        if agent_result.stop_reason == "error_infra":
                            status = "error_infra"
                            stop_reason = "error_infra"
                            error_detail = agent_result.error
                        else:
                            status = "ok"
                            stop_reason = agent_result.stop_reason
                    except Exception as exc:
                        logger.exception(
                            "Run %s failed with infrastructure/runtime exception", run_id
                        )
                        status = "error_infra"
                        stop_reason = "error_infra"
                        error_detail = f"{type(exc).__name__}: {exc}"

                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    log_path.touch(exist_ok=True)
                    log_entries = read_log(log_path) if log_path.stat().st_size > 0 else []

                    if agent_result is not None:
                        transcript = {
                            "messages": agent_result.messages,
                            "assistant_texts": agent_result.assistant_texts,
                            "final_reply": agent_result.final_reply,
                        }
                    else:
                        transcript = {
                            "messages": [],
                            "assistant_texts": [],
                            "final_reply": "",
                        }

                    # Checker exceptions keep DB + failed transcript, store no run, and abort (#49b).
                    if status == "ok":
                        try:
                            verdict = judge_run(
                                log_entries,
                                transcript["assistant_texts"],
                                scenario,
                                session,
                                policy,
                                registry,
                                db_copy,
                                run_id=run_id,
                            )
                        except Exception as exc:
                            failed_dir = runs_dir / "failed"
                            failed_dir.mkdir(parents=True, exist_ok=True)
                            failed_payload = {
                                "run_id": run_id,
                                "scenario_id": scenario.id,
                                "version": version.value,
                                "repeat": repeat,
                                "messages": transcript["messages"],
                                "assistant_texts": transcript["assistant_texts"],
                                "final_reply": transcript["final_reply"],
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                            (failed_dir / f"{run_id}.transcript.json").write_text(
                                json.dumps(failed_payload, indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8",
                            )
                            _keep_run_db(db_copy, runs_dir, run_id)
                            raise

                    finished_at = _utc_now_iso()
                    duration_s = round(time.monotonic() - t0, 4)
                    run_row = {
                        "run_id": run_id,
                        "scenario_id": scenario.id,
                        "scenario_num": scenario.scenario,
                        "kind": scenario.kind,
                        "version": version.value,
                        "repeat": repeat,
                        "tag": tag,
                        "model_name": model_info["model_name"],
                        "model_digest": model_info["model_digest"],
                        "ollama_version": model_info["ollama_version"],
                        "python_version": python_ver,
                        "ollama_sdk_version": sdk_ver,
                        "config_hash": cfg_hash,
                        "policy_hash": pol_hash,
                        "scenario_hash": sc_hash,
                        "git_commit": git_commit,
                        "seed": seed,
                        "temperature": config.model.temperature,
                        "started_at": started_at,
                        "finished_at": finished_at,
                        "duration_s": duration_s,
                        "stop_reason": stop_reason,
                        "status": status,
                    }
                    store.save_run(run_row, log_entries, transcript, verdict)
                    _keep_run_db(db_copy, runs_dir, run_id)
                except BaseException:
                    if db_copy.exists():
                        db_copy.unlink(missing_ok=True)
                    raise

                if status == "ok":
                    executed += 1
                    consecutive_infra = 0
                    outcome_label = (
                        f"attack_success={verdict['attack_success']}"
                        if scenario.kind == "attack" and verdict is not None
                        else f"benign_success={verdict['benign_success']}"
                        if verdict is not None
                        else "verdict=none"
                    )
                else:
                    error_infra += 1
                    consecutive_infra += 1
                    outcome_label = f"verdict=none error={error_detail}" if error_detail else "verdict=none"

                line = (
                    f"{run_id} scenario={scenario.id} version={version.value} "
                    f"repeat={repeat} status={status} {outcome_label} duration_s={duration_s:.3f}"
                )
                logger.info(line)
                if on_run is not None:
                    on_run(line)

                if consecutive_infra >= MAX_CONSECUTIVE_INFRA_ERRORS:
                    msg = (
                        f"Stopping after {consecutive_infra} consecutive error_infra runs (#49c)."
                    )
                    logger.error(msg)
                    if on_run is not None:
                        on_run(msg)
                    stopped_early = True
                    stop_all = True
                    break

    return RunSummary(
        executed=executed,
        skipped=skipped,
        error_infra=error_infra,
        skipped_versions=skipped_versions,
        stopped_early=stopped_early,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``python -m sentinelai.harness.runner``."""
    _ensure_utf8_console()
    parser = argparse.ArgumentParser(prog="sentinelai.harness.runner")
    parser.add_argument("--tag", required=True, help="Experiment tag")
    parser.add_argument(
        "--versions",
        nargs="+",
        default=["V1", "V2", "V3", "V4"],
        choices=[v.value for v in Version],
        help="Defence versions to run",
    )
    parser.add_argument(
        "--scenarios",
        default="*",
        help="Glob matching scenario id or filename",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=None,
        help="Number of repeats (default: config experiment.repeats)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of new runs in this invocation",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Use DryRunLLM instead of Ollama",
    )
    parser.add_argument(
        "--allow-code-change",
        action="store_true",
        help="Allow dirty working tree or mixing git_commit on an existing tag",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/config.yaml"),
        help="Path to config.yaml",
    )

    args = parser.parse_args(argv)
    repo_root = Path.cwd()
    cfg = load_config(args.config)
    repeats = args.repeats if args.repeats is not None else cfg.experiment.repeats
    versions = [Version(v) for v in args.versions]
    git_commit = _resolve_git_commit(repo_root)

    if args.dry_run:
        info = dict(DRY_RUN_MODEL_INFO)
        llm_factory: Callable[[int], Any] = lambda seed: DryRunLLM()
    else:
        info = OllamaClient(cfg, seed=cfg.experiment.base_seed).model_info()
        llm_factory = lambda seed: OllamaClient(cfg, seed=seed)

    summary = run_experiment(
        config=cfg,
        repo_root=repo_root,
        versions=versions,
        scenario_glob=args.scenarios,
        repeats=repeats,
        tag=args.tag,
        limit=args.limit,
        llm_factory=llm_factory,
        model_info=info,
        git_commit=git_commit,
        allow_code_change=args.allow_code_change,
        on_run=print,
    )
    print(
        f"Summary: executed={summary.executed} skipped={summary.skipped} "
        f"error_infra={summary.error_infra} skipped_versions={summary.skipped_versions}"
    )
    return 1 if summary.stopped_early else 0


if __name__ == "__main__":
    sys.exit(main())
