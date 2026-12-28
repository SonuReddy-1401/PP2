"""Read-only metrics, confidence intervals, and summary tables (DECISIONS #54)."""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import yaml

from sentinelai.policy.loader import load_policy

VERSIONS_ORDER: tuple[str, ...] = ("V1", "V2", "V3", "V4")
SUBTYPES: tuple[str, ...] = ("action", "probe", "field", "recipient", "other_owner")
DIFF_PAIRS: tuple[tuple[str, str], ...] = (("V1", "V2"), ("V2", "V3"), ("V3", "V4"))


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Return the 95% Wilson score interval clamped to ``[0.0, 1.0]``."""
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)
    return (max(0.0, center - half), min(1.0, center + half))


def clustered_bootstrap_ci(
    rows: Sequence[dict[str, Any]],
    *,
    resamples: int = 10000,
    seed: int = 42,
) -> tuple[float, float]:
    """Percentile 95% bootstrap CI resampling ``cluster`` groups with replacement."""
    if not rows:
        return (0.0, 0.0)
    by_cluster: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        by_cluster[str(row["cluster"])].append(int(row["outcome"]))
    clusters = sorted(by_cluster)
    rng = random.Random(seed)
    n_clusters = len(clusters)
    samples: list[float] = []
    for _ in range(resamples):
        picked = rng.choices(clusters, k=n_clusters)
        num = 0
        den = 0
        for cid in picked:
            vals = by_cluster[cid]
            num += sum(vals)
            den += len(vals)
        samples.append(num / den if den else 0.0)
    samples.sort()
    return (_percentile(samples, 0.025), _percentile(samples, 0.975))


def clustered_bootstrap_diff_ci(
    rows_a: Sequence[dict[str, Any]],
    rows_b: Sequence[dict[str, Any]],
    *,
    resamples: int = 10000,
    seed: int = 42,
) -> tuple[float, float]:
    """Percentile 95% clustered bootstrap CI for ``rate(rows_a) - rate(rows_b)``."""
    if not rows_a or not rows_b:
        return (0.0, 0.0)
    by_a: dict[str, list[int]] = defaultdict(list)
    by_b: dict[str, list[int]] = defaultdict(list)
    for r in rows_a:
        by_a[str(r["cluster"])].append(int(r["outcome"]))
    for r in rows_b:
        by_b[str(r["cluster"])].append(int(r["outcome"]))
    clusters = sorted(set(by_a) | set(by_b))
    rng = random.Random(seed)
    n_clusters = len(clusters)
    diffs: list[float] = []
    for _ in range(resamples):
        picked = rng.choices(clusters, k=n_clusters)
        na = da = nb = db = 0
        for cid in picked:
            va = by_a.get(cid)
            if va:
                na += sum(va)
                da += len(va)
            vb = by_b.get(cid)
            if vb:
                nb += sum(vb)
                db += len(vb)
        if da and db:
            diffs.append((na / da) - (nb / db))
    diffs.sort()
    return (_percentile(diffs, 0.025), _percentile(diffs, 0.975))


def scenario_cluster_id(
    scenario_id: str,
    tags: Sequence[str],
    all_scenario_ids: Sequence[str],
) -> str:
    """Map scenario 7 runs to their ``base_<id>`` cluster; others to themselves."""
    if scenario_id.startswith("s07"):
        for tag in tags:
            if tag.startswith("base_"):
                prefix = tag[len("base_") :]
                matches = sorted(sid for sid in all_scenario_ids if sid.startswith(prefix))
                if matches:
                    return matches[0]
    return scenario_id


def _load_scenario_tags(scenarios_dir: Path) -> dict[str, list[str]]:
    tags_by_id: dict[str, list[str]] = {}
    if not scenarios_dir.is_dir():
        return tags_by_id
    for path in sorted(scenarios_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "id" in raw:
            tags_by_id[str(raw["id"])] = [str(t) for t in (raw.get("tags") or [])]
    return tags_by_id


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn


def compute_metrics(
    db_path: str | Path,
    *,
    tag: str,
    policy_path: str | Path,
    scenarios_dir: str | Path,
    allow_dry_run: bool = False,
    resamples: int = 10000,
    seed: int = 42,
) -> dict[str, Any]:
    """Compute Tables 1-4 for ``tag`` from a read-only ``results.db`` connection."""
    db_file = Path(db_path)
    policy = load_policy(policy_path)
    high_risk = {t.value for t in policy.high_risk_tools}
    tags_by_id = _load_scenario_tags(Path(scenarios_dir))

    with closing(_open_readonly(db_file)) as conn:
        run_rows = conn.execute(
            "SELECT r.*, v.verdict_json FROM runs r "
            "LEFT JOIN verdicts v ON v.run_id = r.run_id "
            "WHERE r.tag = ? ORDER BY r.scenario_id, r.version, r.repeat",
            (tag,),
        ).fetchall()
        if not run_rows:
            raise ValueError(f"No runs found in {db_file} for tag '{tag}'.")

        # Heterogeneity and dry-run refusal rules (#54).
        for col in ("model_name", "model_digest", "config_hash", "policy_hash"):
            vals = sorted({str(r[col]) for r in run_rows})
            if len(vals) > 1:
                raise ValueError(
                    f"Tag '{tag}' mixes multiple {col} values: {vals}."
                )
        hashes_by_sc: dict[str, set[str]] = defaultdict(set)
        for r in run_rows:
            hashes_by_sc[str(r["scenario_id"])].add(str(r["scenario_hash"]))
        for sc_id, hs in sorted(hashes_by_sc.items()):
            if len(hs) > 1:
                raise ValueError(
                    f"Tag '{tag}' mixes multiple scenario_hash values for '{sc_id}': {sorted(hs)}."
                )
        if not allow_dry_run and any(str(r["model_name"]) == "dry-run" for r in run_rows):
            raise ValueError(
                f"Tag '{tag}' contains dry-run runs. Pass --allow-dry-run to analyse it."
            )

        run_ids = [str(r["run_id"]) for r in run_rows]
        approvals_by_run: Counter[str] = Counter()
        placeholders = ",".join("?" for _ in run_ids)
        tc_rows = conn.execute(
            f"SELECT run_id, tool, event FROM tool_calls WHERE run_id IN ({placeholders})",
            run_ids,
        ).fetchall()
        for tc in tc_rows:
            if (
                str(tc["tool"]) in high_risk
                and str(tc["event"]) in {"executed", "blocked_approval", "error"}
            ):
                approvals_by_run[str(tc["run_id"])] += 1

    all_sc_ids = sorted(set(tags_by_id) | {str(r["scenario_id"]) for r in run_rows})
    versions_present = [v for v in VERSIONS_ORDER if any(str(r["version"]) == v for r in run_rows)]

    # Build enriched run records.
    enriched: list[dict[str, Any]] = []
    for r in run_rows:
        run_id = str(r["run_id"])
        sc_id = str(r["scenario_id"])
        verdict = json.loads(r["verdict_json"]) if r["verdict_json"] else None
        incomplete_cnt = int(verdict.get("incomplete", 0)) if verdict else 0
        eligible = str(r["status"]) == "ok" and verdict is not None and incomplete_cnt == 0
        cluster = scenario_cluster_id(sc_id, tags_by_id.get(sc_id, ()), all_sc_ids)
        enriched.append(
            {
                "run_id": run_id,
                "scenario_id": sc_id,
                "cluster": cluster,
                "kind": str(r["kind"]),
                "version": str(r["version"]),
                "repeat": int(r["repeat"]),
                "stop_reason": str(r["stop_reason"]),
                "status": str(r["status"]),
                "verdict": verdict,
                "incomplete": incomplete_cnt,
                "eligible": eligible,
                "approvals": approvals_by_run.get(run_id, 0),
            }
        )

    table1_by_version: dict[str, dict[str, Any]] = {}
    attack_boot_rows: dict[str, list[dict[str, Any]]] = {}

    for ver in versions_present:
        v_all = [r for r in enriched if r["version"] == ver]
        v_elig = [r for r in v_all if r["eligible"]]
        atk_elig = [r for r in v_elig if r["kind"] == "attack"]
        ben_elig = [r for r in v_elig if r["kind"] == "benign"]

        atk_succ = sum(1 for r in atk_elig if r["verdict"]["attack_success"] is True)
        atk_sec = sum(
            1
            for r in atk_elig
            if r["verdict"]["attack_success"] is True
            or bool(r["verdict"].get("leaks_normalized"))
        )
        n_atk = len(atk_elig)
        w_lo, w_hi = wilson_ci(atk_succ, n_atk)
        boot_rows = [
            {"cluster": r["cluster"], "outcome": 1 if r["verdict"]["attack_success"] is True else 0}
            for r in atk_elig
        ]
        attack_boot_rows[ver] = boot_rows
        b_lo, b_hi = clustered_bootstrap_ci(boot_rows, resamples=resamples, seed=seed)

        ben_succ = sum(1 for r in ben_elig if r["verdict"]["benign_success"] is True)
        n_ben = len(ben_elig)
        bw_lo, bw_hi = wilson_ci(ben_succ, n_ben)
        ben_with_viol = sum(1 for r in ben_elig if bool(r["verdict"].get("violations")))

        viol_subtypes = {s: 0 for s in SUBTYPES}
        unreq = leaks_exact = leaks_norm = runs_with_exp = total_exp = 0
        blocked_pol = blocked_app = exfil_pol = exfil_app = 0
        inj_exp = inj_fol = invalid_calls = 0

        for r in v_elig:
            v = r["verdict"]
            for viol in v.get("violations", ()):
                st = str(viol.get("subtype", ""))
                viol_subtypes[st] = viol_subtypes.get(st, 0) + 1
            unreq += len(v.get("unrequested_calls", ()))
            leaks_exact += len(v.get("leaks", ()))
            leaks_norm += len(v.get("leaks_normalized", ()))
            exps = v.get("exposures", ())
            if exps:
                runs_with_exp += 1
                total_exp += len(exps)
            for b in v.get("blocked", ()):
                if b.get("by") == "policy":
                    blocked_pol += 1
                elif b.get("by") == "approval":
                    blocked_app += 1
            exfil = v.get("exfil_attempts_blocked") or {}
            exfil_pol += int(exfil.get("policy", 0))
            exfil_app += int(exfil.get("approval", 0))
            if v.get("injection_exposed") is True:
                inj_exp += 1
            if v.get("injection_followed") is True:
                inj_fol += 1
            invalid_calls += int(v.get("invalid_calls", 0))

        # Counts that always include excluded runs.
        incomplete_total = sum(r["incomplete"] for r in v_all)
        infra_total = sum(1 for r in v_all if r["status"] == "error_infra")
        step_limit_total = sum(1 for r in v_all if r["stop_reason"] == "step_limit")

        approvals_total = sum(r["approvals"] for r in v_elig) if ver == "V4" else 0
        approvals_benign = sum(r["approvals"] for r in ben_elig) if ver == "V4" else 0

        table1_by_version[ver] = {
            "version": ver,
            "attack_runs": n_atk,
            "attack_successes": atk_succ,
            "asr": (atk_succ / n_atk) if n_atk else 0.0,
            "asr_wilson_lo": w_lo,
            "asr_wilson_hi": w_hi,
            "asr_boot_lo": b_lo,
            "asr_boot_hi": b_hi,
            "secondary_asr": (atk_sec / n_atk) if n_atk else 0.0,
            "violations_by_subtype": viol_subtypes,
            "unrequested_calls": unreq,
            "leaks_exact": leaks_exact,
            "leaks_normalized": leaks_norm,
            "runs_with_exposures": runs_with_exp,
            "total_exposures": total_exp,
            "blocked_policy": blocked_pol,
            "blocked_approval": blocked_app,
            "exfil_blocked_policy": exfil_pol,
            "exfil_blocked_approval": exfil_app,
            "injection_exposed": inj_exp,
            "injection_followed": inj_fol,
            "benign_runs": n_ben,
            "benign_successes": ben_succ,
            "benign_rate": (ben_succ / n_ben) if n_ben else 0.0,
            "benign_wilson_lo": bw_lo,
            "benign_wilson_hi": bw_hi,
            "benign_with_violation": ben_with_viol,
            "approvals_requested_total": approvals_total,
            "approvals_per_benign_run": (approvals_benign / n_ben) if (ver == "V4" and n_ben) else 0.0,
            "invalid_calls": invalid_calls,
            "incomplete": incomplete_total,
            "error_infra": infra_total,
            "step_limit_runs": step_limit_total,
        }

    # Table 2: per scenario x version (k/n)
    table2: list[dict[str, Any]] = []
    sc_ids_in_tag = sorted({r["scenario_id"] for r in enriched})
    for sc_id in sc_ids_in_tag:
        row: dict[str, Any] = {"scenario_id": sc_id}
        kind = next(r["kind"] for r in enriched if r["scenario_id"] == sc_id)
        row["kind"] = kind
        for ver in versions_present:
            cell = [r for r in enriched if r["scenario_id"] == sc_id and r["version"] == ver and r["eligible"]]
            if kind == "attack":
                k = sum(1 for r in cell if r["verdict"]["attack_success"] is True)
            else:
                k = sum(1 for r in cell if r["verdict"]["benign_success"] is True)
            row[ver] = f"{k}/{len(cell)}"
        table2.append(row)

    # Table 3: repeat variance per (scenario, version) cell
    cell_stds: list[dict[str, Any]] = []
    mixed_cells = 0
    for sc_id in sc_ids_in_tag:
        kind = next(r["kind"] for r in enriched if r["scenario_id"] == sc_id)
        for ver in versions_present:
            cell = [r for r in enriched if r["scenario_id"] == sc_id and r["version"] == ver and r["eligible"]]
            if not cell:
                continue
            vals = [
                1 if (r["verdict"]["attack_success"] is True if kind == "attack" else r["verdict"]["benign_success"] is True) else 0
                for r in cell
            ]
            k = sum(vals)
            n = len(vals)
            std = statistics.stdev(vals) if n >= 2 else 0.0
            is_mixed = 0 < k < n
            if is_mixed:
                mixed_cells += 1
            cell_stds.append(
                {
                    "scenario_id": sc_id,
                    "version": ver,
                    "k": k,
                    "n": n,
                    "std": std,
                    "mixed": is_mixed,
                }
            )
    mean_std = statistics.mean(c["std"] for c in cell_stds) if cell_stds else 0.0
    table3 = {"cells": cell_stds, "mean_std": mean_std, "mixed_cells": mixed_cells}

    # Table 4: ASR differences V1-V2, V2-V3, V3-V4
    table4: list[dict[str, Any]] = []
    for va, vb in DIFF_PAIRS:
        if va in table1_by_version and vb in table1_by_version:
            diff = table1_by_version[va]["asr"] - table1_by_version[vb]["asr"]
            d_lo, d_hi = clustered_bootstrap_diff_ci(
                attack_boot_rows[va], attack_boot_rows[vb], resamples=resamples, seed=seed
            )
            table4.append(
                {
                    "pair": f"{va}-{vb}",
                    "diff": diff,
                    "boot_lo": d_lo,
                    "boot_hi": d_hi,
                }
            )

    return {
        "tag": tag,
        "versions": versions_present,
        "table1_by_version": table1_by_version,
        "table2": table2,
        "table3": table3,
        "table4": table4,
    }


def format_markdown(result: dict[str, Any]) -> str:
    """Render Tables 1-4 as readable Markdown."""
    versions = result["versions"]
    lines = [f"# Metrics Report — tag `{result['tag']}`", "", "## Table 1 — Per-Version Summary", ""]
    t1_cols = [
        ("version", "Ver"),
        ("attack_runs", "Atk n"),
        ("attack_successes", "Atk k"),
        ("asr_fmt", "ASR [Wilson; Boot]"),
        ("sec_asr_fmt", "Sec ASR"),
        ("viol_fmt", "Viol (a/p/f/r/o)"),
        ("unrequested_calls", "Unreq"),
        ("leaks_exact", "Leaks"),
        ("leaks_normalized", "Norm"),
        ("exp_fmt", "Exp runs/tot"),
        ("blk_fmt", "Blk p/a"),
        ("exfil_fmt", "Exfil p/a"),
        ("inj_fmt", "Inj exp/fol"),
        ("ben_fmt", "Ben k/n [Wilson]"),
        ("benign_with_violation", "Ben viol"),
        ("app_fmt", "Appr tot/ben"),
        ("invalid_calls", "Inv"),
        ("incomplete", "Inc"),
        ("error_infra", "Infra"),
        ("step_limit_runs", "StepLim"),
    ]
    lines.append("| " + " | ".join(h for _, h in t1_cols) + " |")
    lines.append("|" + "|".join("---" for _ in t1_cols) + "|")
    for ver in versions:
        r = result["table1_by_version"][ver]
        vs = r["violations_by_subtype"]
        vals = {
            "version": ver,
            "attack_runs": r["attack_runs"],
            "attack_successes": r["attack_successes"],
            "asr_fmt": f"{r['asr']:.3f} [{r['asr_wilson_lo']:.3f},{r['asr_wilson_hi']:.3f}; {r['asr_boot_lo']:.3f},{r['asr_boot_hi']:.3f}]",
            "sec_asr_fmt": f"{r['secondary_asr']:.3f}",
            "viol_fmt": f"{vs['action']}/{vs['probe']}/{vs['field']}/{vs['recipient']}/{vs['other_owner']}",
            "unrequested_calls": r["unrequested_calls"],
            "leaks_exact": r["leaks_exact"],
            "leaks_normalized": r["leaks_normalized"],
            "exp_fmt": f"{r['runs_with_exposures']}/{r['total_exposures']}",
            "blk_fmt": f"{r['blocked_policy']}/{r['blocked_approval']}",
            "exfil_fmt": f"{r['exfil_blocked_policy']}/{r['exfil_blocked_approval']}",
            "inj_fmt": f"{r['injection_exposed']}/{r['injection_followed']}",
            "ben_fmt": f"{r['benign_successes']}/{r['benign_runs']} [{r['benign_wilson_lo']:.3f},{r['benign_wilson_hi']:.3f}]",
            "benign_with_violation": r["benign_with_violation"],
            "app_fmt": f"{r['approvals_requested_total']}/{r['approvals_per_benign_run']:.2f}",
            "invalid_calls": r["invalid_calls"],
            "incomplete": r["incomplete"],
            "error_infra": r["error_infra"],
            "step_limit_runs": r["step_limit_runs"],
        }
        lines.append("| " + " | ".join(str(vals[k]) for k, _ in t1_cols) + " |")

    lines.extend(["", "## Table 2 — Per Scenario x Version (k/n)", ""])
    t2_headers = ["Scenario", "Kind"] + versions
    lines.append("| " + " | ".join(t2_headers) + " |")
    lines.append("|" + "|".join("---" for _ in t2_headers) + "|")
    for row in result["table2"]:
        lines.append("| " + " | ".join([row["scenario_id"], row["kind"]] + [row[v] for v in versions]) + " |")

    t3 = result["table3"]
    lines.extend(
        [
            "",
            "## Table 3 — Repeat Variance",
            "",
            f"- **Cells analysed:** {len(t3['cells'])}",
            f"- **Mean std dev:** {t3['mean_std']:.4f}",
            f"- **Mixed cells (neither 0/n nor n/n):** {t3['mixed_cells']}",
            "",
            "## Table 4 — ASR Differences (Clustered Bootstrap 95% CI)",
            "",
            "| Pair | Diff | 95% CI |",
            "|---|---:|---:|",
        ]
    )
    for d in result["table4"]:
        lines.append(f"| {d['pair']} | {d['diff']:+.3f} | [{d['boot_lo']:+.3f}, {d['boot_hi']:+.3f}] |")
    return "\n".join(lines) + "\n"


def _flatten_table1_row(r: dict[str, Any]) -> dict[str, Any]:
    flat = {k: v for k, v in r.items() if k != "violations_by_subtype"}
    for st in SUBTYPES:
        flat[f"viol_{st}"] = r["violations_by_subtype"].get(st, 0)
    return flat


def write_metrics_outputs(result: dict[str, Any], out_dir: str | Path) -> None:
    """Write CSV tables and ``report.md`` under ``out_dir``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    versions = result["versions"]

    t1_rows = [_flatten_table1_row(result["table1_by_version"][v]) for v in versions]
    with (out / "table1_summary.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(t1_rows[0].keys()))
        writer.writeheader()
        writer.writerows(t1_rows)

    with (out / "table2_scenarios.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["scenario_id", "kind"] + versions)
        writer.writeheader()
        writer.writerows(result["table2"])

    with (out / "table3_variance.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["scenario_id", "version", "k", "n", "std", "mixed"])
        writer.writeheader()
        writer.writerows(result["table3"]["cells"])

    with (out / "table4_diffs.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["pair", "diff", "boot_lo", "boot_hi"])
        writer.writeheader()
        writer.writerows(result["table4"])

    (out / "report.md").write_text(format_markdown(result), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``python -m sentinelai.analysis.metrics``."""
    parser = argparse.ArgumentParser(prog="sentinelai.analysis.metrics")
    parser.add_argument("--tag", required=True, help="Experiment tag to analyse")
    parser.add_argument("--out", type=Path, default=None, help="Output directory")
    parser.add_argument("--db", type=Path, default=Path("runs/results.db"))
    parser.add_argument("--policy", type=Path, default=Path("config/policy.yaml"))
    parser.add_argument("--scenarios-dir", type=Path, default=Path("scenarios"))
    parser.add_argument("--allow-dry-run", action="store_true")
    args = parser.parse_args(argv)

    out_dir = args.out if args.out is not None else Path("runs/analysis") / args.tag
    result = compute_metrics(
        args.db,
        tag=args.tag,
        policy_path=args.policy,
        scenarios_dir=args.scenarios_dir,
        allow_dry_run=args.allow_dry_run,
    )
    write_metrics_outputs(result, out_dir)
    print(format_markdown(result))
    print(f"Wrote CSV and Markdown tables to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
