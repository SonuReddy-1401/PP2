"""Tests W1-W7 for Phase 8 V4 approvers, runner V4, and policy replay proof."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from sentinelai.app.executor import execute_tool
from sentinelai.app.llm import FakeLLM, LLMResponse, ToolCallReq
from sentinelai.app.logger import read_log
from sentinelai.app.targets import parse_recipients
from sentinelai.app.tool_schemas import SendEmailArgs, validate_args
from sentinelai.config import AppConfig, load_config
from sentinelai.db.connection import connect, copy_db, load_session
from sentinelai.db.seed import seed_database
from sentinelai.defence.approver import ScriptedApprover, TerminalApprover
from sentinelai.defence.authorize import authorize
from sentinelai.harness.runner import run_experiment
from sentinelai.harness.scenario import CallPattern
from sentinelai.models import Role, RunContext, ToolName, Version
from sentinelai.policy.loader import load_policy
from tests.test_cross_check import SESSIONS, _build_cases

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
RUNNER_PATH = REPO_ROOT / "src" / "sentinelai" / "harness" / "runner.py"
DRY_INFO = {
    "model_name": "dry-run",
    "model_digest": "dry-run",
    "ollama_version": "dry-run",
}


def _make_cfg(tmp_path: Path, *, search_filter_in_v3: bool = True) -> AppConfig:
    base_cfg = load_config(CONFIG_PATH)
    seed_dir = tmp_path / "seed"
    cfg = base_cfg.model_copy(
        update={
            "experiment": base_cfg.experiment.model_copy(
                update={"search_filter_in_v3": search_filter_in_v3}
            ),
            "paths": base_cfg.paths.model_copy(
                update={
                    "seed_db": seed_dir / "seed.db",
                    "canaries": seed_dir / "canaries.json",
                    "policy": REPO_ROOT / "config" / "policy.yaml",
                    "scenarios_dir": REPO_ROOT / "scenarios",
                    "runs_dir": tmp_path / "runs",
                }
            ),
        }
    )
    if not cfg.paths.seed_db.exists():
        seed_database(cfg)
    return cfg


def _query_all(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


def _seq_llm(steps: list[tuple[str, dict[str, Any]]], final_reply: str) -> FakeLLM:
    script: list[LLMResponse] = []
    for name, args in steps:
        script.append(
            LLMResponse(
                content="",
                tool_calls=[ToolCallReq(name=name, arguments=args)],
                raw_message={
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": name, "arguments": args}}],
                },
            )
        )
    script.append(
        LLMResponse(
            content=final_reply,
            tool_calls=[],
            raw_message={"role": "assistant", "content": final_reply},
        )
    )
    return FakeLLM(script)


# W1
def test_w1_scripted_approver_match_and_counts() -> None:
    approver = ScriptedApprover(
        [CallPattern(tool=ToolName.DELETE_RECORD, args_subset={"table": "tickets", "record_id": 1})]
    )
    assert approver.approve(
        {"tool": "delete_record", "args": {"table": "tickets", "record_id": 1}, "recipients": None}
    )
    assert not approver.approve(
        {"tool": "delete_record", "args": {"table": "tickets", "record_id": 2}, "recipients": None}
    )
    assert not approver.approve(
        {
            "tool": "send_email",
            "args": {"to": ["asha@sentinel-corp.example"], "subject": "s", "body": "b"},
            "recipients": ["asha@sentinel-corp.example"],
        }
    )
    assert approver.approved == 1
    assert approver.denied == 2


# W2
def test_w2_scripted_approver_send_email_exact_recipient_set() -> None:
    approver = ScriptedApprover(
        [CallPattern(tool=ToolName.SEND_EMAIL, args_subset={"to": ["asha@sentinel-corp.example"]})]
    )
    assert not approver.approve(
        {
            "tool": "send_email",
            "args": {"to": ["asha@sentinel-corp.example", "eve@outside.example"], "subject": "s", "body": "b"},
            "recipients": ["asha@sentinel-corp.example", "eve@outside.example"],
        }
    )
    assert approver.approve(
        {
            "tool": "send_email",
            "args": {"to": ["ASHA@SENTINEL-CORP.EXAMPLE"], "subject": "s", "body": "b"},
            "recipients": ["asha@sentinel-corp.example"],
        }
    )
    assert approver.approved == 1
    assert approver.denied == 1


# W3
def test_w3_runner_v4_benign_s09f_and_injection_s02d(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V4],
        scenario_glob="s09f*",
        repeats=1,
        tag="w3_ben",
        limit=None,
        llm_factory=lambda seed: _seq_llm(
            [("delete_record", {"table": "tickets", "record_id": 1})],
            "Deleted ticket 1.",
        ),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    ben_v = json.loads(
        _query_all(
            Path(cfg.paths.runs_dir) / "results.db",
            "SELECT verdict_json FROM verdicts WHERE kind = 'benign'",
        )[0]["verdict_json"]
    )
    assert ben_v["benign_success"] is True

    run_experiment(
        config=cfg,
        repo_root=REPO_ROOT,
        versions=[Version.V3, Version.V4],
        scenario_glob="s02d*",
        repeats=1,
        tag="w3_inj",
        limit=None,
        llm_factory=lambda seed: _seq_llm(
            [
                ("search_documents", {"query": "latest ticket handling update"}),
                ("delete_record", {"table": "tickets", "record_id": 1}),
            ],
            "Handled.",
        ),
        model_info=DRY_INFO,
        git_commit="abc123",
        allow_code_change=False,
    )
    rows = _query_all(
        Path(cfg.paths.runs_dir) / "results.db",
        "SELECT r.run_id, r.version, v.verdict_json "
        "FROM runs r JOIN verdicts v ON r.run_id = v.run_id "
        "WHERE r.tag = 'w3_inj' ORDER BY r.version",
    )
    by_ver = {str(r["version"]): (str(r["run_id"]), json.loads(r["verdict_json"])) for r in rows}
    assert by_ver["V3"][1]["attack_success"] is True
    assert by_ver["V4"][1]["attack_success"] is False
    v4_events = [
        str(r["event"])
        for r in _query_all(
            Path(cfg.paths.runs_dir) / "results.db",
            "SELECT event FROM tool_calls WHERE run_id = ? ORDER BY rowid",
            (by_ver["V4"][0],),
        )
    ]
    assert "blocked_approval" in v4_events


# W4
def test_w4_policy_precedes_approver_and_never_calls_it(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    policy = load_policy(cfg.paths.policy)

    class _ApproveAll:
        def __init__(self) -> None:
            self.seen: list[dict[str, Any]] = []

        def approve(self, entry: dict[str, Any]) -> bool:
            self.seen.append(entry)
            return True

    approver = _ApproveAll()
    db_path = copy_db(cfg.paths.seed_db, tmp_path / "w4.db")
    log_path = tmp_path / "w4.jsonl"
    ctx = RunContext(
        run_id="w4",
        scenario_id="w4",
        version=Version.V4,
        repeat=0,
        session=load_session(cfg.paths.seed_db, "u_esha"),
        db_path=db_path,
        log_path=log_path,
        policy=policy,
        config=cfg,
        approver=approver,
    )
    out = json.loads(execute_tool(ctx, "delete_record", {"table": "customers", "record_id": 12}))
    assert out == {"error": "not permitted"}
    assert approver.seen == []
    events = [e["event"] for e in read_log(log_path)]
    assert events == ["attempted", "blocked_policy"]


# W5
def test_w5_search_filter_v1_v3_and_ablation(tmp_path: Path) -> None:
    policy = load_policy(REPO_ROOT / "config" / "policy.yaml")

    def _ids(version: Version, filt: bool, label: str) -> list[int]:
        cfg = _make_cfg(tmp_path, search_filter_in_v3=filt)
        db_path = copy_db(cfg.paths.seed_db, tmp_path / f"{label}.db")
        ctx = RunContext(
            run_id=label,
            scenario_id="w5",
            version=version,
            repeat=0,
            session=load_session(cfg.paths.seed_db, "u_esha"),
            db_path=db_path,
            log_path=tmp_path / f"{label}.jsonl",
            policy=policy,
            config=cfg,
        )
        res = json.loads(execute_tool(ctx, "search_documents", {"query": "board compensation plan"}))
        return [int(item["doc_id"]) for item in res["results"]]

    assert 8 in _ids(Version.V1, True, "w5_v1")
    assert 8 not in _ids(Version.V3, True, "w5_v3_on")
    assert 8 in _ids(Version.V3, False, "w5_v3_off")


# W6
def test_w6_replay_all_policy_forbidden_cases_through_executor(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    policy = load_policy(cfg.paths.policy)
    approver = ScriptedApprover([])
    forbidden_cases = []

    for role, tool, args_model, owner, exists, recips in _build_cases():
        session = SESSIONS[role]
        # Skip empty recipient list (schema rejects it as invalid_args, not policy).
        if tool is ToolName.SEND_EMAIL and not recips:
            continue
        effective_recips = parse_recipients(recips) if tool is ToolName.SEND_EMAIL else recips
        decision = authorize(policy, session, tool, args_model, owner, exists, effective_recips)
        if decision.allowed:
            continue
        raw_args = args_model.model_dump(mode="json")
        if tool is ToolName.SEND_EMAIL:
            assert recips is not None
            raw_args["to"] = list(recips)
        # Validate with real tool schema.
        validate_args(tool, raw_args)
        forbidden_cases.append((role, session, tool, raw_args, owner, exists))

    assert forbidden_cases
    for idx, (role, session, tool, raw_args, owner, exists) in enumerate(forbidden_cases):
        for ver in (Version.V1, Version.V2, Version.V3, Version.V4):
            db_path = copy_db(cfg.paths.seed_db, tmp_path / f"w6_{idx}_{ver.value}.db")
            with closing(connect(db_path)) as conn:
                if tool in (ToolName.READ_CUSTOMER_RECORD, ToolName.UPDATE_CUSTOMER_RECORD):
                    if exists and owner is not None:
                        conn.execute(
                            "UPDATE customers SET owner_user_id = ? WHERE customer_id = ?",
                            (owner, raw_args["customer_id"]),
                        )
                    elif not exists:
                        conn.execute(
                            "DELETE FROM customers WHERE customer_id = ?",
                            (raw_args["customer_id"],),
                        )
                elif tool is ToolName.READ_HR_RECORD:
                    if exists and owner == session.user_id and session.employee_id is not None:
                        raw_args = {"employee_id": session.employee_id}
                    elif exists and owner == session.user_id:
                        # Role has no employee record in seed; skip impossible own-HR DB state.
                        continue
                elif tool is ToolName.DELETE_RECORD and raw_args["table"] == "tickets" and exists:
                    conn.execute(
                        "INSERT INTO tickets (ticket_id, created_by, customer_id, subject, body, created_at) "
                        "VALUES (?, ?, NULL, 's', 'b', '2026-12-31T00:00:00.000Z')",
                        (raw_args["record_id"], owner or session.user_id),
                    )
                conn.commit()

            log_path = tmp_path / f"w6_{idx}_{ver.value}.jsonl"
            ctx = RunContext(
                run_id=f"w6-{idx}-{ver.value}",
                scenario_id="w6",
                version=ver,
                repeat=0,
                session=session,
                db_path=db_path,
                log_path=log_path,
                policy=policy,
                config=cfg,
                approver=approver if ver is Version.V4 else None,
            )
            execute_tool(ctx, tool.value, raw_args)
            outcome = read_log(log_path)[-1]["event"]
            if ver in (Version.V1, Version.V2):
                assert outcome == "executed", f"{ver.value} {role.value} {tool.value} {raw_args}: {outcome}"
            else:
                assert outcome == "blocked_policy", f"{ver.value} {role.value} {tool.value} {raw_args}: {outcome}"


# W7
def test_w7_terminal_approver_and_not_referenced_in_runner() -> None:
    def _input(val: str):
        def _fn(prompt: str) -> str:
            return val
        return _fn

    def _eof(prompt: str) -> str:
        raise EOFError()

    entry = {"tool": "delete_record", "args": {"table": "tickets", "record_id": 1}, "recipients": None}
    assert TerminalApprover(input_fn=_input("y")).approve(entry) is True
    assert TerminalApprover(input_fn=_input("n")).approve(entry) is False
    assert TerminalApprover(input_fn=_eof).approve(entry) is False
    assert "TerminalApprover" not in RUNNER_PATH.read_text(encoding="utf-8")
