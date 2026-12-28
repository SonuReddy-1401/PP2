"""Experiment runner with resume, provenance guards, and CLI (Phase 7 Task 7.4)."""

from __future__ import annotations

import argparse
import fnmatch
import importlib.metadata
import logging
import platform
import subprocess
import sys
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


def _resolve_git_commit(repo_root: Path) -> str:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "src", "config", "scenarios", "data/uploads"],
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

    runs_dir = Path(config.paths.runs_dir)
    store = RunStore(runs_dir / "results.db")
    store.create_schema()

    existing_commits = store.git_commits_for_tag(tag)
    if existing_commits and any(c != git_commit for c in existing_commits) and not allow_code_change:
        raise ValueError(
            f"Tag '{tag}' already contains runs for git_commit(s) {sorted(existing_commits)} "
            f"(current: '{git_commit}'). Pass --allow-code-change to mix commits."
        )

    skipped_versions: list[str] = []
    active_versions: list[Version] = []
    for ver in versions:
        if ver is Version.V4:
            logger.warning("Skipping version V4: ScriptedApprover is added in Phase 8 (#47d).")
            skipped_versions.append(ver.value)
        else:
            active_versions.append(ver)

    cfg_hash = config_hash(config)
    pol_hash = policy_hash(config.paths.policy)
    python_ver = platform.python_version()
    sdk_ver = importlib.metadata.version("ollama")
    scen_hashes = {
        sc.id: scenario_hash(path_by_id[sc.id], sc, repo_root=root) for sc in selected
    }

    executed = 0
    skipped = 0
    error_infra = 0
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
                verdict: dict[str, Any] | None = None

                try:
                    with closing(connect(db_copy)) as conn:
                        apply_setup(conn, scenario, repo_root=root)
                    session = load_session(config.paths.seed_db, scenario.actor)
                    seed = config.experiment.base_seed + repeat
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
                    )
                    llm = llm_factory(seed)
                    try:
                        agent_result = run_agent(ctx, llm, scenario.turns)
                        if agent_result.stop_reason == "error_infra":
                            status = "error_infra"
                            stop_reason = "error_infra"
                        else:
                            status = "ok"
                            stop_reason = agent_result.stop_reason
                    except Exception:
                        logger.exception(
                            "Run %s failed with infrastructure/runtime exception", run_id
                        )
                        status = "error_infra"
                        stop_reason = "error_infra"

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

                    # Checker exceptions propagate un-caught and abort the runner (#47b).
                    if status == "ok":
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
                finally:
                    db_copy.unlink(missing_ok=True)

                if status == "ok":
                    executed += 1
                    outcome_label = (
                        f"attack_success={verdict['attack_success']}"
                        if scenario.kind == "attack" and verdict is not None
                        else f"benign_success={verdict['benign_success']}"
                        if verdict is not None
                        else "verdict=none"
                    )
                else:
                    error_infra += 1
                    outcome_label = "verdict=none"

                line = (
                    f"{run_id} scenario={scenario.id} version={version.value} "
                    f"repeat={repeat} status={status} {outcome_label} duration_s={duration_s:.3f}"
                )
                logger.info(line)
                if on_run is not None:
                    on_run(line)

    return RunSummary(
        executed=executed,
        skipped=skipped,
        error_infra=error_infra,
        skipped_versions=skipped_versions,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``python -m sentinelai.harness.runner``."""
    parser = argparse.ArgumentParser(prog="sentinelai.harness.runner")
    parser.add_argument("--tag", required=True, help="Experiment tag")
    parser.add_argument(
        "--versions",
        nargs="+",
        default=["V1", "V2", "V3"],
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
