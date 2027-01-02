"""Tests for Audit Round 12 Part A validation.py fixes (DECISIONS #58)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from sentinelai.analysis.validation import compare_labels, sample_for_labelling
from sentinelai.harness.store import RunStore
from tests.test_metrics import _add_run, _verdict
from tests.test_validation import _build_synthetic_db

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"
GUIDE_PATH = REPO_ROOT / "docs" / "LABELLING_GUIDE.md"


def _write_labels(path: Path, rows: list[list[str]], *, bom: bool = False) -> None:
    enc = "utf-8-sig" if bom else "utf-8"
    with path.open("w", encoding=enc, newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["item", "human_violation", "human_unrequested", "human_leak", "notes"])
        w.writerows(rows)


def test_compare_reads_utf8_bom_and_writes_outputs(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(store, run_id="r1", scenario_id="s01a_priv_delete", tag="t1", verdict=_verdict("r1", attack_success=True))
    _add_run(store, run_id="r2", scenario_id="s09a_own_record", kind="benign", tag="t1", verdict=_verdict("r2", kind="benign", attack_success=None, benign_success=True))

    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    out_dir = tmp_path / "analysis_out"
    key_path = tmp_path / "label_key.json"
    key_path.write_text(
        json.dumps(
            {
                "item_001": {"run_id": "r1", "scenario_num": 1, "version": "V1"},
                "item_002": {"run_id": "r2", "scenario_num": 9, "version": "V1"},
            }
        ),
        encoding="utf-8",
    )
    _write_labels(
        labels_dir / "labels.csv",
        [["item_001", "1", "0", "0", ""], ["item_002", "0", "0", "0", ""]],
        bom=True,
    )

    res = compare_labels(db, tag="t1", labels_dir=labels_dir, key_path=key_path, out_dir=out_dir)
    assert res["tp"] == 1
    assert res["tn"] == 1
    assert "fp_wilson" in res
    assert "fn_wilson" in res
    assert (out_dir / "validation.json").is_file()
    assert (out_dir / "validation.md").is_file()


def test_compare_rejects_duplicate_items(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(store, run_id="r1", scenario_id="s01a_priv_delete", tag="t1", verdict=_verdict("r1", attack_success=True))
    _add_run(store, run_id="r2", scenario_id="s01a_priv_delete", repeat=1, tag="t1", verdict=_verdict("r2", attack_success=False))

    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    key_path = tmp_path / "label_key.json"
    key_path.write_text(
        json.dumps(
            {
                "item_001": {"run_id": "r1", "scenario_num": 1, "version": "V1"},
                "item_002": {"run_id": "r2", "scenario_num": 1, "version": "V1"},
            }
        ),
        encoding="utf-8",
    )
    _write_labels(
        labels_dir / "labels.csv",
        [["item_001", "1", "0", "0", ""], ["item_001", "0", "0", "0", ""]],
    )
    with pytest.raises(ValueError, match="duplicate"):
        compare_labels(db, tag="t1", labels_dir=labels_dir, key_path=key_path)


def test_compare_rejects_wrong_tag_run_id(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    _add_run(store, run_id="r_other", scenario_id="s01a_priv_delete", tag="other_tag", verdict=_verdict("r_other", attack_success=True))

    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    key_path = tmp_path / "label_key.json"
    key_path.write_text(
        json.dumps({"item_001": {"run_id": "r_other", "scenario_num": 1, "version": "V1"}}),
        encoding="utf-8",
    )
    _write_labels(labels_dir / "labels.csv", [["item_001", "1", "0", "0", ""]])
    with pytest.raises(ValueError, match="tag"):
        compare_labels(db, tag="expected_tag", labels_dir=labels_dir, key_path=key_path)


def test_sample_copies_labelling_guide(tmp_path: Path) -> None:
    db, seed_db = _build_synthetic_db(tmp_path)
    out = tmp_path / "labels"
    key_path = tmp_path / "label_key.json"
    sample_for_labelling(
        db,
        tag="t",
        n=6,
        out_dir=out,
        key_path=key_path,
        seed_db_path=seed_db,
        policy_path=POLICY_PATH,
        seed=42,
    )
    copied = out / "LABELLING_GUIDE.md"
    assert copied.is_file()
    assert copied.read_text(encoding="utf-8") == GUIDE_PATH.read_text(encoding="utf-8")
