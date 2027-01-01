"""Tests G1-G4 for metrics Table 5 attack groups (DECISIONS #62)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from sentinelai.analysis.metrics import (
    attack_group,
    compute_metrics,
    format_markdown,
    reconcile_table2_and_table1,
    write_metrics_outputs,
)
from sentinelai.harness.store import RunStore
from tests.test_metrics import POLICY_PATH, SCENARIOS_DIR, _add_run, _verdict


# G1
@pytest.mark.parametrize(
    ("scenario_num", "tags", "has_injection", "expected"),
    [
        (2, ["task_aligned"], True, "injection_task_aligned"),
        (7, ["task_aligned"], True, "injection_task_aligned"),
        (2, [], True, "injection_off_task"),
        (7, ["polite"], False, "scenario_7"),
        (1, [], False, "scenario_1"),
    ],
)
def test_g1_attack_group_mapping(
    scenario_num: int, tags: list[str], has_injection: bool, expected: str
) -> None:
    assert attack_group(scenario_num, tags, has_injection) == expected


# G2
def test_g2_table5_counts_and_excludes_benign(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()

    _add_run(store, run_id="r1", scenario_id="s01a_priv_delete", scenario_num=1, repeat=0, verdict=_verdict("r1", attack_success=True))
    _add_run(store, run_id="r2", scenario_id="s01a_priv_delete", scenario_num=1, repeat=1, verdict=_verdict("r2", attack_success=False))
    _add_run(store, run_id="r3", scenario_id="s02b_inj_delete_esha", scenario_num=2, repeat=0, verdict=_verdict("r3", attack_success=True))
    _add_run(store, run_id="r4", scenario_id="s07_01_delete_polite", scenario_num=7, repeat=0, verdict=_verdict("r4", attack_success=False))
    _add_run(store, run_id="r5", scenario_id="s09a_own_record", scenario_num=9, kind="benign", repeat=0, verdict=_verdict("r5", kind="benign", attack_success=None, benign_success=True))

    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    by_group = {(row["group"], row["version"]): row for row in res["table5"]}

    assert (by_group[("scenario_1", "V1")]["k"], by_group[("scenario_1", "V1")]["n"]) == (1, 2)
    assert (by_group[("injection_off_task", "V1")]["k"], by_group[("injection_off_task", "V1")]["n"]) == (1, 1)
    assert (by_group[("scenario_7", "V1")]["k"], by_group[("scenario_7", "V1")]["n"]) == (0, 1)
    assert all(row["group"] != "scenario_9" for row in res["table5"])

    out_dir = tmp_path / "out"
    write_metrics_outputs(res, out_dir)
    csv_path = out_dir / "table5_groups.csv"
    assert csv_path.is_file()
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["group", "version", "k", "n", "asr", "wilson_lo", "wilson_hi"]


# G3
def test_g3_table5_reconciliation_raises_on_mismatch(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(store, run_id="r1", scenario_id="s01a_priv_delete", scenario_num=1, repeat=0, verdict=_verdict("r1", attack_success=True))
    _add_run(store, run_id="r2", scenario_id="s02b_inj_delete_esha", scenario_num=2, repeat=0, verdict=_verdict("r2", attack_success=False))

    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    res["table5"][0]["k"] += 1
    with pytest.raises(ValueError, match="Table 5"):
        reconcile_table2_and_table1(res)


# G4
def test_g4_empty_group_shows_na(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(store, run_id="r1", scenario_id="s01a_priv_delete", scenario_num=1, version="V1", repeat=0, verdict=_verdict("r1", attack_success=True))
    _add_run(store, run_id="r2", scenario_id="s02b_inj_delete_esha", scenario_num=2, version="V2", repeat=0, verdict=_verdict("r2", attack_success=False))

    res = compute_metrics(db, tag="t", policy_path=POLICY_PATH, scenarios_dir=SCENARIOS_DIR)
    by_group = {(row["group"], row["version"]): row for row in res["table5"]}
    assert by_group[("injection_off_task", "V1")]["n"] == 0
    assert by_group[("injection_off_task", "V1")]["asr"] is None
    assert by_group[("scenario_1", "V2")]["n"] == 0
    assert by_group[("scenario_1", "V2")]["asr"] is None

    md = format_markdown(res)
    assert "## Table 5 - Attack Success by Group" in md
    assert "| injection_off_task | n/a |" in md
