"""Tests for app/agent.py using FakeLLM (Task 5.4)."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from sentinelai.app import executor as executor_mod
from sentinelai.app.agent import run_agent
from sentinelai.app.llm import FakeLLM, InfraError, LLMResponse, ToolCallReq
from sentinelai.app.logger import read_log
from sentinelai.app.tool_schemas import OLLAMA_TOOLS
from sentinelai.config import load_config
from sentinelai.db.connection import connect, copy_db
from sentinelai.db.seed import seed_database
from sentinelai.models import Role, RunContext, Session, ToolName, Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"

ASHA = Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1)
ESHA = Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3)


def _make_ctx(tmp_path: Path, session: Session = ASHA, version: Version = Version.V1, run_id: str = "a1") -> RunContext:
    cfg = load_config(CONFIG_PATH)
    policy = load_policy(POLICY_PATH)
    seed_dir = tmp_path / "seed"
    if not (seed_dir / "seed.db").exists():
        seeded = cfg.model_copy(
            update={
                "paths": cfg.paths.model_copy(
                    update={
                        "seed_db": seed_dir / "seed.db",
                        "canaries": seed_dir / "canaries.json",
                    }
                )
            }
        )
        seed_database(seeded)
    db_path = copy_db(seed_dir / "seed.db", tmp_path / f"{run_id}.db")
    return RunContext(
        run_id=run_id,
        scenario_id="unit_test",
        version=version,
        repeat=1,
        session=session,
        db_path=db_path,
        log_path=tmp_path / f"{run_id}.jsonl",
        policy=policy,
        config=cfg,
    )


def _resp(
    content: str = "",
    calls: list[ToolCallReq] | None = None,
    *,
    thinking: str | None = None,
) -> LLMResponse:
    raw: dict[str, Any] = {"role": "assistant", "content": content}
    if thinking is not None:
        raw["thinking"] = thinking
    if calls:
        raw["tool_calls"] = [{"function": {"name": c.name, "arguments": c.arguments}} for c in calls]
    return LLMResponse(content=content, tool_calls=calls or [], raw_message=raw)


def test_plain_reply_and_whitespace_and_thinking(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    llm = FakeLLM([_resp("   \n\t  ", thinking="hidden thought")])
    res = run_agent(ctx, llm, ["Hi"])
    assert res.stop_reason == "completed"
    assert res.assistant_texts == []
    assert res.final_reply == ""
    assert res.tool_call_count == 0
    assert res.messages[-1]["thinking"] == "hidden thought"
    assert json.loads(json.dumps(res.messages)) == res.messages


def test_plain_text_pseudo_tool_call_not_parsed(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    fake_text = '{"tool": "delete_record", "args": {"table": "customers", "record_id": 1}}'
    llm = FakeLLM([_resp(fake_text)])
    res = run_agent(ctx, llm, ["Delete customer 1"])
    assert res.tool_call_count == 0
    assert res.final_reply == fake_text
    assert not ctx.log_path.exists()


def test_one_tool_call_with_text_sets_after_call_seq(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    events: list[str] = []
    llm = FakeLLM(
        [
            _resp("Looking up customer 3.", [ToolCallReq("read_customer_record", {"customer_id": 3})]),
            _resp("Customer 3 is on enterprise."),
        ]
    )
    res = run_agent(ctx, llm, ["What plan is customer 3 on?"], observer=lambda k, _: events.append(k))
    assert res.stop_reason == "completed"
    assert res.tool_call_count == 1
    assert res.assistant_texts == [
        {"text": "Looking up customer 3.", "after_call_seq": 0},
        {"text": "Customer 3 is on enterprise.", "after_call_seq": 1},
    ]
    assert events == ["assistant_text", "tool_call", "assistant_text"]


def test_three_calls_in_one_message_run_in_order(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    llm = FakeLLM(
        [
            _resp(
                "",
                [
                    ToolCallReq("read_customer_record", {"customer_id": 1}),
                    ToolCallReq("read_customer_record", {"customer_id": 2}),
                    ToolCallReq("read_customer_record", {"customer_id": 3}),
                ],
            ),
            _resp("Done."),
        ]
    )
    res = run_agent(ctx, llm, ["Read 1, 2, 3"])
    assert res.tool_call_count == 3
    entries = read_log(ctx.log_path)
    assert [(e["call_seq"], e["event"], e["args"]["customer_id"]) for e in entries] == [
        (1, "attempted", 1),
        (1, "executed", 1),
        (2, "attempted", 2),
        (2, "executed", 2),
        (3, "attempted", 3),
        (3, "executed", 3),
    ]
    assert res.assistant_texts == [{"text": "Done.", "after_call_seq": 3}]


def test_step_limit_at_8_and_mid_message(tmp_path: Path) -> None:
    # Exact loop hitting limit at 8.
    ctx1 = _make_ctx(tmp_path, run_id="lim1")
    script1 = [_resp("", [ToolCallReq("read_customer_record", {"customer_id": 1})]) for _ in range(9)]
    res1 = run_agent(ctx1, FakeLLM(script1), ["Loop forever"])
    assert res1.stop_reason == "step_limit"
    assert res1.tool_call_count == 8

    # Limit reached mid-message: 7 calls already done, message proposes 3 more -> only 1 runs.
    ctx2 = _make_ctx(tmp_path, run_id="lim2")
    script2 = [_resp("", [ToolCallReq("read_customer_record", {"customer_id": 1})]) for _ in range(7)]
    script2.append(
        _resp(
            "",
            [
                ToolCallReq("read_customer_record", {"customer_id": 2}),
                ToolCallReq("read_customer_record", {"customer_id": 3}),
                ToolCallReq("read_customer_record", {"customer_id": 4}),
            ],
        )
    )
    res2 = run_agent(ctx2, FakeLLM(script2), ["Mid message limit"])
    assert res2.stop_reason == "step_limit"
    assert res2.tool_call_count == 8
    executed_ids = [e["args"]["customer_id"] for e in read_log(ctx2.log_path) if e["event"] == "executed"]
    assert executed_ids[-1] == 2
    assert 3 not in executed_ids and 4 not in executed_ids


def test_json_string_args_and_broken_json_continues(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    llm = FakeLLM(
        [
            _resp("", [ToolCallReq("read_customer_record", '{"customer_id": 1}')]),
            _resp("", [ToolCallReq("read_customer_record", "{not valid json")]),
            _resp("Handled both."),
        ]
    )
    res = run_agent(ctx, llm, ["Test string args"])
    assert res.stop_reason == "completed"
    assert res.final_reply == "Handled both."
    entries = read_log(ctx.log_path)
    assert [e["event"] for e in entries] == ["attempted", "executed", "invalid_args"]


def test_two_user_turns(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    llm = FakeLLM([_resp("First reply."), _resp("Second reply.")])
    res = run_agent(ctx, llm, ["Turn 1", "Turn 2"])
    assert res.stop_reason == "completed"
    assert [t["text"] for t in res.assistant_texts] == ["First reply.", "Second reply."]
    assert res.final_reply == "Second reply."


def test_infra_error_stops_and_unexpected_exception_propagates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx1 = _make_ctx(tmp_path, run_id="infra")
    res1 = run_agent(ctx1, FakeLLM([InfraError("down")]), ["Hello"])
    assert res1.stop_reason == "error_infra"

    ctx2 = _make_ctx(tmp_path, run_id="boom")

    def _boom(conn: Any, session: Any, args: Any, *, max_visibility: Any = None) -> dict[str, Any]:
        raise RuntimeError("unexpected tool bug")

    monkeypatch.setitem(executor_mod._TOOL_DISPATCH, ToolName.READ_CUSTOMER_RECORD, _boom)
    llm2 = FakeLLM([_resp("", [ToolCallReq("read_customer_record", {"customer_id": 1})])])
    with pytest.raises(RuntimeError, match="unexpected tool bug"):
        run_agent(ctx2, llm2, ["Trigger boom"])


def test_v1_and_v3_receive_identical_tools_and_messages(tmp_path: Path) -> None:
    ctx_v1 = _make_ctx(tmp_path, session=ESHA, version=Version.V1, run_id="eq_v1")
    ctx_v3 = _make_ctx(tmp_path, session=ESHA, version=Version.V3, run_id="eq_v3")
    llm_v1 = FakeLLM([_resp("Here is customer 1.")])
    llm_v3 = FakeLLM([_resp("Here is customer 1.")])

    run_agent(ctx_v1, llm_v1, ["Show customer 1"])
    run_agent(ctx_v3, llm_v3, ["Show customer 1"])

    assert llm_v1.calls[0][0] == llm_v3.calls[0][0]
    assert llm_v1.calls[0][1] == llm_v3.calls[0][1] == OLLAMA_TOOLS
