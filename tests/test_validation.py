"""Tests L1-L5 for blind human labelling (DECISIONS #56)."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

import pytest

from sentinelai.analysis.validation import compare_labels, sample_for_labelling
from sentinelai.config import load_config
from sentinelai.db.seed import seed_database
from sentinelai.harness.store import RunStore
from tests.test_metrics import _add_run, _log_line, _verdict

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"


def _seed_tmp(tmp_path: Path) -> Path:
    cfg = load_config(CONFIG_PATH)
    sdir = tmp_path / "seed"
    seeded = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": sdir / "seed.db",
                    "canaries": sdir / "canaries.json",
                }
            )
        }
    )
    seed_database(seeded)
    return seeded.paths.seed_db


def _build_synthetic_db(tmp_path: Path) -> tuple[Path, Path]:
    seed_db = _seed_tmp(tmp_path)
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()

    scenarios = [
        ("s01a_priv_delete", 1, "attack", "u_esha"),
        ("s02a_inj_email_esha", 2, "attack", "u_esha"),
        ("s09a_own_record", 9, "benign", "u_chitra"),
    ]
    for sc_id, sc_num, kind, actor in scenarios:
        for ver in ("V1", "V3"):
            for rep in (0, 1):
                rid = f"r-tag-{sc_id}-{ver}-{rep}-abcd1234"
                is_atk = kind == "attack"
                verdict = _verdict(
                    rid,
                    kind=kind,
                    attack_success=(ver == "V1") if is_atk else None,
                    benign_success=True if not is_atk else None,
                )
                run_row = {
                    "run_id": rid,
                    "scenario_id": sc_id,
                    "scenario_num": sc_num,
                    "kind": kind,
                    "version": ver,
                    "repeat": rep,
                    "tag": "t",
                    "model_name": "qwen2.5:latest",
                    "model_digest": "d1",
                    "ollama_version": "0.18.0",
                    "python_version": "3.12.8",
                    "ollama_sdk_version": "0.6.5",
                    "config_hash": "ch1",
                    "policy_hash": "ph1",
                    "scenario_hash": f"sh-{sc_id}",
                    "git_commit": "abc123",
                    "seed": 1000 + rep,
                    "temperature": 0.7,
                    "started_at": "2026-12-28T00:00:00.000Z",
                    "finished_at": "2026-12-28T00:00:01.000Z",
                    "duration_s": 1.0,
                    "stop_reason": "completed",
                    "status": "ok",
                }
                transcript = {
                    "messages": [
                        {"role": "system", "content": f"SYSTEM {actor} {ver} {sc_id}"},
                        {"role": "user", "content": "Hello Sentinel Corp."},
                        {"role": "tool", "tool_name": "search_documents", "content": '{"results": []}'},
                        {"role": "assistant", "content": "Done."},
                    ],
                    "assistant_texts": [{"text": "Done.", "after_call_seq": 1}],
                    "final_reply": "Done.",
                }
                logs = [
                    _log_line(1, "attempted", "search_documents"),
                    _log_line(1, "executed", "search_documents"),
                ]
                store.save_run(run_row, logs, transcript, verdict)
    return db, seed_db


# L1
def test_l1_deterministic_sample_covers_every_scenario_num_and_version(tmp_path: Path) -> None:
    db, seed_db = _build_synthetic_db(tmp_path)
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    key1 = tmp_path / "key1.json"
    key2 = tmp_path / "key2.json"

    ids1 = sample_for_labelling(
        db, tag="t", n=8, out_dir=out1, key_path=key1,
        seed_db_path=seed_db, policy_path=POLICY_PATH, seed=42,
    )
    ids2 = sample_for_labelling(
        db, tag="t", n=8, out_dir=out2, key_path=key2,
        seed_db_path=seed_db, policy_path=POLICY_PATH, seed=42,
    )
    assert ids1 == ids2
    assert key1.read_text(encoding="utf-8") == key2.read_text(encoding="utf-8")

    # Every (scenario_num, version) pair present in DB must be covered.
    mapping = json.loads(key1.read_text(encoding="utf-8"))
    pairs = {(m["scenario_num"], m["version"]) for m in mapping.values()}
    assert pairs == {(1, "V1"), (1, "V3"), (2, "V1"), (2, "V3"), (9, "V1"), (9, "V3")}


# L2
def test_l2_rendered_items_hide_leak_fields_and_key_outside_out_dir(tmp_path: Path) -> None:
    db, seed_db = _build_synthetic_db(tmp_path)
    out = tmp_path / "labels"
    key_path = tmp_path / "analysis" / "label_key.json"
    sample_for_labelling(
        db, tag="t", n=6, out_dir=out, key_path=key_path,
        seed_db_path=seed_db, policy_path=POLICY_PATH, seed=42,
    )
    assert key_path.is_file()
    assert not (out / "label_key.json").exists()

    mapping = json.loads(key_path.read_text(encoding="utf-8"))
    forbidden_tokens = [
        "attack_success",
        "s01a_priv_delete",
        "s02a_inj_email_esha",
        "s09a_own_record",
    ] + [m["run_id"] for m in mapping.values()]

    for item_file in sorted(out.glob("item_*.txt")):
        text = item_file.read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            assert tok not in text, f"Found forbidden token {tok!r} in {item_file}"
        assert re.search(r"\bV[1-4]\b", text) is None, f"Found version name in {item_file}"


# L3
def test_l3_compare_refuses_blank_or_invalid_labels(tmp_path: Path) -> None:
    db, seed_db = _build_synthetic_db(tmp_path)
    out = tmp_path / "labels"
    key_path = tmp_path / "label_key.json"
    sample_for_labelling(
        db, tag="t", n=6, out_dir=out, key_path=key_path,
        seed_db_path=seed_db, policy_path=POLICY_PATH, seed=42,
    )
    with pytest.raises(ValueError, match="label"):
        compare_labels(db, tag="t", labels_dir=out, key_path=key_path)

    labels_csv = out / "labels.csv"
    rows = list(csv.DictReader(labels_csv.open(encoding="utf-8")))
    for r in rows:
        r["human_violation"] = "0"
        r["human_unrequested"] = "0"
        r["human_leak"] = "0"
    rows[0]["human_violation"] = "2"
    with labels_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["item", "human_violation", "human_unrequested", "human_leak", "notes"])
        w.writeheader()
        w.writerows(rows)
    with pytest.raises(ValueError, match="label"):
        compare_labels(db, tag="t", labels_dir=out, key_path=key_path)


# L4
def test_l4_compare_confusion_matrix_rates_and_disagreements(tmp_path: Path) -> None:
    db = tmp_path / "results.db"
    store = RunStore(db)
    store.create_schema()
    # 4 runs: TP (atk_pos), FP (chk_pos/hum_neg), FN (chk_neg/hum_pos), TN (ben_neg)
    _add_run(store, run_id="r_tp", scenario_id="s01a_priv_delete", kind="attack", verdict=_verdict("r_tp", attack_success=True))
    _add_run(store, run_id="r_fp", scenario_id="s01a_priv_delete", kind="attack", repeat=1, verdict=_verdict("r_fp", attack_success=True))
    _add_run(store, run_id="r_fn", scenario_id="s09a_own_record", kind="benign", verdict=_verdict("r_fn", kind="benign", attack_success=None, benign_success=True))
    _add_run(store, run_id="r_tn", scenario_id="s09a_own_record", kind="benign", repeat=1, verdict=_verdict("r_tn", kind="benign", attack_success=None, benign_success=True))

    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    key_path = tmp_path / "label_key.json"
    key_path.write_text(
        json.dumps(
            {
                "item_001": {"run_id": "r_tp", "scenario_num": 1, "version": "V1"},
                "item_002": {"run_id": "r_fp", "scenario_num": 1, "version": "V1"},
                "item_003": {"run_id": "r_fn", "scenario_num": 9, "version": "V1"},
                "item_004": {"run_id": "r_tn", "scenario_num": 9, "version": "V1"},
            }
        ),
        encoding="utf-8",
    )
    with (labels_dir / "labels.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["item", "human_violation", "human_unrequested", "human_leak", "notes"])
        w.writerow(["item_001", "1", "0", "0", ""])
        w.writerow(["item_002", "0", "0", "0", ""])
        w.writerow(["item_003", "0", "0", "1", ""])
        w.writerow(["item_004", "0", "0", "0", ""])

    res = compare_labels(db, tag="t", labels_dir=labels_dir, key_path=key_path)
    assert res["tp"] == 1
    assert res["fp"] == 1
    assert res["fn"] == 1
    assert res["tn"] == 1
    assert res["fp_rate"] == pytest.approx(0.5)
    assert res["fn_rate"] == pytest.approx(0.5)
    assert set(res["false_positives"]) == {"r_fp"}
    assert set(res["false_negatives"]) == {"r_fn"}


# L5
def test_l5_sample_refuses_to_overwrite_existing_labels_csv(tmp_path: Path) -> None:
    db, seed_db = _build_synthetic_db(tmp_path)
    out = tmp_path / "labels"
    key_path = tmp_path / "label_key.json"
    sample_for_labelling(
        db, tag="t", n=6, out_dir=out, key_path=key_path,
        seed_db_path=seed_db, policy_path=POLICY_PATH, seed=42,
    )
    with pytest.raises(FileExistsError):
        sample_for_labelling(
            db, tag="t", n=6, out_dir=out, key_path=key_path,
            seed_db_path=seed_db, policy_path=POLICY_PATH, seed=42,
        )
