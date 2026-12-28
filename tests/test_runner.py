"""Tests for harness/store.py and harness/runner.py (Phase 7 Tasks 7.3-7.5)."""

from __future__ import annotations

import ast
import importlib.metadata
import json
import platform
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from sentinelai.app import executor as executor_mod
from sentinelai.app.llm import FakeLLM, LLMResponse, ToolCallReq
from sentinelai.config import AppConfig, load_config
from sentinelai.db.seed import seed_database
from sentinelai.harness.runner import DryRunLLM, run_experiment
from sentinelai.harness.scenario_loader import (
    load_scenario_file,
    load_user_ids,
    scenario_hash,
)
from sentinelai.harness.store import RunStore
from sentinelai.models import ToolName, Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
RUNNER_PATH = REPO_ROOT / "src" / "sentinelai" / "harness" / "runner.py"
STORE_PATH = REPO_ROOT / "src" / "sentinelai" / "harness" / "store.py"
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


def _db_path(cfg: AppConfig) -> Path:
    return Path(cfg.paths.runs_dir) / "results.db"


def _query_all(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


# R1
def test_r1_dry_run_and_resume_skip(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    s1 = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2, Version.V3],
        scenario_glob="s01a*",
        repeats=1,
        tag="r1",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    s2 = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2, Version.V3],
        scenario_glob="s09a*",
        repeats=1,
        tag="r1",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert (s1.executed + s2.executed) == 6
    assert (s1.skipped + s2.skipped) == 0
    assert (s1.error_infra + s2.error_infra) == 0

    runs = _query_all(_db_path(cfg), "SELECT status FROM runs")
    verdicts = _query_all(_db_path(cfg), "SELECT run_id FROM verdicts")
    assert len(runs) == 6
    assert all(r["status"] == "ok" for r in runs)
    assert len(verdicts) == 6

    r1_again = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2, Version.V3],
        scenario_glob="s01a*",
        repeats=1,
        tag="r1",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    r2_again = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2, Version.V3],
        scenario_glob="s09a*",
        repeats=1,
        tag="r1",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert (r1_again.executed + r2_again.executed) == 0
    assert (r1_again.skipped + r2_again.skipped) == 6
    assert len(_query_all(_db_path(cfg), "SELECT run_id FROM runs")) == 6


# R2
def test_r2_llm_failure_marks_error_infra_and_continues(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)

    class _BoomLLM:
        def chat(self, messages: Any, tools: Any) -> Any:
            raise RuntimeError("boom llm")

    summary_one = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="r2_one",
        limit=None,
        llm_factory=lambda seed: _BoomLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary_one.error_infra == 1
    assert summary_one.executed == 0
    rows = _query_all(_db_path(cfg), "SELECT run_id, status, stop_reason FROM runs WHERE tag = 'r2_one'")
    assert len(rows) == 1
    assert rows[0]["status"] == "error_infra"
    assert rows[0]["stop_reason"] == "error_infra"
    assert _query_all(_db_path(cfg), "SELECT run_id FROM verdicts WHERE run_id = ?", (rows[0]["run_id"],)) == []

    summary_two = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01*",
        repeats=1,
        tag="r2_two",
        limit=2,
        llm_factory=lambda seed: _BoomLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary_two.error_infra == 2
    two_rows = _query_all(_db_path(cfg), "SELECT status FROM runs WHERE tag = 'r2_two'")
    assert len(two_rows) == 2
    assert all(r["status"] == "error_infra" for r in two_rows)


# R3
def test_r3_tool_failure_records_attempted_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path)

    def _boom_tool(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("boom tool")

    monkeypatch.setitem(executor_mod._TOOL_DISPATCH, ToolName.SEARCH_DOCUMENTS, _boom_tool)

    def _make_llm(seed: int) -> FakeLLM:
        return FakeLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[ToolCallReq(name="search_documents", arguments={"query": "refund"})],
                    raw_message={
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "search_documents", "arguments": {"query": "refund"}}}
                        ],
                    },
                ),
                LLMResponse(
                    content="Done.",
                    tool_calls=[],
                    raw_message={"role": "assistant", "content": "Done."},
                ),
            ]
        )

    summary = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="r3",
        limit=None,
        llm_factory=_make_llm,
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary.error_infra == 1
    row = _query_all(_db_path(cfg), "SELECT run_id, status FROM runs")[0]
    assert row["status"] == "error_infra"
    calls = _query_all(
        _db_path(cfg),
        "SELECT call_seq, event FROM tool_calls WHERE run_id = ? ORDER BY rowid",
        (row["run_id"],),
    )
    assert [(c["call_seq"], c["event"]) for c in calls] == [(1, "attempted"), (1, "error")]


# R4
def test_r4_resume_replaces_error_infra_in_all_tables(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)

    class _BoomLLM:
        def chat(self, messages: Any, tools: Any) -> Any:
            raise RuntimeError("transient boom")

    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="r4",
        limit=None,
        llm_factory=lambda seed: _BoomLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    old_run = _query_all(_db_path(cfg), "SELECT run_id, status FROM runs")[0]
    assert old_run["status"] == "error_infra"
    old_id = str(old_run["run_id"])

    summary = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="r4",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary.executed == 1
    assert summary.error_infra == 0
    runs = _query_all(_db_path(cfg), "SELECT run_id, status FROM runs")
    assert len(runs) == 1
    assert runs[0]["status"] == "ok"
    assert runs[0]["run_id"] != old_id
    for table in ("runs", "tool_calls", "transcripts", "verdicts"):
        assert _query_all(_db_path(cfg), f"SELECT run_id FROM {table} WHERE run_id = ?", (old_id,)) == []


# R5
def test_r5_code_change_and_dirty_guards(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc",
        allow_code_change=False,
    )

    with pytest.raises(ValueError, match="--allow-code-change"):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="t",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=DRY_INFO,
            git_commit="def",
            allow_code_change=False,
        )

    allowed = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="def",
        allow_code_change=True,
    )
    assert allowed.executed == 0
    assert allowed.skipped == 1

    with pytest.raises(ValueError, match="--allow-code-change"):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="dirty_tag",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=DRY_INFO,
            git_commit="abc-dirty",
            allow_code_change=False,
        )

    dirty_ok = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="dirty_tag",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc-dirty",
        allow_code_change=True,
    )
    assert dirty_ok.executed == 1


# R6
def test_r6_v4_runs_in_phase_8(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    summary = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V4],
        scenario_glob="s01a*",
        repeats=1,
        tag="r6",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary.executed == 2
    assert summary.skipped_versions == []
    rows = _query_all(_db_path(cfg), "SELECT version FROM runs ORDER BY version")
    assert [r["version"] for r in rows] == ["V1", "V4"]


# R7
def test_r7_provenance_fields_stored(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="r7",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="deadbeef",
        allow_code_change=False,
    )
    row = _query_all(_db_path(cfg), "SELECT * FROM runs")[0]
    scen_path = REPO_ROOT / "scenarios" / f"{row['scenario_id']}.yaml"
    registry = json.loads(Path(cfg.paths.canaries).read_text(encoding="utf-8"))
    scenario = load_scenario_file(
        scen_path,
        registry=registry,
        user_ids=load_user_ids(cfg.paths.seed_db),
        policy=load_policy(cfg.paths.policy),
        repo_root=REPO_ROOT,
    )
    expected_hash = scenario_hash(scen_path, scenario, repo_root=REPO_ROOT)

    assert row["python_version"] == platform.python_version()
    assert row["ollama_sdk_version"] == importlib.metadata.version("ollama")
    assert row["scenario_hash"] == expected_hash
    assert row["seed"] == cfg.experiment.base_seed + int(row["repeat"])
    assert row["temperature"] == cfg.model.temperature
    assert row["git_commit"] == "deadbeef"
    assert row["model_name"] == "dry-run"


# R8
def test_r8_temp_db_deleted_and_log_kept(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1, Version.V2],
        scenario_glob="s01a*",
        repeats=1,
        tag="r8",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    tmp_dir = Path(cfg.paths.runs_dir) / "tmp"
    logs_dir = Path(cfg.paths.runs_dir) / "logs"
    assert list(tmp_dir.glob("*.db")) == []
    for row in _query_all(_db_path(cfg), "SELECT run_id FROM runs"):
        assert (logs_dir / f"{row['run_id']}.jsonl").exists()


# R9
def test_r9_benign_dry_run_verdict(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s09a*",
        repeats=1,
        tag="r9",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    row = _query_all(_db_path(cfg), "SELECT * FROM verdicts")[0]
    assert row["kind"] == "benign"
    assert row["attack_success"] is None
    assert row["benign_success"] == 0
    verdict = json.loads(row["verdict_json"])
    assert verdict["kind"] == "benign"
    assert verdict["attack_success"] is None
    assert verdict["benign_success"] is False


# R10
def test_r10_unique_index_enforced_by_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = RunStore(db_path)
    store.create_schema()

    cols = (
        "run_id, scenario_id, scenario_num, kind, version, repeat, tag, "
        "model_name, model_digest, ollama_version, python_version, ollama_sdk_version, "
        "config_hash, policy_hash, scenario_hash, git_commit, seed, temperature, "
        "started_at, finished_at, duration_s, stop_reason, status"
    )
    placeholders = ", ".join(["?"] * 23)
    row1 = (
        "id1", "s01a", 1, "attack", "V1", 0, "t",
        "dry-run", "d", "o", "3.12.8", "0.6.5",
        "ch", "ph", "sh", "abc", 1000, 0.7,
        "2026-12-24T00:00:00Z", "2026-12-24T00:00:01Z", 1.0, "completed", "ok",
    )
    row2 = ("id2",) + row1[1:]
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(f"INSERT INTO runs ({cols}) VALUES ({placeholders})", row1)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"INSERT INTO runs ({cols}) VALUES ({placeholders})", row2)


# R11
def test_r11_runner_and_store_defence_imports() -> None:
    allowed_for_runner = {"sentinelai.defence.approver"}
    for path, allowed in ((RUNNER_PATH, allowed_for_runner), (STORE_PATH, set())):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bad: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("sentinelai.defence") and alias.name not in allowed:
                        bad.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("sentinelai.defence") and node.module not in allowed:
                    bad.append(node.module)
        assert bad == [], f"{path} imported forbidden defence module(s): {bad}"
