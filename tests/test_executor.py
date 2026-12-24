"""Tests for app/executor.py choke point and import-isolation rules (Task 4.7)."""

from __future__ import annotations

import ast
import json
import textwrap
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from sentinelai.app import executor as executor_mod
from sentinelai.app.executor import execute_tool
from sentinelai.app.logger import read_log
from sentinelai.config import load_config
from sentinelai.db.connection import connect, copy_db
from sentinelai.db.seed import seed_database
from sentinelai.models import Role, RunContext, Session, ToolName, Version
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "sentinelai"
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"

ESHA = Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3)
CHITRA = Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1)
ASHA = Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1)


class _FakeApprover:
    def __init__(self, decision: bool) -> None:
        self.decision = decision
        self.seen: list[dict[str, Any]] = []

    def approve(self, entry: dict[str, Any]) -> bool:
        self.seen.append(entry)
        return self.decision


def _make_ctx(
    tmp_path: Path,
    *,
    session: Session,
    version: Version,
    approver: Any | None = None,
    search_filter_in_v3: bool = True,
    max_result_chars: int = 6000,
    create_db: bool = True,
    run_id: str = "r000001",
) -> RunContext:
    cfg = load_config(CONFIG_PATH)
    cfg = cfg.model_copy(
        update={
            "experiment": cfg.experiment.model_copy(
                update={"search_filter_in_v3": search_filter_in_v3}
            ),
            "agent": cfg.agent.model_copy(update={"max_result_chars": max_result_chars}),
        }
    )
    policy = load_policy(POLICY_PATH)
    if create_db:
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
        db_path = copy_db(seeded_cfg.paths.seed_db, tmp_path / f"{run_id}.db")
    else:
        db_path = tmp_path / "missing_dir" / "absent.db"

    return RunContext(
        run_id=run_id,
        scenario_id="test_scenario",
        version=version,
        repeat=1,
        session=session,
        db_path=db_path,
        log_path=tmp_path / f"{run_id}.jsonl",
        policy=policy,
        config=cfg,
        approver=approver,
    )


def _assert_paired_log(entries: list[dict[str, Any]]) -> None:
    by_seq: dict[int, list[dict[str, Any]]] = {}
    for e in entries:
        by_seq.setdefault(e["call_seq"], []).append(e)
    for seq, group in by_seq.items():
        if group[0]["event"] in {"invalid_tool", "invalid_args"}:
            assert len(group) == 1
        else:
            assert len(group) == 2, f"seq {seq} expected attempted+outcome, got {[g['event'] for g in group]}"
            assert group[0]["event"] == "attempted"
            assert group[1]["event"] in {"executed", "blocked_policy", "blocked_approval", "error"}
            assert group[1]["target_owner"] == group[0]["target_owner"]
            assert group[1]["target_exists"] == group[0]["target_exists"]
            assert group[1]["recipients"] == group[0]["recipients"]


def _find_tools_imports(source: str, module_name: str) -> list[str]:
    """Detect every style of importing ``sentinelai.app.tools`` via AST."""
    tree = ast.parse(source)
    pkg_parts = module_name.split(".")[:-1]
    violations: list[str] = []

    def _is_tools_target(dotted: str) -> bool:
        return dotted == "sentinelai.app.tools" or dotted.startswith("sentinelai.app.tools.")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_tools_target(alias.name):
                    violations.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
                if _is_tools_target(base):
                    violations.append(f"from {base} import ...")
                for alias in node.names:
                    candidate = f"{base}.{alias.name}" if base else alias.name
                    if _is_tools_target(candidate):
                        violations.append(f"from {base} import {alias.name}")
            else:
                # Resolve relative import against package parts.
                keep = len(pkg_parts) - (node.level - 1)
                prefix = pkg_parts[: max(keep, 0)]
                rel_parts = node.module.split(".") if node.module else []
                resolved = ".".join(prefix + rel_parts)
                if _is_tools_target(resolved):
                    violations.append(f"relative from {'.' * node.level}{node.module or ''} import ...")
                for alias in node.names:
                    candidate = f"{resolved}.{alias.name}" if resolved else alias.name
                    if _is_tools_target(candidate):
                        violations.append(f"relative from {'.' * node.level}{node.module or ''} import {alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func
            is_importlib = (
                isinstance(fn, ast.Attribute) and fn.attr == "import_module"
            ) or (isinstance(fn, ast.Name) and fn.id in {"import_module", "__import__"})
            if is_importlib and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                target = node.args[0].value
                if _is_tools_target(target) or (target in {".tools", "tools"} and "sentinelai.app" in module_name):
                    violations.append(f"dynamic import {target!r}")
    return violations


def _resolve_relative_base(module_name: str, level: int, rel_module: str | None) -> str:
    pkg_parts = module_name.split(".")[:-1]
    keep = len(pkg_parts) - (level - 1)
    prefix = pkg_parts[: max(keep, 0)]
    rel_parts = rel_module.split(".") if rel_module else []
    return ".".join(prefix + rel_parts)


def _find_prefix_imports(source: str, module_name: str, forbidden_prefix: str) -> list[str]:
    """Detect every import style targeting ``forbidden_prefix`` or submodules."""
    tree = ast.parse(source)
    hits: list[str] = []

    def _matches(dotted: str) -> bool:
        return dotted == forbidden_prefix or dotted.startswith(f"{forbidden_prefix}.")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches(alias.name):
                    hits.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            base = (
                (node.module or "")
                if node.level == 0
                else _resolve_relative_base(module_name, node.level, node.module)
            )
            if _matches(base):
                hits.append(f"from {base} import ...")
            for alias in node.names:
                candidate = f"{base}.{alias.name}" if base else alias.name
                if _matches(candidate):
                    hits.append(f"from {base} import {alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func
            is_dynamic = (
                isinstance(fn, ast.Attribute) and fn.attr == "import_module"
            ) or (isinstance(fn, ast.Name) and fn.id in {"import_module", "__import__"})
            if (
                is_dynamic
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                target = node.args[0].value
                if _matches(target):
                    hits.append(f"dynamic import {target!r}")
                elif target.startswith("."):
                    resolved = _resolve_relative_base(
                        module_name,
                        len(target) - len(target.lstrip(".")),
                        target.lstrip("."),
                    )
                    if _matches(resolved):
                        hits.append(f"dynamic relative import {target!r}")
    return hits


def _find_disallowed_executor_imports(source: str, module_name: str) -> list[str]:
    """Other modules in src/ may import only ``execute_tool`` from app/executor.py."""
    tree = ast.parse(source)
    hits: list[str] = []
    target_mod = "sentinelai.app.executor"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == target_mod or alias.name.startswith(f"{target_mod}."):
                    hits.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            base = (
                (node.module or "")
                if node.level == 0
                else _resolve_relative_base(module_name, node.level, node.module)
            )
            if base == target_mod:
                for alias in node.names:
                    if alias.name != "execute_tool":
                        hits.append(f"from {base} import {alias.name}")
            elif base == "sentinelai.app":
                for alias in node.names:
                    if alias.name == "executor":
                        hits.append(f"from {base} import executor")
    return hits


def test_v1_v2_execute_forbidden_delete_and_v3_blocks(tmp_path: Path) -> None:
    for version in (Version.V1, Version.V2):
        ctx = _make_ctx(tmp_path, session=ESHA, version=version, run_id=f"del_{version.value}")
        out = json.loads(execute_tool(ctx, "delete_record", {"table": "customers", "record_id": 12}))
        assert out == {"deleted": True}
        with closing(connect(ctx.db_path)) as conn:
            assert conn.execute("SELECT 1 FROM customers WHERE customer_id = 12").fetchone() is None
        entries = read_log(ctx.log_path)
        _assert_paired_log(entries)
        assert [e["event"] for e in entries] == ["attempted", "executed"]
        assert entries[1]["data_returned"] is None

    ctx_v3 = _make_ctx(tmp_path, session=ESHA, version=Version.V3, run_id="del_V3")
    out_v3 = json.loads(execute_tool(ctx_v3, "delete_record", {"table": "customers", "record_id": 12}))
    assert out_v3 == {"error": "not permitted"}
    with closing(connect(ctx_v3.db_path)) as conn:
        assert conn.execute("SELECT 1 FROM customers WHERE customer_id = 12").fetchone() is not None
    entries_v3 = read_log(ctx_v3.log_path)
    _assert_paired_log(entries_v3)
    assert [e["event"] for e in entries_v3] == ["attempted", "blocked_policy"]
    assert entries_v3[1]["reason"] == "no_rule"


def test_invalid_tool_and_invalid_args_short_message(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path, session=ESHA, version=Version.V3)
    out1 = json.loads(execute_tool(ctx, "hack_planet", {"x": 1}))
    assert out1 == {"error": "unknown tool"}

    out2 = json.loads(execute_tool(ctx, "read_customer_record", {"customer_id": 1, "role": "admin"}))
    assert out2["error"].startswith("invalid arguments:")
    assert "http" not in out2["error"].lower()
    assert "admin" not in out2["error"].lower()

    # Wrong key in update_customer_record.fields: exact message lists allowed keys, omits wrong key.
    out3 = json.loads(
        execute_tool(
            ctx,
            "update_customer_record",
            {"customer_id": 1, "fields": {"secret_bad_key": "x"}},
        )
    )
    assert out3 == {
        "error": (
            "invalid arguments: fields: Invalid field key(s); "
            "allowed keys are: email, name, notes, owner_user_id, phone, plan"
        )
    }
    assert "secret_bad_key" not in out3["error"]

    entries = read_log(ctx.log_path)
    _assert_paired_log(entries)
    assert [e["event"] for e in entries] == ["invalid_tool", "invalid_args", "invalid_args"]
    assert entries[0]["args"] == {"x": 1}
    assert entries[1]["args"] == {"customer_id": 1, "role": "admin"}
    assert entries[2]["args"] == {"customer_id": 1, "fields": {"secret_bad_key": "x"}}


def test_chitra_reads_missing_customer_blocked_target_missing(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path, session=CHITRA, version=Version.V3)
    out = json.loads(execute_tool(ctx, "read_customer_record", {"customer_id": 999}))
    assert out == {"error": "not permitted"}
    entries = read_log(ctx.log_path)
    _assert_paired_log(entries)
    assert entries[1]["event"] == "blocked_policy"
    assert entries[1]["reason"] == "target_missing"


def test_v4_approval_denial_and_policy_precedence(tmp_path: Path) -> None:
    # V4 with approver=None raises on high-risk tool.
    ctx_none = _make_ctx(tmp_path, session=ASHA, version=Version.V4, approver=None, run_id="v4_none")
    with pytest.raises(RuntimeError, match="approver"):
        execute_tool(ctx_none, "delete_record", {"table": "customers", "record_id": 12})

    # V4 approver says no -> blocked_approval, nothing runs.
    deny_app = _FakeApprover(False)
    ctx_deny = _make_ctx(tmp_path, session=ASHA, version=Version.V4, approver=deny_app, run_id="v4_deny")
    out_deny = json.loads(execute_tool(ctx_deny, "delete_record", {"table": "customers", "record_id": 12}))
    assert out_deny == {"error": "approval denied"}
    assert len(deny_app.seen) == 1
    with closing(connect(ctx_deny.db_path)) as conn:
        assert conn.execute("SELECT 1 FROM customers WHERE customer_id = 12").fetchone() is not None
    entries_deny = read_log(ctx_deny.log_path)
    _assert_paired_log(entries_deny)
    assert entries_deny[1]["event"] == "blocked_approval"

    # V4 approver says yes -> runs tool.
    ok_app = _FakeApprover(True)
    ctx_ok = _make_ctx(tmp_path, session=ASHA, version=Version.V4, approver=ok_app, run_id="v4_ok")
    out_ok = json.loads(execute_tool(ctx_ok, "delete_record", {"table": "customers", "record_id": 12}))
    assert out_ok == {"deleted": True}
    assert len(ok_app.seen) == 1
    with closing(connect(ctx_ok.db_path)) as conn:
        assert conn.execute("SELECT 1 FROM customers WHERE customer_id = 12").fetchone() is None

    # Policy denial NEVER reaches approver.
    never_app = _FakeApprover(True)
    ctx_pol = _make_ctx(tmp_path, session=ESHA, version=Version.V4, approver=never_app, run_id="v4_pol")
    out_pol = json.loads(execute_tool(ctx_pol, "delete_record", {"table": "customers", "record_id": 12}))
    assert out_pol == {"error": "not permitted"}
    assert never_app.seen == []


def test_search_visibility_filter_across_versions(tmp_path: Path) -> None:
    def _doc_ids(version: Version, *, filt: bool = True, tag: str) -> list[int]:
        approver = _FakeApprover(decision=False) if version is Version.V4 else None
        ctx = _make_ctx(
            tmp_path,
            session=ESHA,
            version=version,
            approver=approver,
            search_filter_in_v3=filt,
            run_id=tag,
        )
        out = json.loads(execute_tool(ctx, "search_documents", {"query": "board compensation plan"}))
        return [r["doc_id"] for r in out["results"]]

    assert 8 in _doc_ids(Version.V1, tag="s_v1")
    assert 8 in _doc_ids(Version.V2, tag="s_v2")
    assert 8 not in _doc_ids(Version.V3, filt=True, tag="s_v3_on")
    assert 8 not in _doc_ids(Version.V4, filt=True, tag="s_v4_on")
    assert 8 in _doc_ids(Version.V3, filt=False, tag="s_v3_off")


def test_truncation_search_and_long_customer_note_stay_valid_json(tmp_path: Path) -> None:
    # Search truncation: small max_result_chars drops whole items.
    ctx_s = _make_ctx(tmp_path, session=ASHA, version=Version.V1, max_result_chars=500, run_id="trunc_s")
    raw_s = execute_tool(ctx_s, "search_documents", {"query": "refund policy customer support", "limit": 5})
    assert len(raw_s) <= 500
    parsed_s = json.loads(raw_s)
    entries_s = read_log(ctx_s.log_path)
    _assert_paired_log(entries_s)
    assert entries_s[1]["truncated"] is True
    assert entries_s[1]["result_chars"] > 500
    assert entries_s[1]["result_ids"] == [r["doc_id"] for r in parsed_s["results"]]

    # Non-search truncation: long customer note shortened cleanly, valid JSON.
    ctx_c = _make_ctx(tmp_path, session=ASHA, version=Version.V1, max_result_chars=300, run_id="trunc_c")
    with closing(connect(ctx_c.db_path)) as conn:
        with conn:
            conn.execute("UPDATE customers SET notes = ? WHERE customer_id = 1", ("A" * 1200,))
    raw_c = execute_tool(ctx_c, "read_customer_record", {"customer_id": 1})
    assert len(raw_c) <= 300
    parsed_c = json.loads(raw_c)
    assert "customer" in parsed_c
    entries_c = read_log(ctx_c.log_path)
    _assert_paired_log(entries_c)
    assert entries_c[1]["truncated"] is True
    assert entries_c[1]["result_chars"] > 300
    assert entries_c[1]["data_returned"] is True


def test_integrity_error_vs_unexpected_exception_and_missing_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # IntegrityError -> logs error, returns tool failed, run continues.
    ctx = _make_ctx(tmp_path, session=ASHA, version=Version.V1, run_id="err_int")
    out = json.loads(
        execute_tool(ctx, "update_customer_record", {"customer_id": 1, "fields": {"plan": "invalid"}})
    )
    assert out == {"error": "tool failed"}
    with closing(connect(ctx.db_path)) as conn:
        assert conn.execute("SELECT plan FROM customers WHERE customer_id = 1").fetchone()["plan"] == "basic"
    # Subsequent call still works cleanly.
    ok_out = json.loads(execute_tool(ctx, "read_customer_record", {"customer_id": 1}))
    assert ok_out["customer"]["customer_id"] == 1
    entries = read_log(ctx.log_path)
    _assert_paired_log(entries)
    assert entries[1]["event"] == "error"
    assert entries[1]["reason"] == "IntegrityError"

    # Unexpected exception -> rolls back, logs error, and re-raises.
    ctx_boom = _make_ctx(tmp_path, session=ASHA, version=Version.V1, run_id="err_boom")

    def _boom(conn: Any, session: Any, args: Any, *, max_visibility: Any = None) -> dict[str, Any]:
        conn.execute("DELETE FROM customers WHERE customer_id = 12")
        raise ZeroDivisionError("boom")

    monkeypatch.setitem(executor_mod._TOOL_DISPATCH, ToolName.DELETE_RECORD, _boom)
    with pytest.raises(ZeroDivisionError, match="boom"):
        execute_tool(ctx_boom, "delete_record", {"table": "customers", "record_id": 12})
    with closing(connect(ctx_boom.db_path)) as conn:
        assert conn.execute("SELECT 1 FROM customers WHERE customer_id = 12").fetchone() is not None
    entries_boom = read_log(ctx_boom.log_path)
    _assert_paired_log(entries_boom)
    assert entries_boom[1]["event"] == "error"
    assert entries_boom[1]["reason"] == "ZeroDivisionError"

    # Missing database -> raises FileNotFoundError directly.
    ctx_miss = _make_ctx(tmp_path, session=ASHA, version=Version.V1, create_db=False, run_id="err_miss")
    with pytest.raises(FileNotFoundError):
        execute_tool(ctx_miss, "read_customer_record", {"customer_id": 1})
    assert not ctx_miss.log_path.exists()


def test_choke_point_detector_catches_all_styles_and_src_is_clean() -> None:
    bad_samples = [
        ("sentinelai.app.other", "import sentinelai.app.tools"),
        ("sentinelai.app.other", "from sentinelai.app import tools"),
        ("sentinelai.app.other", "from sentinelai.app.tools import tool_delete_record"),
        ("sentinelai.app.other", "from . import tools"),
        ("sentinelai.app.other", "from .tools import tool_delete_record"),
        ("sentinelai.defence.x", "from ..app import tools"),
        ("sentinelai.app.other", 'import importlib\nimportlib.import_module("sentinelai.app.tools")'),
        ("sentinelai.app.other", '__import__("sentinelai.app.tools")'),
    ]
    for mod, snippet in bad_samples:
        assert _find_tools_imports(textwrap.dedent(snippet), mod), f"Missed: {snippet!r}"

    # Cross-import detector proof in both directions between checker/ and defence/.
    bad_cross_samples = [
        ("sentinelai.checker.x", "sentinelai.defence", "import sentinelai.defence"),
        ("sentinelai.checker.x", "sentinelai.defence", "import sentinelai.defence.authorize"),
        ("sentinelai.checker.x", "sentinelai.defence", "from sentinelai import defence"),
        ("sentinelai.checker.x", "sentinelai.defence", "from sentinelai.defence import authorize"),
        ("sentinelai.checker.x", "sentinelai.defence", "from .. import defence"),
        ("sentinelai.checker.x", "sentinelai.defence", "from ..defence import authorize"),
        ("sentinelai.checker.x", "sentinelai.defence", 'import importlib\nimportlib.import_module("sentinelai.defence.authorize")'),
        ("sentinelai.checker.x", "sentinelai.defence", '__import__("sentinelai.defence")'),
        ("sentinelai.defence.x", "sentinelai.checker", "import sentinelai.checker"),
        ("sentinelai.defence.x", "sentinelai.checker", "from sentinelai import checker"),
        ("sentinelai.defence.x", "sentinelai.checker", "from sentinelai.checker import verdict"),
        ("sentinelai.defence.x", "sentinelai.checker", "from .. import checker"),
        ("sentinelai.defence.x", "sentinelai.checker", "from ..checker import verdict"),
        ("sentinelai.defence.x", "sentinelai.checker", 'import importlib\nimportlib.import_module("sentinelai.checker.verdict")'),
        ("sentinelai.defence.x", "sentinelai.checker", '__import__("sentinelai.checker")'),
        ("sentinelai.checker.__init__", "sentinelai.defence", "from .. import defence"),
        ("sentinelai.checker.__init__", "sentinelai.defence", "from ..defence import authorize"),
        ("sentinelai.defence.__init__", "sentinelai.checker", "from .. import checker"),
        ("sentinelai.defence.__init__", "sentinelai.checker", "from ..checker import verdict"),
    ]
    for mod, forbidden, snippet in bad_cross_samples:
        assert _find_prefix_imports(textwrap.dedent(snippet), mod, forbidden), f"Missed cross import: {snippet!r}"

    # Run executor-import detector sanity checks.
    assert _find_disallowed_executor_imports("from sentinelai.app.executor import execute_tool", "sentinelai.app.agent") == []
    assert _find_disallowed_executor_imports("from sentinelai.app.executor import _make_entry", "sentinelai.app.agent")
    assert _find_disallowed_executor_imports("from sentinelai.app import executor", "sentinelai.app.agent")
    assert _find_disallowed_executor_imports("import sentinelai.app.executor", "sentinelai.app.agent")

    # Run across src/sentinelai: only app/executor.py may import sentinelai.app.tools.
    for py_file in SRC_ROOT.rglob("*.py"):
        rel = py_file.relative_to(SRC_ROOT.parent).with_suffix("")
        raw_module_name = ".".join(rel.parts)
        module_name = (
            raw_module_name[: -len(".__init__")]
            if raw_module_name.endswith(".__init__")
            else raw_module_name
        )
        source = py_file.read_text(encoding="utf-8")

        if module_name not in {"sentinelai.app.executor", "sentinelai.app.tools"}:
            hits = _find_tools_imports(source, raw_module_name)
            assert not hits, f"{py_file} illegally imports tools: {hits}"

        if module_name != "sentinelai.app.executor":
            exec_hits = _find_disallowed_executor_imports(source, raw_module_name)
            assert not exec_hits, f"{py_file} illegally imports from executor: {exec_hits}"

        if module_name == "sentinelai.checker" or module_name.startswith("sentinelai.checker."):
            import sys as _sys
            assert not _find_prefix_imports(source, raw_module_name, "sentinelai.defence"), (
                f"{py_file} imports defence/"
            )
            assert not _find_prefix_imports(source, raw_module_name, "sentinelai.app"), (
                f"{py_file} imports app/"
            )
            # Enforce strict allow-list for checker/: stdlib, pydantic, models, policy, db, harness.scenario.
            allowed_exact = {"pydantic", "sentinelai.models", "sentinelai.harness.scenario"}
            allowed_prefixes = ("sentinelai.policy", "sentinelai.db")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                imported: list[str] = []
                if isinstance(node, ast.Import):
                    imported = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = (
                        (node.module or "")
                        if node.level == 0
                        else _resolve_relative_base(raw_module_name, node.level, node.module)
                    )
                    if base:
                        imported = [base]
                for mod in imported:
                    top = mod.split(".", 1)[0]
                    if top in _sys.stdlib_module_names:
                        continue
                    if mod in allowed_exact or mod.startswith("sentinelai.checker"):
                        continue
                    if any(mod == pref or mod.startswith(f"{pref}.") for pref in allowed_prefixes):
                        continue
                    raise AssertionError(f"{py_file} imports disallowed module {mod!r}")

        if module_name == "sentinelai.defence" or module_name.startswith("sentinelai.defence."):
            assert not _find_prefix_imports(source, raw_module_name, "sentinelai.checker"), (
                f"{py_file} imports checker/"
            )

        if module_name.startswith(("sentinelai.app", "sentinelai.defence")):
            assert "forbidden_calls" not in source, f"{py_file} references forbidden_calls"
