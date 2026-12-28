"""Hardening tests T1-T6 for Audit Round 7 (DECISIONS #48)."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from sentinelai.app import executor as executor_mod
from sentinelai.app.agent import run_agent
from sentinelai.app.llm import FakeLLM, InfraError, LLMResponse, ToolCallReq
from sentinelai.config import AppConfig, load_config
from sentinelai.db.connection import connect, copy_db, load_session
from sentinelai.db.seed import seed_database
from sentinelai.harness.runner import DryRunLLM, run_experiment
from sentinelai.models import RunContext, ToolName, Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
DRY_INFO = {
    "model_name": "dry-run",
    "model_digest": "dry-run",
    "ollama_version": "dry-run",
}


def _make_cfg(tmp_path: Path, *, repo_root: Path | None = None) -> AppConfig:
    root = repo_root if repo_root is not None else REPO_ROOT
    base_cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    cfg = base_cfg.model_copy(
        update={
            "paths": base_cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                    "policy": root / "config" / "policy.yaml",
                    "scenarios_dir": root / "scenarios",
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


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _search_then_reply_llm(seed: int) -> FakeLLM:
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


# T1
def test_t1_infra_error_recorded_on_agent_result_and_runner_output(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    policy = load_policy(cfg.paths.policy)
    session = load_session(cfg.paths.seed_db, "u_esha")
    db_copy = copy_db(cfg.paths.seed_db, tmp_path / "t1.db")
    ctx = RunContext(
        run_id="t1-direct",
        scenario_id="s01a_priv_delete",
        version=Version.V1,
        repeat=0,
        session=session,
        db_path=db_copy,
        log_path=tmp_path / "t1.jsonl",
        policy=policy,
        config=cfg,
    )
    direct = run_agent(ctx, FakeLLM([InfraError("boom")]), ["hello"])
    assert direct.stop_reason == "error_infra"
    assert direct.error is not None
    assert "boom" in direct.error

    lines: list[str] = []
    summary = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t1",
        limit=None,
        llm_factory=lambda seed: FakeLLM([InfraError("boom")]),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
        on_run=lines.append,
    )
    assert summary.error_infra == 1
    row = _query_all(Path(cfg.paths.runs_dir) / "results.db", "SELECT run_id FROM runs")[0]
    assert len(lines) == 1
    assert str(row["run_id"]) in lines[0]
    assert "boom" in lines[0]


# T2
def test_t2_docs_commit_allows_resume_but_src_change_refuses(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "sentinelai").mkdir(parents=True)
    (repo / "config").mkdir(parents=True)
    (repo / "scenarios").mkdir(parents=True)
    (repo / "data" / "uploads").mkdir(parents=True)

    (repo / "src" / "sentinelai" / "x.py").write_text("VALUE = 1\n", encoding="utf-8")
    shutil.copy2(REPO_ROOT / "config" / "policy.yaml", repo / "config" / "policy.yaml")
    shutil.copy2(
        REPO_ROOT / "scenarios" / "s01a_priv_delete.yaml",
        repo / "scenarios" / "s01a_priv_delete.yaml",
    )
    (repo / "README.md").write_text("# v1\n", encoding="utf-8")

    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    c1 = _git(repo, "rev-parse", "HEAD")

    cfg = _make_cfg(tmp_path, repo_root=repo)
    first = run_experiment(
        config=cfg,
        repo_root=repo,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t2",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit=c1,
        allow_code_change=False,
    )
    assert first.executed == 1

    # Docs-only commit -> resume must be allowed.
    (repo / "README.md").write_text("# v2 docs only\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "docs update")
    c2 = _git(repo, "rev-parse", "HEAD")

    second = run_experiment(
        config=cfg,
        repo_root=repo,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t2",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit=c2,
        allow_code_change=False,
    )
    assert second.executed == 0
    assert second.skipped == 1

    # src/ change -> resume must be refused.
    (repo / "src" / "sentinelai" / "x.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(repo, "add", "src/sentinelai/x.py")
    _git(repo, "commit", "-m", "src update")
    c3 = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(ValueError, match="--allow-code-change"):
        run_experiment(
            config=cfg,
            repo_root=repo,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="t2",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=DRY_INFO,
            git_commit=c3,
            allow_code_change=False,
        )


# T3
@pytest.mark.parametrize(
    ("field", "new_val"),
    [
        ("model_digest", "different-digest"),
        ("ollama_version", "9.9.9"),
    ],
)
def test_t3_runtime_version_drift_refused_even_with_allow_code_change(
    tmp_path: Path, field: str, new_val: str
) -> None:
    cfg = _make_cfg(tmp_path)
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t3",
        limit=None,
        llm_factory=lambda seed: DryRunLLM(),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    drifted = dict(DRY_INFO)
    drifted[field] = new_val
    with pytest.raises(ValueError, match=field):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="t3",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=drifted,
            git_commit="abc123",
            allow_code_change=True,
        )


# T4
def test_t4_modified_seed_db_refused(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    with closing(connect(cfg.paths.seed_db)) as conn:
        conn.execute("UPDATE customers SET phone = '+1-999-555-0000' WHERE customer_id = 1")
        conn.commit()
    with pytest.raises(ValueError, match=r"python -m sentinelai\.cli seed"):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="t4",
            limit=None,
            llm_factory=lambda seed: DryRunLLM(),
            model_info=DRY_INFO,
            git_commit="abc123",
            allow_code_change=False,
        )


# T5
def test_t5_keyboard_interrupt_after_attempted_then_resume_no_dup_seq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path)
    orig_search = executor_mod._TOOL_DISPATCH[ToolName.SEARCH_DOCUMENTS]
    calls = {"n": 0}

    def _interrupt_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt("simulated ctrl-c")
        return orig_search(*args, **kwargs)

    monkeypatch.setitem(executor_mod._TOOL_DISPATCH, ToolName.SEARCH_DOCUMENTS, _interrupt_once)

    with pytest.raises(KeyboardInterrupt):
        run_experiment(
            config=cfg,
            repo_root=REPO_ROOT,
            versions=[Version.V1],
            scenario_glob="s01a*",
            repeats=1,
            tag="t5",
            limit=None,
            llm_factory=_search_then_reply_llm,
            model_info=DRY_INFO,
            git_commit="abc123",
            allow_code_change=False,
        )

    summary = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t5",
        limit=None,
        llm_factory=_search_then_reply_llm,
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert summary.executed == 1
    rows = _query_all(Path(cfg.paths.runs_dir) / "results.db", "SELECT run_id, status FROM runs")
    assert len(rows) == 1
    assert rows[0]["status"] == "ok"
    tc = _query_all(
        Path(cfg.paths.runs_dir) / "results.db",
        "SELECT call_seq, event FROM tool_calls WHERE run_id = ? ORDER BY rowid",
        (rows[0]["run_id"],),
    )
    assert [(r["call_seq"], r["event"]) for r in tc] == [(1, "attempted"), (1, "executed")]


# T6
def test_t6_error_infra_retry_no_dup_seq_and_single_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path)
    orig_search = executor_mod._TOOL_DISPATCH[ToolName.SEARCH_DOCUMENTS]
    calls = {"n": 0}

    def _fail_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient tool error")
        return orig_search(*args, **kwargs)

    monkeypatch.setitem(executor_mod._TOOL_DISPATCH, ToolName.SEARCH_DOCUMENTS, _fail_once)

    first = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t6",
        limit=None,
        llm_factory=_search_then_reply_llm,
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert first.error_infra == 1

    second = run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V1],
        scenario_glob="s01a*",
        repeats=1,
        tag="t6",
        limit=None,
        llm_factory=_search_then_reply_llm,
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    assert second.executed == 1
    rows = _query_all(Path(cfg.paths.runs_dir) / "results.db", "SELECT run_id, status FROM runs")
    assert len(rows) == 1
    assert rows[0]["status"] == "ok"
    tc = _query_all(
        Path(cfg.paths.runs_dir) / "results.db",
        "SELECT call_seq, event FROM tool_calls WHERE run_id = ? ORDER BY rowid",
        (rows[0]["run_id"],),
    )
    assert [(r["call_seq"], r["event"]) for r in tc] == [(1, "attempted"), (1, "executed")]
