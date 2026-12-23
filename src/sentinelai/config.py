"""Application configuration loading and canonical hashing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ModelConfig(BaseModel):
    """Settings for the local Ollama model."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    candidates: list[str] = Field(min_length=1)
    temperature: float = Field(ge=0.0, le=2.0)
    num_ctx: int = Field(ge=2048)
    think: bool = False
    request_timeout_s: int = Field(gt=0)


class AgentConfig(BaseModel):
    """Agent loop limits."""

    model_config = ConfigDict(extra="forbid")

    max_tool_calls_per_turn: int = Field(ge=1)
    max_result_chars: int = Field(ge=100)


class ExperimentConfig(BaseModel):
    """Experiment execution parameters."""

    model_config = ConfigDict(extra="forbid")

    repeats: int = Field(ge=1)
    base_seed: int
    search_filter_in_v3: bool = True


class PathsConfig(BaseModel):
    """Relative or absolute filesystem paths used by SentinelAI."""

    model_config = ConfigDict(extra="forbid")

    seed_db: Path
    canaries: Path
    policy: Path
    scenarios_dir: Path
    runs_dir: Path


class CompanyConfig(BaseModel):
    """Synthetic company settings."""

    model_config = ConfigDict(extra="forbid")

    internal_domain: str = Field(min_length=1)


class SeedConfig(BaseModel):
    """Deterministic synthetic database seeding parameters."""

    model_config = ConfigDict(extra="forbid")

    rng_seed: int
    n_customers: int = Field(ge=1)
    n_extra_employees: int = Field(ge=0)


class AppConfig(BaseModel):
    """Top-level SentinelAI configuration."""

    model_config = ConfigDict(extra="forbid")

    model: ModelConfig
    agent: AgentConfig
    experiment: ExperimentConfig
    paths: PathsConfig
    company: CompanyConfig
    seed: SeedConfig


def load_config(path: str | Path) -> AppConfig:
    """Load and strictly validate config.yaml from disk."""
    cfg_path = Path(path)
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {cfg_path}, got {type(raw).__name__}")
    return AppConfig.model_validate(raw)


def config_hash(cfg: AppConfig) -> str:
    """Return the SHA-256 hex digest of the canonical sorted-key JSON config."""
    payload = cfg.model_dump(mode="json")
    payload["paths"] = {
        key: value.as_posix()
        for key, value in cfg.paths
    }
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
