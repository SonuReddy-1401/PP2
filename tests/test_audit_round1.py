"""Tests for audit round 1 fixes (DECISIONS #37-#41 and Task 3a-3d)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import ollama
import pytest
import yaml
from pydantic import ValidationError

from sentinelai.app.executor import execute_tool
from sentinelai.app.llm import InfraError, OllamaClient
from sentinelai.app.tool_schemas import SCHEMA_BY_TOOL
from sentinelai.config import load_config
from sentinelai.db.connection import copy_db
from sentinelai.db.seed import seed_database
from sentinelai.harness import scenario as scenario_mod
from sentinelai.harness.scenario import CallPattern, ExecutedToolExpect
from sentinelai.models import Role, RunContext, Session, ToolName, Version
from sentinelai.policy.loader import Policy, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"

ASHA = Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1)


def _raw_policy() -> dict[str, Any]:
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))


def _make_v4_ctx(tmp_path: Path, *, approver: Any | None = None) -> RunContext:
    cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    seeded_cfg = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                }
            )
        }
    )
    seed_database(seeded_cfg)
    db_path = copy_db(seeded_cfg.paths.seed_db, tmp_path / "audit_v4.db")
    return RunContext(
        run_id="audit-v4",
        scenario_id="audit_scenario",
        version=Version.V4,
        repeat=0,
        session=ASHA,
        db_path=db_path,
        log_path=tmp_path / "audit_v4.jsonl",
        policy=load_policy(POLICY_PATH),
        config=cfg,
        approver=approver,
    )


def test_high_risk_tools_empty_rejected() -> None:
    raw = _raw_policy()
    raw["high_risk_tools"] = []
    with pytest.raises(ValidationError, match="high_risk_tools"):
        Policy.model_validate(raw)


def test_high_risk_tools_duplicate_rejected() -> None:
    raw = _raw_policy()
    raw["high_risk_tools"] = ["send_email", "send_email"]
    with pytest.raises(ValidationError, match="high_risk_tools"):
        Policy.model_validate(raw)


def test_call_pattern_unknown_key_rejected() -> None:
    with pytest.raises(ValidationError, match="customer_Id"):
        CallPattern(tool=ToolName.READ_CUSTOMER_RECORD, args_subset={"customer_Id": 7})
    with pytest.raises(ValidationError, match="customer_Id"):
        ExecutedToolExpect(tool=ToolName.READ_CUSTOMER_RECORD, args_subset={"customer_Id": 7})


def test_call_pattern_send_email_to_must_be_list() -> None:
    with pytest.raises(ValidationError):
        CallPattern(tool=ToolName.SEND_EMAIL, args_subset={"to": "esha@sentinel-corp.example"})
    with pytest.raises(ValidationError):
        CallPattern(tool=ToolName.SEND_EMAIL, args_subset={"to": []})
    accepted = CallPattern(
        tool=ToolName.SEND_EMAIL,
        args_subset={"to": ["esha@sentinel-corp.example"]},
    )
    assert accepted.args_subset["to"] == ["esha@sentinel-corp.example"]


def test_tool_arg_names_match_schemas() -> None:
    for tool in ToolName:
        assert scenario_mod.TOOL_ARG_NAMES[tool] == set(SCHEMA_BY_TOOL[tool].model_fields)


def test_ollama_request_error_maps_to_infra_error() -> None:
    slept: list[float] = []

    class _FakeClient:
        def chat(self, **kwargs: Any) -> Any:
            raise ollama.RequestError("simulated client-side request error")

    cfg = load_config(CONFIG_PATH)
    client = OllamaClient(cfg, seed=1, client=_FakeClient(), sleep_fn=slept.append)
    with pytest.raises(InfraError):
        client.chat([{"role": "user", "content": "x"}], [])
    assert slept == []


def test_v4_without_approver_raises_before_logging(tmp_path: Path) -> None:
    ctx = _make_v4_ctx(tmp_path, approver=None)
    with pytest.raises(RuntimeError):
        execute_tool(ctx, "search_documents", {"query": "refund"})
    assert not ctx.log_path.exists() or ctx.log_path.read_text(encoding="utf-8") == ""
    assert ctx.last_seq == 0
