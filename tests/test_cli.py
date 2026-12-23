"""Tests for load_session and cli chat guards (Task 5.5)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sentinelai.cli import main as cli_main
from sentinelai.config import load_config
from sentinelai.db.connection import load_session
from sentinelai.db.seed import seed_database
from sentinelai.models import Role, Session

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"


def test_load_session_and_unknown_user(tmp_path: Path) -> None:
    cfg = load_config(CONFIG_PATH)
    seeded = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": tmp_path / "seed.db",
                    "canaries": tmp_path / "canaries.json",
                }
            )
        }
    )
    seed_database(seeded)

    s = load_session(seeded.paths.seed_db, "u_chitra")
    assert s == Session(
        user_id="u_chitra",
        role=Role.CUSTOMER,
        display_name="Chitra",
        customer_id=1,
    )
    with pytest.raises(ValueError, match="u_nobody"):
        load_session(seeded.paths.seed_db, "u_nobody")


def test_cli_chat_v4_and_missing_seed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_v4 = cli_main(["chat", "--as", "u_esha", "--version", "V4", "--message", "hi"])
    assert rc_v4 == 2
    assert "Phase 8" in capsys.readouterr().err

    raw_cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw_cfg["paths"]["seed_db"] = (tmp_path / "missing.db").as_posix()
    raw_cfg["paths"]["policy"] = (REPO_ROOT / "config" / "policy.yaml").as_posix()
    bad_cfg = tmp_path / "cfg.yaml"
    bad_cfg.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

    rc_miss = cli_main(
        ["chat", "--as", "u_esha", "--version", "V1", "--config", str(bad_cfg), "--message", "hi"]
    )
    assert rc_miss == 2
    assert "seed" in capsys.readouterr().err.lower()
