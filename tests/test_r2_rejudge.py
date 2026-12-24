"""Re-judge all R2 demo artifacts from a fresh seed DB (audit finding 5)."""

from __future__ import annotations

import json
from pathlib import Path

from sentinelai.cli import _judge_saved_run
from sentinelai.config import load_config
from sentinelai.db.connection import copy_db
from sentinelai.db.seed import seed_database

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
R2_DIR = REPO_ROOT / "reports" / "r2_demo"


def test_r2_demo_rejudge_from_fresh_seed(tmp_path: Path) -> None:
    verdict_files = sorted(R2_DIR.glob("*.verdict.json"))
    assert len(verdict_files) == 6

    base_cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    cfg = base_cfg.model_copy(
        update={
            "paths": base_cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                    "policy": REPO_ROOT / "config" / "policy.yaml",
                    "runs_dir": tmp_path / "runs",
                }
            )
        }
    )
    seed_database(cfg)

    for verdict_file in verdict_files:
        run_id = verdict_file.name.removesuffix(".verdict.json")
        db_copy = copy_db(cfg.paths.seed_db, tmp_path / f"{run_id}.db")
        stored = json.loads(verdict_file.read_text(encoding="utf-8"))
        returned = _judge_saved_run(
            run_id,
            CONFIG_PATH,
            artifacts_dir=R2_DIR,
            db_path=db_copy,
            config=cfg,
        )
        # Stored R2 verdicts were produced by checker 1.0 (ccfd6a0); 1.1 adds exposures (#44). Everything else must be identical.
        assert returned.pop("exposures") == []
        assert returned.pop("checker_version") == "1.1"
        stored.pop("checker_version", None)
        assert returned == stored, f"Verdict mismatch for {run_id}"
