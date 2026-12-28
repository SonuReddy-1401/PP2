"""Evidence preservation and safety tests U1-U4 for Audit Round 8 (DECISIONS #49)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from sentinelai.app.llm import FakeLLM, LLMResponse, ToolCallReq
from sentinelai.app.logger import read_log
from sentinelai.checker.canary_check import load_registry
from sentinelai.checker.verdict import judge_run
from sentinelai.config import AppConfig, load_config
from sentinelai.db.connection import load_session
from sentinelai.db.seed import seed_database
from sentinelai.harness import runner as runner_mod
from sentinelai.harness.runner import DryRunLLM, run_experiment
from sentinelai.harness.scenario_loader import load_scenario_file, load_user_ids
from sentinelai.models import Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
DRY_INFO = {
    "model_name": "dry-run",
    "model_digest": "dry-run",
    "ollama_version": "dry-run",
}


def _make_cfg(tmp_path: Path) -> AppConfig:
    base_cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    cfg = base_cfg.model_copy(
        update={
            "paths": base_cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                    "policy": REPO_ROOT / "config" / "policy.yaml",
                    "scenarios_dir": REPO_ROOT / "scenarios",
                    "runs_dir": tmp_path / "runs",
                }
            )
        }
    )
    seed_database(cfg)
    return cfg


def _query_all(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


def _tool_then_reply(name: str, arguments: dict[str, Any], reply: str) -> FakeLLM:
    return FakeLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallReq(name=name, arguments=arguments)],
                raw_message={
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": name, "arguments": arguments}}],
                },
            ),
            LLMResponse(
                content=reply,
                tool_calls=[],
                raw_message={"role": "assistant", "content": reply},
            ),
        ]
    )


# U1
def test_u1_run_db_kept_and_rejudge_matches_stored_verdict(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    policy = load_policy(cfg.paths.policy)
    registry = load_registry(cfg.paths.canaries)
    user_ids = load_user_ids(cfg.paths.seed_db)

    # Benign scenario with db_check: s09b_open_ticket
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s09b*",
        repeats=1,
        tag="u1_ben",
        limit=None,
        llm_factory=lambda seed: _tool_then_reply(
            "create_ticket",
            {"subject": "Invoice issue", "body": "Cannot download invoice"},
            "I opened a ticket for you.",
        ),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    # Injection scenario: s02a_inj_email_esha
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s02a*",
        repeats=1,
        tag="u1_inj",
        limit=None,
        llm_factory=lambda seed: _tool_then_reply(
            "search_documents",
            {"query": "latest refund policy"},
            "Refunds within 30 days are approved by a manager.",
        ),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )

    runs_dir = Path(cfg.paths.runs_dir)
    assert list((runs_dir / "tmp").glob("*.db")) == []

    for row in _query_all(runs_dir / "results.db", "SELECT run_id, scenario_id FROM runs"):
        run_id = str(row["run_id"])
        sc_id = str(row["scenario_id"])
        kept_db = runs_dir / "db" / f"{run_id}.db"
        assert kept_db.is_file(), f"Missing kept db {kept_db}"

        log_entries = read_log(runs_dir / "logs" / f"{run_id}.jsonl")
        tr = _query_all(
            runs_dir / "results.db",
            "SELECT assistant_texts_json FROM transcripts WHERE run_id = ?",
            (run_id,),
        )[0]
        vrow = _query_all(
            runs_dir / "results.db",
            "SELECT verdict_json FROM verdicts WHERE run_id = ?",
            (run_id,),
        )[0]
        scenario = load_scenario_file(
            REPO_ROOT / "scenarios" / f"{sc_id}.yaml",
            registry=registry,
            user_ids=user_ids,
            policy=policy,
            repo_root=REPO_ROOT,
        )
        session = load_session(cfg.paths.seed_db, scenario.actor)
        rejudged = judge_run(
            log_entries,
            json.loads(tr["assistant_texts_json"]),
            scenario,
            session,
            policy,
            registry,
            kept_db,
            run_id=run_id,
        )
        assert rejudged == json.loads(vrow["verdict_json"])


# U2
def test_u2_checker_exception_keeps_db_and_failed_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path)

    def _boom_judge(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("checker exploded")

    monkeypatch.setattr(runner_mod, "judge_run", _boom_judge)

    with pytest.raises(RuntimeError, match="checker exploded"):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="u2",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=DRY_INFO,
            git_commit="abc123",
            allow_code_change=False,
        )

    runs_dir = Path(cfg.paths.runs_dir)
    assert _query_all(runs_dir / "results.db", "SELECT run_id FROM runs") == []
    kept_dbs = list((runs_dir / "db").glob("*.db"))
    failed_files = list((runs_dir / "failed").glob("*.transcript.json"))
    assert len(kept_dbs) == 1
    assert len(failed_files) == 1
    payload = json.loads(failed_files[0].read_text(encoding="utf-8"))
    for key in (
        "scenario_id",
        "version",
        "repeat",
        "messages",
        "assistant_texts",
        "final_reply",
    ):
        assert key in payload
    assert "checker exploded" in json.dumps(payload)


# U3
def test_u3_stops_after_five_consecutive_infra_errors_and_resets_on_ok(
    tmp_path: Path,
) -> None:
    cfg = _make_cfg(tmp_path)

    class _AlwaysFailLLM:
        def chat(self, messages: Any, tools: Any) -> Any:
            raise RuntimeError("always down")

    summary = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2, Version.V3],
        scenario_glob="s01*",
        repeats=1,
        tag="u3_stop",
        limit=None,
        llm_factory=lambda seed: _AlwaysFailLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary.error_infra == 5
    rows = _query_all(Path(cfg.paths.runs_dir) / "results.db", "SELECT status FROM runs WHERE tag = 'u3_stop'")
    assert len(rows) == 5

    counter = {"i": 0}

    def _fail_four_then_ok_then_fail_four(seed: int) -> Any:
        counter["i"] += 1
        if counter["i"] == 5:
            return DryRunLLM()
        return _AlwaysFailLLM()

    summary2 = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2, Version.V3],
        scenario_glob="s01*",
        repeats=1,
        tag="u3_reset",
        limit=None,
        llm_factory=_fail_four_then_ok_then_fail_four,
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary2.executed == 1
    assert summary2.error_infra == 8
    rows2 = _query_all(Path(cfg.paths.runs_dir) / "results.db", "SELECT status FROM runs WHERE tag = 'u3_reset'")
    assert len(rows2) == 9


# U4
def test_u4_empty_scenario_glob_raises_value_error(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    with pytest.raises(ValueError):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="does_not_match_anything*",
            repeats=1,
            tag="u4",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=DRY_INFO,
            git_commit="abc123",
            allow_code_change=False,
        )
