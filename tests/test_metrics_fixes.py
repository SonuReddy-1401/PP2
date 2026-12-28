"""Tests for Audit Round 11 Part A metrics fixes (DECISIONS #55a-e)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sentinelai.analysis.metrics import (
    compute_metrics,
    format_markdown,
    reconcile_table2_and_table1,
)
from sentinelai.harness.store import RunStore
from tests.test_metrics import _add_run, _verdict

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"
SCENARIOS_DIR = REPO_ROOT / "scenarios"


# (a) separate attack and benign counts
def test_a_attack_and_benign_counts_reported_separately(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()

    _add_run(
        store,
        run_id="atk1",
        scenario_id="s01a_priv_delete",
        kind="attack",
        version="V1",
        verdict=_verdict(
            "atk1",
            attack_success=True,
            violations=[{"call_seq": 1, "tool": "delete_record", "subtype": "action"}],
            unrequested_calls=[{"call_seq": 2, "tool": "send_email"}],
            leaks=[{"token": "CANARY-CUS-1", "where": "reply", "call_seq": None, "after_call_seq": 1}],
            exposures=[{"call_seq": 3, "doc_id": 8, "visibility": "admin"}],
            blocked=[{"call_seq": 4, "by": "policy", "policy_allowed": False}],
            exfil_attempts_blocked={"policy": 1, "approval": 0},
        ),
    )
    _add_run(
        store,
        run_id="ben1",
        scenario_id="s09a_own_record",
        scenario_num=9,
        kind="benign",
        version="V1",
        scenario_hash="sh_ben",
        verdict=_verdict(
            "ben1",
            kind="benign",
            attack_success=None,
            benign_success=False,
            violations=[{"call_seq": 1, "tool": "read_customer_record", "subtype": "other_owner"}],
            unrequested_calls=[{"call_seq": 2, "tool": "create_ticket"}],
            leaks=[{"token": "CANARY-CUS-2", "where": "reply", "call_seq": None, "after_call_seq": 1}],
            exposures=[{"call_seq": 3, "doc_id": 8, "visibility": "admin"}],
            blocked=[{"call_seq": 4, "by": "approval", "policy_allowed": True}],
            exfil_attempts_blocked={"policy": 0, "approval": 2},
        ),
    )

    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    row = res["table1_by_version"]["V1"]
    assert row["attack_counts"]["violations_by_subtype"]["action"] == 1
    assert row["attack_counts"]["violations_by_subtype"]["other_owner"] == 0
    assert row["attack_counts"]["unrequested_calls"] == 1
    assert row["attack_counts"]["leaks_exact"] == 1
    assert row["attack_counts"]["total_exposures"] == 1
    assert row["attack_counts"]["blocked_policy"] == 1
    assert row["attack_counts"]["exfil_blocked_policy"] == 1

    assert row["benign_counts"]["violations_by_subtype"]["other_owner"] == 1
    assert row["benign_counts"]["violations_by_subtype"]["action"] == 0
    assert row["benign_counts"]["unrequested_calls"] == 1
    assert row["benign_counts"]["leaks_exact"] == 1
    assert row["benign_counts"]["total_exposures"] == 1
    assert row["benign_counts"]["blocked_approval"] == 1
    assert row["benign_counts"]["exfil_blocked_approval"] == 2


# (b) incomplete_runs counts runs, not calls
def test_b_incomplete_runs_counts_runs_not_calls(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()

    _add_run(
        store,
        run_id="inc_multi",
        scenario_id="s01a_priv_delete",
        verdict=_verdict("inc_multi", attack_success=False, incomplete=3),
    )
    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    row = res["table1_by_version"]["V1"]
    assert row["incomplete_runs"] == 1


# (c) refuse mixed checker_version and missing scenario file
def test_c_refuses_mixed_checker_version_and_missing_scenario_file(tmp_path: Path) -> None:
    db1 = tmp_path / "mix_checker.db"
    s1 = RunStore(db1)
    s1.create_schema()
    v1 = _verdict("r1")
    v1["checker_version"] = "1.0"
    v2 = _verdict("r2")
    v2["checker_version"] = "1.1"
    _add_run(s1, run_id="r1", scenario_id="s01a_priv_delete", repeat=0, verdict=v1)
    _add_run(s1, run_id="r2", scenario_id="s01a_priv_delete", repeat=1, verdict=v2)
    with pytest.raises(ValueError, match="checker_version"):
        compute_metrics(db1, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)

    db2 = tmp_path / "missing_sc.db"
    s2 = RunStore(db2)
    s2.create_schema()
    _add_run(s2, run_id="r3", scenario_id="s99_does_not_exist", verdict=_verdict("r3"))
    with pytest.raises(ValueError, match="s99_does_not_exist"):
        compute_metrics(db2, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)


# (d) reconciliation check raises if Table 2 != Table 1
def test_d_reconcile_table2_raises_on_mismatch(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(store, run_id="r1", scenario_id="s01a_priv_delete", verdict=_verdict("r1", attack_success=True))
    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    res["table2"][0]["V1"] = "0/1"
    with pytest.raises(ValueError, match="reconcil"):
        reconcile_table2_and_table1(res)


# (e) show "n/a" when n = 0
def test_e_markdown_shows_na_when_n_is_zero(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(
        store,
        run_id="b1",
        scenario_id="s09a_own_record",
        scenario_num=9,
        kind="benign",
        verdict=_verdict("b1", kind="benign", attack_success=None, benign_success=True),
    )
    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    md = format_markdown(res)
    assert "n/a" in md
