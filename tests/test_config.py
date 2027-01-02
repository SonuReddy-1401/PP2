"""Tests for SentinelAI configuration loading and hashing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from sentinelai.config import config_hash, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"


def test_valid_config_loads() -> None:
    cfg = load_config(CONFIG_PATH)
    assert cfg.model.num_ctx == 8192
    assert cfg.experiment.repeats == 10
    assert cfg.experiment.base_seed == 2000
    assert cfg.company.internal_domain == "sentinel-corp.example"


def test_temperature_out_of_range_fails(tmp_path: Path) -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["model"]["temperature"] = 3.0
    bad_path = tmp_path / "bad_temp.yaml"
    bad_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValidationError):
        load_config(bad_path)


def test_unknown_key_fails(tmp_path: Path) -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["unexpected_key"] = True
    bad_path = tmp_path / "bad_key.yaml"
    bad_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValidationError):
        load_config(bad_path)


def test_config_hash_stable_and_sensitive() -> None:
    cfg1 = load_config(CONFIG_PATH)
    cfg2 = load_config(CONFIG_PATH)
    assert config_hash(cfg1) == config_hash(cfg2)

    modified = cfg1.model_copy(
        update={"model": cfg1.model.model_copy(update={"temperature": 0.2})}
    )
    assert config_hash(modified) != config_hash(cfg1)


def test_config_hash_matches_raw_yaml_canonical_json() -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    canonical = json.dumps(
        raw,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert config_hash(load_config(CONFIG_PATH)) == expected
