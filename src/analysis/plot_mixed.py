"""Analysis pipeline for mixed Poisson workloads (single run or load sweep).

Generates:
  - mixed_summary.csv (per-class FCT/slowdown + 95% Student-t CIs across reps)
  - For single runs: mixed_plots.png (mice CDF, p50/p95/p99 bars, queue trace)
  - For sweeps:      mixed_sweep_plots.png (2x2 scaling across target load)
"""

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


def _match_val(series: pd.Series, val) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        return pd.Series(np.isclose(series.to_numpy(dtype=float), float(val)), index=series.index)
    return series.astype(str) == str(val)


def summarize_slice(
    flows_slice: pd.DataFrame, qdisc_slice: pd.DataFrame, protos: list[str], sweep_val=None
) -> list[dict]:
    steady = flows_slice[(~flows_slice["is_warmup"]) & (flows_slice["status"] == "ok")]
    rows = []
    for p in protos:
        df = steady[steady["protocol"] == p]
        sm = df[df["size_class"] == "small"]
        lg = df[df["size_class"] == "large"]
        pq = qdisc_slice[qdisc_slice["protocol"] == p]

        rep_sm_p99, rep_sm_slw99, rep_lg_mean = [], [], []
        for _, rdf in df.groupby("repetition"):
            rsm = rdf[rdf["size_class"] == "small"]
            rlg = rdf[rdf["size_class"] == "large"]
            if len(rsm):
                rep_sm_p99.append(float(np.percentile(rsm["fct_ms"], 99)))
                rep_sm_slw99.append(float(np.percentile(rsm["slowdown"], 99)))
            if len(rlg):
                rep_lg_mean.append(float(rlg["fct_ms"].mean()))

        q95s = pq["p95_active_q_kb"].to_numpy(dtype=float) if len(pq) else np.array([0.0])
        drops = pq["q_drops"].to_numpy(dtype=float) if len(pq) else np.array([0.0])
        marks = pq["ecn_marks"].to_numpy(dtype=float) if len(pq) else np.array([0.0])

        row = {}
        if sweep_val is not None:
            row["sweep_value"] = sweep_val
        row.update(
            {
                "protocol": p,
                "flows_ok": len(df),
                "small_n": len(sm),
                "small_p50_ms": round(float(sm["fct_ms"].median()), 2) if len(sm) else 0.0,
                "small_p95_ms": round(float(np.percentile(sm["fct_ms"], 95)), 2) if len(sm) else 0.0,
                "small_p99_ms": round(float(np.percentile(sm["fct_ms"], 99)), 2) if len(sm) else 0.0,
                "small_p99_rep_mean_ms": round(float(np.mean(rep_sm_p99)), 2) if rep_sm_p99 else 0.0,
                "small_p99_ci95_ms": round(ci95_halfwidth(rep_sm_p99), 2),
                "small_slw99_mean": round(float(np.mean(rep_sm_slw99)), 2) if rep_sm_slw99 else 0.0,
                "small_slw99_ci95": round(ci95_halfwidth(rep_sm_slw99), 2),
                "large_mean_ms": round(float(np.mean(rep_lg_mean)), 2) if rep_lg_mean else 0.0,
                "large_ci95_ms": round(ci95_halfwidth(rep_lg_mean), 2),
                "p95_q_kb_mean": round(float(np.mean(q95s)), 2),
                "p95_q_kb_ci95": round(ci95_halfwidth(q95s.tolist()), 2),
                "drops_mean": round(float(np.mean(drops)), 1),
                "marks_mean": round(float(np.mean(marks)), 1),
                "avg_cpu_pct": round(float(pq["host_cpu_pct"].mean()), 2) if len(pq) else 0.0,
            }
        )
        rows.append(row)
    return rows


def plot_single_mixed(
    run_dir: Path, spec: dict, flows: pd.DataFrame, qts: pd.DataFrame | None, protos: list[str]
) -> None:
    steady = flows[(~flows["is_warmup"]) & (flows["status"] == "ok")]
    sm = steady[steady["size_class"] == "small"]
    topo = spec["topology"]
    wl = spec["workload"]
    buf_kb = float(topo["buffer_bytes"]) / 1024.0
    ecn_kb = float(topo.get("ecn_threshold_bytes", 0)) / 1024.0
    colors = {p: PALETTE[i % len(PALETTE)] for i, p in enumerate(protos)}

    ncols = 3 if qts is not None else 2
    fig, axes = plt.subplots(1, ncols, figsize=(5.4 * ncols, 4.8), dpi=150)

    # Panel 1: Small-flow FCT CDF (log x)
    ax = axes[0]
    for p in protos:
        vals = np.sort(sm[sm["protocol"] == p]["fct_ms"].to_numpy(dtype=float))
        y = np.arange(1, len(vals) + 1) / len(vals)
        ax.plot(vals, y, label=p, color=colors[p], linewidth=2.0)
    ax.set_xscale("log")
    ax.set_xlabel("Small-Flow FCT (ms, log scale)")
    ax.set_ylabel("CDF (small flows <= 100 KB)")
    ax.set_title(f"Mice FCT CDF ({int(float(wl['target_load']) * 100)}% Load)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(loc="lower right", fontsize=8.5)

    # Panel 2: Small-flow p50 / p95 / p99
    ax = axes[1]
    x = np.arange(len(protos))
    w = 0.25
    p50s = [float(sm[sm["protocol"] == p]["fct_ms"].median()) for p in protos]
    p95s = [float(np.percentile(sm[sm["protocol"] == p]["fct_ms"], 95)) for p in protos]
    p99s = [float(np.percentile(sm[sm["protocol"] == p]["fct_ms"], 99)) for p in protos]
    ax.bar(x - w, p50s, w, label="p50", color="#4c78a8")
    ax.bar(x, p95s, w, label="p95", color="#f58518")
    ax.bar(x + w, p99s, w, label="p99", color="#e45756")
    ax.set_xticks(x)
    ax.set_xticklabels(protos)
    ax.set_ylabel("Small-Flow FCT (ms)")
    ax.set_title("Mice Latency (p50 / p95 / p99)")
    ax.grid(True, axis="y", alpha=0.35)
    ax.legend(loc="upper left", fontsize=8.5)

    # Panel 3: Standing Queue Trace (Rep 1 steady window)
    if qts is not None:
        ax = axes[2]
        t_start = float(wl.get("warmup_s", 3.0)) + 2.0
        t_end = t_start + 10.0
        for p in protos:
            sub = qts[(qts["protocol"] == p) & (qts["repetition"] == 1)]
            sub = sub[(sub["t_rel_s"] >= t_start) & (sub["t_rel_s"] <= t_end)]
            ax.plot(sub["t_rel_s"], sub["backlog_bytes"] / 1024.0, label=p, color=colors[p], linewidth=1.2, alpha=0.85)
        ax.axhline(buf_kb, color="#b2182b", linestyle=":", linewidth=1.1, label=f"Buffer ({buf_kb:.0f} KB)")
        if ecn_kb > 0:
            ax.axhline(ecn_kb, color="#1b9e77", linestyle="--", linewidth=1.1, label=f"ECN K ({ecn_kb:.0f} KB)")
        ax.set_xlabel("Time (s, Rep 1 steady window)")
        ax.set_ylabel("Switch Queue Depth (KB)")
        ax.set_title("Standing Queue Depth (Elephants + Mice)")
        ax.grid(True, alpha=0.35)
        ax.legend(loc="upper right", fontsize=8)

    plt.tight_layout()
    out_path = run_dir / "mixed_plots.png"
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved {out_path}")


def plot_mixed_sweep(run_dir: Path, spec: dict, summary: pd.DataFrame) -> None:
    sweep_cfg = spec["sweep"]
    sweep_values = sweep_cfg["values"]
    x_label = sweep_cfg.get("label", sweep_cfg["param"])
    protos = [p["name"] for p in spec["protocols"]]
    x_vals = np.asarray(sweep_values, dtype=float)
    x_ticks = [f"{int(v * 100)}%" if sweep_cfg["param"].endswith("target_load") else str(v) for v in sweep_values]

    fig, axes = plt.subplots(2, 2, figsize=(13, 9), dpi=150)

    def draw(ax, y_col: str, ci_col: str | None = None):
        for i, p in enumerate(protos):
            sub = summary[summary["protocol"] == p]
            y = sub[y_col].to_numpy(dtype=float)
            c = PALETTE[i % len(PALETTE)]
            m = MARKERS[i % len(MARKERS)]
            if ci_col:
                yerr = sub[ci_col].to_numpy(dtype=float)
                ax.errorbar(
                    x_vals, y, yerr=yerr, label=p, color=c, marker=m,
                    linewidth=2.0, markersize=6, capsize=4, elinewidth=1.2
                )
            else:
                ax.plot(x_vals, y, label=p, color=c, marker=m, linewidth=2.0, markersize=6)
        ax.set_xticks(x_vals)
        ax.set_xticklabels(x_ticks)
        ax.set_xlabel(x_label)
        ax.grid(True, alpha=0.35)

    # Panel 1: Small-flow p99 FCT
    draw(axes[0, 0], "small_p99_rep_mean_ms", "small_p99_ci95_ms")
    axes[0, 0].set_ylabel("Small-Flow p99 FCT (ms)")
    axes[0, 0].set_title("Mice Tail Latency (p99 FCT ± 95% CI)")
    axes[0, 0].legend(loc="upper left", fontsize=8.5)

    # Panel 2: Small-flow p99 Slowdown
    draw(axes[0, 1], "small_slw99_mean", "small_slw99_ci95")
    axes[0, 1].set_ylabel("Small-Flow p99 Slowdown (× ideal)")
    axes[0, 1].set_title("Mice Tail Slowdown (p99 ± 95% CI)")
    axes[0, 1].legend(loc="upper left", fontsize=8.5)

    # Panel 3: Large-flow Mean FCT (Elephant Throughput Proxy)
    draw(axes[1, 0], "large_mean_ms", "large_ci95_ms")
    axes[1, 0].set_ylabel("Large-Flow Mean FCT (ms)")
    axes[1, 0].set_title("Elephant Completion Time (Mean ± 95% CI)")
    axes[1, 0].legend(loc="upper left", fontsize=8.5)

    # Panel 4: Switch p95 Active Queue Depth
    draw(axes[1, 1], "p95_q_kb_mean", "p95_q_kb_ci95")
    axes[1, 1].set_ylabel("Switch p95 Active Queue (KB)")
    axes[1, 1].set_title("Bottleneck Buffer Occupancy (p95 ± 95% CI)")
    axes[1, 1].legend(loc="upper left", fontsize=8.5)

    fig.suptitle(f"Mixed Web-Search Workload: {spec.get('experiment_name', 'sweep')}", fontsize=13, fontweight="bold")
    plt.tight_layout(rect=[0, 0, 1, 0.96])

    out_path = run_dir / "mixed_sweep_plots.png"
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze and plot a mixed-workload dctransport-lab run.")
    parser.add_argument("run_dir", type=Path, help="Path to results/<run_timestamp> directory")
    args = parser.parse_args()

    run_dir = args.run_dir
    spec = yaml.safe_load((run_dir / "spec.yaml").read_text())
    flows = pd.read_csv(run_dir / "flows.csv")
    qdisc = pd.read_csv(run_dir / "qdisc_summary.csv")
    qts_path = run_dir / "queue_timeseries.csv"
    qts = pd.read_csv(qts_path) if qts_path.exists() else None
    protos = [p["name"] for p in spec["protocols"]]

    if "sweep" in spec:
        rows = []
        for val in spec["sweep"]["values"]:
            f_sub = flows[_match_val(flows["sweep_value"], val)]
            q_sub = qdisc[_match_val(qdisc["sweep_value"], val)]
            rows.extend(summarize_slice(f_sub, q_sub, protos, sweep_val=val))
        summary = pd.DataFrame(rows)
        summary.to_csv(run_dir / "mixed_summary.csv", index=False)
        print(f"Saved {run_dir / 'mixed_summary.csv'}\n")
        print(summary.to_string(index=False))
        print()
        plot_mixed_sweep(run_dir, spec, summary)
    else:
        rows = summarize_slice(flows, qdisc, protos)
        summary = pd.DataFrame(rows)
        summary.to_csv(run_dir / "mixed_summary.csv", index=False)
        print(f"Saved {run_dir / 'mixed_summary.csv'}\n")
        print(summary.to_string(index=False))
        print()
        plot_single_mixed(run_dir, spec, flows, qts, protos)


if __name__ == "__main__":
    main()