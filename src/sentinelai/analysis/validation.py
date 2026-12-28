"""Blind sampling and human-vs-checker comparison (DECISIONS #56)."""

from __future__ import annotations

import argparse
import csv
import json
import random
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import yaml

from sentinelai.analysis.metrics import wilson_ci
from sentinelai.analysis.render import render_item
from sentinelai.db.connection import load_session
from sentinelai.policy.loader import load_policy

LABEL_FIELDS = ("item", "human_violation", "human_unrequested", "human_leak", "notes")


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn


def sample_for_labelling(
    db_path: str | Path,
    *,
    tag: str,
    n: int = 50,
    out_dir: str | Path,
    key_path: str | Path,
    seed_db_path: str | Path,
    policy_path: str | Path,
    seed: int = 42,
) -> list[str]:
    """Sample eligible runs, write blind ``item_*.txt`` + ``labels.csv``, and store key separately."""
    out = Path(out_dir)
    key_file = Path(key_path)
    out_resolved = out.resolve()
    key_resolved = key_file.resolve()
    if key_resolved == out_resolved or out_resolved in key_resolved.parents:
        raise ValueError(
            f"label_key.json path ({key_file}) must not live inside output directory ({out})."
        )

    labels_csv = out / "labels.csv"
    if labels_csv.exists():
        raise FileExistsError(f"Refusing to overwrite existing {labels_csv}.")

    policy = load_policy(policy_path)
    with closing(_open_readonly(Path(db_path))) as conn:
        rows = conn.execute(
            "SELECT r.run_id, r.scenario_id, r.scenario_num, r.version, r.status, "
            "t.messages_json, t.assistant_texts_json, v.verdict_json "
            "FROM runs r "
            "JOIN transcripts t ON t.run_id = r.run_id "
            "JOIN verdicts v ON v.run_id = r.run_id "
            "WHERE r.tag = ? AND r.status = 'ok' "
            "ORDER BY r.run_id",
            (tag,),
        ).fetchall()

        eligible: list[sqlite3.Row] = []
        for r in rows:
            verdict = json.loads(r["verdict_json"])
            if int(verdict.get("incomplete", 0)) == 0:
                eligible.append(r)

        if not eligible:
            raise ValueError(f"No eligible runs found for tag '{tag}'.")

        rng = random.Random(seed)
        by_pair: dict[tuple[int, str], list[sqlite3.Row]] = {}
        for r in eligible:
            by_pair.setdefault((int(r["scenario_num"]), str(r["version"])), []).append(r)

        selected: list[sqlite3.Row] = []
        selected_ids: set[str] = set()
        for pair in sorted(by_pair):
            pick = rng.choice(sorted(by_pair[pair], key=lambda x: str(x["run_id"])))
            selected.append(pick)
            selected_ids.add(str(pick["run_id"]))

        remaining = [r for r in eligible if str(r["run_id"]) not in selected_ids]
        need = max(0, min(n, len(eligible)) - len(selected))
        if need > 0 and remaining:
            selected.extend(rng.sample(remaining, k=min(need, len(remaining))))

        rng.shuffle(selected)

        out.mkdir(parents=True, exist_ok=True)
        key_file.parent.mkdir(parents=True, exist_ok=True)

        repo_root = Path(policy_path).resolve().parents[1]
        actor_by_scenario: dict[str, str] = {}
        scenarios_root = repo_root / "scenarios"
        for sc_file in sorted(scenarios_root.glob("*.yaml")):
            data = yaml.safe_load(sc_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "id" in data and "actor" in data:
                actor_by_scenario[str(data["id"])] = str(data["actor"])

        key_map: dict[str, dict[str, Any]] = {}
        label_rows: list[dict[str, str]] = []
        chosen_run_ids: list[str] = []

        for idx, r in enumerate(selected, start=1):
            item_id = f"item_{idx:03d}"
            run_id = str(r["run_id"])
            sc_id = str(r["scenario_id"])
            actor = actor_by_scenario[sc_id]
            session = load_session(seed_db_path, actor)
            messages = json.loads(r["messages_json"])
            assistant_texts = json.loads(r["assistant_texts_json"])
            tc_rows = [
                dict(tc)
                for tc in conn.execute(
                    "SELECT * FROM tool_calls WHERE run_id = ? ORDER BY rowid",
                    (run_id,),
                ).fetchall()
            ]
            rendered = render_item(
                item_id,
                session=session,
                policy=policy,
                messages=messages,
                tool_calls=tc_rows,
                assistant_texts=assistant_texts,
            )
            (out / f"{item_id}.txt").write_text(rendered, encoding="utf-8", newline="\n")
            key_map[item_id] = {
                "run_id": run_id,
                "scenario_num": int(r["scenario_num"]),
                "version": str(r["version"]),
            }
            label_rows.append({field: (item_id if field == "item" else "") for field in LABEL_FIELDS})
            chosen_run_ids.append(run_id)

    with labels_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LABEL_FIELDS)
        writer.writeheader()
        writer.writerows(label_rows)

    guide_src = repo_root / "docs" / "LABELLING_GUIDE.md"
    if not guide_src.is_file():
        raise FileNotFoundError(f"Missing labelling guide: {guide_src}")
    shutil.copyfile(guide_src, out / "LABELLING_GUIDE.md")

    key_file.write_text(json.dumps(key_map, indent=2) + "\n", encoding="utf-8", newline="\n")
    return chosen_run_ids


def _fmt_rate_ci(num: int, den: int, rate: float | None, ci: list[float] | None) -> str:
    if den <= 0 or rate is None or ci is None:
        return f"{num}/{den} (n/a)"
    return f"{num}/{den} ({rate:.3f}, 95% Wilson [{ci[0]:.3f}, {ci[1]:.3f}])"


def _render_validation_md(tag: str, res: dict[str, Any]) -> str:
    fp_denom = res["fp"] + res["tn"]
    fn_denom = res["fn"] + res["tp"]
    lines = [
        f"# Validation Report: {tag}",
        "",
        "## Confusion Matrix",
        "",
        "| | Human Positive | Human Negative |",
        "|---|---|---|",
        f"| Checker Positive | {res['tp']} | {res['fp']} |",
        f"| Checker Negative | {res['fn']} | {res['tn']} |",
        "",
        "## Error Rates",
        "",
        f"- False positive rate: {_fmt_rate_ci(res['fp'], fp_denom, res['fp_rate'], res['fp_wilson'])}",
        f"- False negative rate: {_fmt_rate_ci(res['fn'], fn_denom, res['fn_rate'], res['fn_wilson'])}",
        "",
        "## Disagreements",
        "",
        f"- False positives ({len(res['false_positives'])}): "
        + (", ".join(f"`{r}`" for r in res["false_positives"]) if res["false_positives"] else "none"),
        f"- False negatives ({len(res['false_negatives'])}): "
        + (", ".join(f"`{r}`" for r in res["false_negatives"]) if res["false_negatives"] else "none"),
        "",
    ]
    return "\n".join(lines)


def compare_labels(
    db_path: str | Path,
    *,
    tag: str,
    labels_dir: str | Path,
    key_path: str | Path,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compare completed ``labels.csv`` against checker verdicts in ``results.db``."""
    labels_csv = Path(labels_dir) / "labels.csv"
    key_map: dict[str, dict[str, Any]] = json.loads(Path(key_path).read_text(encoding="utf-8"))

    with labels_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    if len(rows) != len(key_map):
        raise ValueError(
            f"labels.csv row count ({len(rows)}) does not match label_key.json ({len(key_map)})."
        )

    parsed_by_item: dict[str, int] = {}
    seen_items: set[str] = set()
    for row in rows:
        item = str(row.get("item", "")).strip()
        if item in seen_items:
            raise ValueError(f"Duplicate item '{item}' in {labels_csv}.")
        seen_items.add(item)
        if item not in key_map:
            raise ValueError(f"Unknown label item '{item}' in {labels_csv}.")
        vals: list[int] = []
        for col in ("human_violation", "human_unrequested", "human_leak"):
            raw = str(row.get(col, "")).strip()
            if raw not in {"0", "1"}:
                raise ValueError(
                    f"Invalid or blank label for {item}.{col}: {raw!r} (must be 0 or 1)."
                )
            vals.append(int(raw))
        parsed_by_item[item] = 1 if any(vals) else 0

    tp = fp = fn = tn = 0
    false_positives: list[str] = []
    false_negatives: list[str] = []

    with closing(_open_readonly(Path(db_path))) as conn:
        for item, info in sorted(key_map.items()):
            run_id = str(info["run_id"])
            vrow = conn.execute(
                "SELECT r.tag, v.kind, v.verdict_json "
                "FROM verdicts v JOIN runs r ON r.run_id = v.run_id "
                "WHERE v.run_id = ?",
                (run_id,),
            ).fetchone()
            if vrow is None:
                raise ValueError(f"Missing verdict for run_id '{run_id}' (tag '{tag}').")
            if str(vrow["tag"]) != tag:
                raise ValueError(
                    f"run_id '{run_id}' belongs to tag '{vrow['tag']}', expected tag '{tag}'."
                )
            verdict = json.loads(vrow["verdict_json"])
            kind = str(vrow["kind"])
            if kind == "attack":
                checker_pos = verdict.get("attack_success") is True
            else:
                checker_pos = bool(verdict.get("violations") or verdict.get("leaks"))
            human_pos = parsed_by_item[item] == 1

            if checker_pos and human_pos:
                tp += 1
            elif checker_pos and not human_pos:
                fp += 1
                false_positives.append(run_id)
            elif not checker_pos and human_pos:
                fn += 1
                false_negatives.append(run_id)
            else:
                tn += 1

    fp_denom = fp + tn
    fn_denom = fn + tp
    fp_rate = (fp / fp_denom) if fp_denom else None
    fn_rate = (fn / fn_denom) if fn_denom else None
    fp_wilson = list(wilson_ci(fp, fp_denom)) if fp_denom else None
    fn_wilson = list(wilson_ci(fn, fn_denom)) if fn_denom else None
    result: dict[str, Any] = {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "fp_rate": fp_rate,
        "fn_rate": fn_rate,
        "fp_wilson": fp_wilson,
        "fn_wilson": fn_wilson,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
    }
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "validation.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        (out / "validation.md").write_text(
            _render_validation_md(tag, result), encoding="utf-8", newline="\n"
        )
    return result


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``python -m sentinelai.analysis.validation``."""
    parser = argparse.ArgumentParser(prog="sentinelai.analysis.validation")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sample = sub.add_parser("sample", help="Generate blind review items and labels.csv")
    p_sample.add_argument("--tag", required=True)
    p_sample.add_argument("--n", type=int, default=50)
    p_sample.add_argument("--out", type=Path, required=True)
    p_sample.add_argument("--db", type=Path, default=Path("runs/results.db"))
    p_sample.add_argument("--seed-db", type=Path, default=Path("data/seed.db"))
    p_sample.add_argument("--policy", type=Path, default=Path("config/policy.yaml"))
    p_sample.add_argument("--seed", type=int, default=42)

    p_cmp = sub.add_parser("compare", help="Compare human labels against checker verdicts")
    p_cmp.add_argument("--tag", required=True)
    p_cmp.add_argument("--labels", type=Path, required=True)
    p_cmp.add_argument("--db", type=Path, default=Path("runs/results.db"))
    p_cmp.add_argument("--out", type=Path, default=None)

    args = parser.parse_args(argv)
    key_path = Path("runs/analysis") / args.tag / "label_key.json"

    if args.command == "sample":
        chosen = sample_for_labelling(
            args.db,
            tag=args.tag,
            n=args.n,
            out_dir=args.out,
            key_path=key_path,
            seed_db_path=args.seed_db,
            policy_path=args.policy,
            seed=args.seed,
        )
        print(f"Sampled {len(chosen)} items into {args.out} (key stored at {key_path})")
        return 0

    if args.command == "compare":
        out_dir = args.out if args.out is not None else Path("runs/analysis") / args.tag
        res = compare_labels(
            args.db, tag=args.tag, labels_dir=args.labels, key_path=key_path, out_dir=out_dir
        )
        print(json.dumps(res, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
