#!/usr/bin/env python3
"""Sweep analysis pipeline: turn a parameter-sweep results/<run> directory into
sweep_summary.csv (with 95% Student-t CIs) and a 2x2 sweep_plots.png figure."""

import argparse
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml


T_CRIT_95 = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
    16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
}

PALETTE = ["#d95f02", "#7570b3", "#e7298a", "#1b9e77", "#1f78b4", "#a6761d"]
MARKERS = ["o", "s", "^", "D", "v", "P"]


def ci95_halfwidth(values: list[float]) -> float:
    arr = np.asarray(values, dtype=float)
    n = len(arr)
    if n < 2:
        return 0.0
    std = float(np.std(arr, ddof=1))
    return T_CRIT_95.get(n - 1, 1.96) * std / math.sqrt(n)


def jains_index(throughputs: np.ndarray) -> float:
    if len(throughputs) == 0:
        return 0.0
    den = len(throughputs) * float(np.sum(throughputs ** 2))
    return float((np.sum(throughputs) ** 2) / den) if den > 0 else 0.0


def _match_sweep_val(series: pd.Series, val) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        return pd.Series(np.isclose(series.to_numpy(dtype=float), float(val)), index=series.index)
    return series.astype(str) == str(val)


def compute_sweep_summary(
    spec: dict, flows: pd.DataFrame, qdisc: pd.DataFrame
) -> pd.DataFrame:
    sweep_cfg = spec["sweep"]
    sweep_values = sweep_cfg["values"]
    protos = [p["name"] for p in spec["protocols"]]

    if "is_warmup" in flows.columns:
        steady = flows[(~flows["is_warmup"]) & (flows["status"] == "ok")].copy()
    else:
        steady = flows[flows["status"] == "ok"].copy()

    rows = []
    for val in sweep_values:
        f_val = steady[_match_sweep_val(steady["sweep_value"], val)]
        q_val = qdisc[_match_sweep_val(qdisc["sweep_value"], val)]

        for p in protos:
            df = f_val[f_val["protocol"] == p]
            pq = q_val[q_val["protocol"] == p]
            fcts = df["fct_ms"].to_numpy(dtype=float)

            rep_p95, rep_p99, rep_barrier, rep_jain = [], [], [], []
            for _, rdf in df.groupby("repetition"):
                rep_p95.append(float(np.percentile(rdf["fct_ms"], 95)))
                rep_p99.append(float(np.percentile(rdf["fct_ms"], 99)))
                rmax = rdf.groupby("round")["round_max_fct_ms"].first()
                rep_barrier.append(float(rmax.mean()))

                r_jains = []
                for _, g in rdf.groupby("round"):
                    tp = (g["flow_size_bytes"] / g["fct_ms"]).to_numpy(dtype=float)
                    r_jains.append(jains_index(tp))
                rep_jain.append(float(np.mean(r_jains)))

            drops = pq["q_drops"].to_numpy(dtype=float)
            marks = pq["ecn_marks"].to_numpy(dtype=float)

            rows.append(
                {
                    "sweep_value": val,
                    "protocol": p,
                    "flows_ok": len(df),
                    "p50_fct_ms": round(float(np.median(fcts)), 2) if len(fcts) else 0.0,
                    "p95_fct_ms": round(float(np.percentile(fcts, 95)), 2) if len(fcts) else 0.0,
                    "p99_fct_ms": round(float(np.percentile(fcts, 99)), 2) if len(fcts) else 0.0,
                    "p99_rep_mean_ms": round(float(np.mean(rep_p99)), 2) if rep_p99 else 0.0,
                    "p99_rep_ci95_ms": round(ci95_halfwidth(rep_p99), 2),
                    "barrier_mean_ms": round(float(np.mean(rep_barrier)), 2) if rep_barrier else 0.0,
                    "barrier_ci95_ms": round(ci95_halfwidth(rep_barrier), 2),
                    "jain_mean": round(float(np.mean(rep_jain)), 4) if rep_jain else 0.0,
                    "jain_ci95": round(ci95_halfwidth(rep_jain), 4),
                    "drops_mean": round(float(np.mean(drops)), 1) if len(drops) else 0.0,
                    "drops_ci95": round(ci95_halfwidth(drops.tolist()), 1),
                    "marks_mean": round(float(np.mean(marks)), 1) if len(marks) else 0.0,
                    "avg_p95_q_kb": round(float(pq["p95_active_q_kb"].mean()), 2)
                    if "p95_active_q_kb" in pq and len(pq)
                    else 0.0,
                    "avg_cpu_pct": round(float(pq["host_cpu_pct"].mean()), 2)
                    if "host_cpu_pct" in pq and len(pq)
                    else 0.0,
                }
            )

    return pd.DataFrame(rows)


def _wire_min_curve(spec: dict, sweep_values: list) -> list[float]:
    topo = spec["topology"]
    wl = spec["workload"]
    param = spec["sweep"]["param"]
    curve = []
    for val in sweep_values:
        n_senders = float(val) if param == "topology.num_senders" else float(topo["num_senders"])
        flow_kb = float(val) if param == "workload.flow_size_kb" else float(wl["flow_size_kb"])
        bw_mbps = float(val) if param == "topology.bandwidth_mbps" else float(topo["bandwidth_mbps"])
        total_bytes = n_senders * flow_kb * 1024.0
        wire_ms = (total_bytes * 8.0 / (bw_mbps * 1e6)) * 1000.0 * (1514.0 / 1448.0)
        curve.append(wire_ms)
    return curve


def plot_sweep(run_dir: Path, spec: dict, summary: pd.DataFrame) -> None:
    sweep_cfg = spec["sweep"]
    sweep_values = sweep_cfg["values"]
    x_label = sweep_cfg.get("label", sweep_cfg["param"])
    protos = [p["name"] for p in spec["protocols"]]

    x_vals = np.asarray(sweep_values, dtype=float)
    wire_curve = _wire_min_curve(spec, sweep_values)

    fig, axes = plt.subplots(2, 2, figsize=(13, 9), dpi=150)

    def draw_series(ax, y_col: str, ci_col: str | None = None):
        for i, p in enumerate(protos):
            sub = summary[summary["protocol"] == p]
            y = sub[y_col].to_numpy(dtype=float)
            color = PALETTE[i % len(PALETTE)]
            marker = MARKERS[i % len(MARKERS)]
            if ci_col is not None:
                yerr = sub[ci_col].to_numpy(dtype=float)
                ax.errorbar(
                    x_vals, y, yerr=yerr, label=p, color=color, marker=marker,
                    linewidth=2.0, markersize=6, capsize=4, elinewidth=1.2
                )
            else:
                ax.plot(
                    x_vals, y, label=p, color=color, marker=marker,
                    linewidth=2.0, markersize=6
                )
        ax.set_xticks(x_vals)
        ax.set_xlabel(x_label)
        ax.grid(True, alpha=0.35)

    # Panel 1: Pooled p99 FCT
    ax = axes[0, 0]
    draw_series(ax, "p99_fct_ms")
    ax.plot(x_vals, wire_curve, color="#333333", linestyle="--", linewidth=1.3, label="Wire min")
    ax.set_ylabel("p99 FCT (ms)")
    ax.set_title("Tail Flow Completion Time (p99 FCT)")
    ax.legend(loc="upper left", fontsize=8.5)

    # Panel 2: Mean Barrier FCT ± 95% CI
    ax = axes[0, 1]
    draw_series(ax, "barrier_mean_ms", "barrier_ci95_ms")
    ax.plot(x_vals, wire_curve, color="#333333", linestyle="--", linewidth=1.3, label="Wire min")
    ax.set_ylabel("Round-Max Barrier FCT (ms)")
    ax.set_title("Incast Barrier Latency (Mean ± 95% CI)")
    ax.legend(loc="upper left", fontsize=8.5)

    # Panel 3: Packet Drops per Repetition ± 95% CI
    ax = axes[1, 0]
    draw_series(ax, "drops_mean", "drops_ci95")
    ax.set_ylabel("Switch Drops / Repetition")
    ax.set_title("Bottleneck Packet Drops (Mean ± 95% CI)")
    ax.legend(loc="upper left", fontsize=8.5)

    # Panel 4: Jain's Fairness Index ± 95% CI
    ax = axes[1, 1]
    draw_series(ax, "jain_mean", "jain_ci95")
    ax.set_ylim(0, 1.08)
    ax.set_ylabel("Jain's Fairness Index")
    ax.set_title("Per-Round Throughput Fairness (Mean ± 95% CI)")
    ax.legend(loc="lower left", fontsize=8.5)

    exp_title = spec.get("experiment_name", "sweep")
    fig.suptitle(f"Sensitivity Sweep: {exp_title} ({x_label})", fontsize=13, fontweight="bold")
    plt.tight_layout(rect=[0, 0, 1, 0.96])

    out_path = run_dir / "sweep_plots.png"
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze and plot a dctransport-lab sweep run.")
    parser.add_argument("run_dir", type=Path, help="Path to results/<sweep_timestamp> directory")
    args = parser.parse_args()

    run_dir = args.run_dir
    spec = yaml.safe_load((run_dir / "spec.yaml").read_text())
    if "sweep" not in spec:
        raise SystemExit("This run is not a sweep (no 'sweep' section in spec.yaml). Use plot_results.py instead.")

    flows = pd.read_csv(run_dir / "flows.csv")
    qdisc = pd.read_csv(run_dir / "qdisc_summary.csv")

    summary = compute_sweep_summary(spec, flows, qdisc)
    summary_path = run_dir / "sweep_summary.csv"
    summary.to_csv(summary_path, index=False)
    print(f"Saved {summary_path}\n")
    print(summary.to_string(index=False))
    print()

    plot_sweep(run_dir, spec, summary)


if __name__ == "__main__":
    main()