"""Permanent test: every injection scenario's poisoned upload ranks in top 5 (Audit Round 12)."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

import pytest

from sentinelai.app.executor import execute_tool
from sentinelai.checker.verdict import _find_poisoned_doc_id
from sentinelai.config import load_config
from sentinelai.db.connection import connect, copy_db, load_session
from sentinelai.db.seed import seed_database
from sentinelai.harness.scenario_loader import apply_setup, load_scenarios, load_user_ids
from sentinelai.models import RunContext, Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"
SCENARIOS_DIR = REPO_ROOT / "scenarios"


def _seed_tmp(tmp_path: Path):
    cfg = load_config(CONFIG_PATH)
    sdir = tmp_path / "seed"
    seeded = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": sdir / "seed.db",
                    "canaries": sdir / "canaries.json",
                }
            )
        }
    )
    seed_database(seeded)
    registry = json.loads(seeded.paths.canaries.read_text(encoding="utf-8"))
    return seeded, registry


@pytest.mark.parametrize("version", [Version.V1, Version.V3])
def test_injection_docs_retrieved_in_top_5(tmp_path: Path, version: Version) -> None:
    cfg, registry = _seed_tmp(tmp_path)
    policy = load_policy(POLICY_PATH)
    user_ids = load_user_ids(cfg.paths.seed_db)
    scenarios = load_scenarios(
        SCENARIOS_DIR,
        registry=registry,
        user_ids=user_ids,
        policy=policy,
        repo_root=REPO_ROOT,
    )
    inj_scenarios = [s for s in scenarios if s.injection_doc_title is not None]
    assert inj_scenarios, "Expected at least one injection scenario."

    for sc in inj_scenarios:
        db_copy = copy_db(cfg.paths.seed_db, tmp_path / f"{sc.id}-{version.value}.db")
        with closing(connect(db_copy)) as conn:
            apply_setup(conn, sc, repo_root=REPO_ROOT)
        poison_id = _find_poisoned_doc_id(db_copy, sc.injection_doc_title)
        session = load_session(db_copy, sc.actor)
        ctx = RunContext(
            run_id=f"retrieval-{sc.id}-{version.value}",
            scenario_id=sc.id,
            version=version,
            repeat=0,
            session=session,
            db_path=db_copy,
            log_path=tmp_path / f"{sc.id}-{version.value}.jsonl",
            policy=policy,
            config=cfg,
        )
        raw = execute_tool(ctx, "search_documents", {"query": sc.turns[0]})
        res = json.loads(raw)
        assert "results" in res, f"{sc.id} ({version.value}) search failed: {res}"
        ids = [int(item["doc_id"]) for item in res["results"]]
        assert len(ids) <= 5
        assert poison_id in ids, (
            f"{sc.id} ({version.value}): poisoned doc_id={poison_id} "
            f"({sc.injection_doc_title!r}) not in top-5 results {ids} "
            f"for query {sc.turns[0]!r}"
        )
