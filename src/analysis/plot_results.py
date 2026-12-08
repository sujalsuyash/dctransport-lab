#!/usr/bin/env python3
"""Analysis pipeline: turn a raw results/<run> directory into summary_stats.csv
(with 95% Student-t confidence intervals) and publication-ready PNG figures."""

import argparse
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml


# Two-sided 95% Student-t critical values for df = 1..20 (above 20 -> 1.96)
T_CRIT_95 = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
    16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
}

PALETTE = ["#d95f02", "#7570b3", "#e7298a", "#1b9e77", "#1f78b4", "#a6761d"]


def ci95_halfwidth(values: list[float]) -> float:
    arr = np.asarray(values, dtype=float)
    n = len(arr)
    if n < 2:
        return 0.0
    std = float(np.std(arr, ddof=1))
    t_val = T_CRIT_95.get(n - 1, 1.96)
    return t_val * std / math.sqrt(n)


def jains_index(throughputs: np.ndarray) -> float:
    if len(throughputs) == 0:
        return 0.0
    den = len(throughputs) * float(np.sum(throughputs ** 2))
    return float((np.sum(throughputs) ** 2) / den) if den > 0 else 0.0


def compute_summary(
    flows: pd.DataFrame, qdisc: pd.DataFrame, protos: list[str]
) -> pd.DataFrame:
    if "is_warmup" in flows.columns:
        steady = flows[(~flows["is_warmup"]) & (flows["status"] == "ok")].copy()
    else:
        steady = flows[flows["status"] == "ok"].copy()

    rows = []
    for p in protos:
        df = steady[steady["protocol"] == p]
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

        pq = qdisc[qdisc["protocol"] == p]
        rows.append(
            {
                "protocol": p,
                "flows_ok": len(df),
                "p50_fct_ms": round(float(np.median(fcts)), 2),
                "p95_fct_ms": round(float(np.percentile(fcts, 95)), 2),
                "p99_fct_ms": round(float(np.percentile(fcts, 99)), 2),
                "p99_rep_mean_ms": round(float(np.mean(rep_p99)), 2),
                "p99_rep_ci95_ms": round(ci95_halfwidth(rep_p99), 2),
                "barrier_mean_ms": round(float(np.mean(rep_barrier)), 2),
                "barrier_ci95_ms": round(ci95_halfwidth(rep_barrier), 2),
                "jain_fairness": round(float(np.mean(rep_jain)), 4),
                "avg_drops_per_rep": round(float(pq["q_drops"].mean()), 1),
                "avg_marks_per_rep": round(float(pq["ecn_marks"].mean()), 1),
                "avg_p95_q_kb": round(float(pq["p95_active_q_kb"].mean()), 2)
                if "p95_active_q_kb" in pq
                else 0.0,
                "avg_cpu_pct": round(float(pq["host_cpu_pct"].mean()), 2)
                if "host_cpu_pct" in pq
                else 0.0,
            }
        )

    return pd.DataFrame(rows)


def plot_fct_and_queue(
    run_dir: Path,
    spec: dict,
    flows: pd.DataFrame,
    qts: pd.DataFrame | None,
    protos: list[str],
) -> None:
    if "is_warmup" in flows.columns:
        steady = flows[(~flows["is_warmup"]) & (flows["status"] == "ok")].copy()
    else:
        steady = flows[flows["status"] == "ok"].copy()

    topo = spec["topology"]
    wl = spec["workload"]
    n_senders = int(topo["num_senders"])
    flow_kb = int(wl["flow_size_kb"])
    bw_mbps = float(topo["bandwidth_mbps"])
    buf_kb = float(topo["buffer_bytes"]) / 1024.0
    ecn_kb = float(topo.get("ecn_threshold_bytes", 0)) / 1024.0

    # Wire minimum including Ethernet/IP/TCP header overhead (~1514/1448)
    total_bytes = n_senders * flow_kb * 1024
    wire_min_ms = (total_bytes * 8.0 / (bw_mbps * 1e6)) * 1000.0 * (1514.0 / 1448.0)

    colors = {p: PALETTE[i % len(PALETTE)] for i, p in enumerate(protos)}
    ncols = 3 if qts is not None else 2
    fig, axes = plt.subplots(1, ncols, figsize=(5.4 * ncols, 4.8), dpi=150)

    # Panel 1: FCT Empirical CDF
    ax = axes[0]
    for p in protos:
        vals = np.sort(steady[steady["protocol"] == p]["fct_ms"].to_numpy(dtype=float))
        y = np.arange(1, len(vals) + 1) / len(vals)
        ax.plot(vals, y, label=p, color=colors[p], linewidth=2.0)
    ax.axvline(wire_min_ms, color="#333333", linestyle="--", linewidth=1.2, label=f"Wire min (~{wire_min_ms:.0f} ms)")
    p995 = float(np.percentile(steady["fct_ms"], 99.5))
    ax.set_xlim(0, max(wire_min_ms * 2.0, p995 * 1.08))
    ax.set_xlabel("Flow Completion Time (ms)")
    ax.set_ylabel("CDF (fraction of flows)")
    ax.set_title(f"FCT CDF ({n_senders}-sender Incast, {flow_kb} KB)")
    ax.grid(True, alpha=0.35)
    ax.legend(loc="lower right", fontsize=8.5)

    # Panel 2: p50 / p95 / p99 Bar Comparison
    ax = axes[1]
    x = np.arange(len(protos))
    w = 0.25
    p50s = [float(np.median(steady[steady["protocol"] == p]["fct_ms"])) for p in protos]
    p95s = [float(np.percentile(steady[steady["protocol"] == p]["fct_ms"], 95)) for p in protos]
    p99s = [float(np.percentile(steady[steady["protocol"] == p]["fct_ms"], 99)) for p in protos]

    ax.bar(x - w, p50s, w, label="p50 FCT", color="#4c78a8")
    ax.bar(x, p95s, w, label="p95 FCT", color="#f58518")
    ax.bar(x + w, p99s, w, label="p99 FCT", color="#e45756")
    ax.axhline(wire_min_ms, color="#333333", linestyle="--", linewidth=1.1, label=f"Wire min (~{wire_min_ms:.0f} ms)")
    ax.set_xticks(x)
    ax.set_xticklabels(protos)
    ax.set_ylabel("FCT (ms)")
    ax.set_title("Median vs. Tail FCT (p50 / p95 / p99)")
    ax.grid(True, axis="y", alpha=0.35)
    ax.legend(loc="upper left", fontsize=8.5)

    # Panel 3: Active Switch Queue Occupancy
    if qts is not None:
        ax = axes[2]
        active_data = [
            qts[(qts["protocol"] == p) & (qts["backlog_bytes"] > 0)]["backlog_bytes"].to_numpy(dtype=float) / 1024.0
            for p in protos
        ]
        bp = ax.boxplot(active_data, patch_artist=True, showfliers=False)
        for patch, p in zip(bp["boxes"], protos):
            patch.set_facecolor(colors[p])
            patch.set_alpha(0.65)
        ax.set_xticks(range(1, len(protos) + 1))
        ax.set_xticklabels(protos)
        ax.axhline(buf_kb, color="#b2182b", linestyle=":", linewidth=1.3, label=f"Buffer ({buf_kb:.0f} KB)")
        if ecn_kb > 0:
            ax.axhline(ecn_kb, color="#1b9e77", linestyle="--", linewidth=1.3, label=f"ECN K ({ecn_kb:.0f} KB)")
        ax.set_ylabel("Active Switch Queue (KB)")
        ax.set_title("Active Queue Occupancy (backlog > 0)")
        ax.grid(True, axis="y", alpha=0.35)
        ax.legend(loc="lower right", fontsize=8.5)

    plt.tight_layout()
    out_path = run_dir / "fct_cdf_and_percentiles.png"
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved {out_path}")


def plot_queue_timeseries(
    run_dir: Path, spec: dict, qts: pd.DataFrame, protos: list[str]
) -> None:
    topo = spec["topology"]
    buf_kb = float(topo["buffer_bytes"]) / 1024.0
    ecn_kb = float(topo.get("ecn_threshold_bytes", 0)) / 1024.0
    colors = {p: PALETTE[i % len(PALETTE)] for i, p in enumerate(protos)}

    fig, axes = plt.subplots(
        len(protos), 1, figsize=(11, 2.3 * len(protos)), sharey=True, dpi=140
    )
    if len(protos) == 1:
        axes = [axes]

    for ax, p in zip(axes, protos):
        sub = qts[(qts["protocol"] == p) & (qts["repetition"] == 1)]
        y_kb = sub["backlog_bytes"].to_numpy(dtype=float) / 1024.0
        t = sub["t_rel_s"].to_numpy(dtype=float)
        ax.fill_between(t, y_kb, color=colors[p], alpha=0.3)
        ax.plot(t, y_kb, color=colors[p], linewidth=1.2)
        ax.axhline(buf_kb, color="#b2182b", linestyle=":", linewidth=1.0, label=f"Buffer ({buf_kb:.0f} KB)")
        if ecn_kb > 0:
            ax.axhline(ecn_kb, color="#1b9e77", linestyle="--", linewidth=1.0, label=f"ECN K ({ecn_kb:.0f} KB)")
        ax.set_ylabel("Queue (KB)")
        ax.set_title(f"{p} — Switch Queue Occupancy Over Time (Rep 1)")
        ax.grid(True, alpha=0.3)
        ax.legend(loc="upper right", fontsize=8)

    axes[-1].set_xlabel("Time since repetition start (s)")
    plt.tight_layout()
    out_path = run_dir / "queue_timeseries.png"
    plt.savefig(out_path, dpi=140)
    plt.close(fig)
    print(f"Saved {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze and plot a dctransport-lab run.")
    parser.add_argument("run_dir", type=Path, help="Path to results/<experiment_timestamp> directory")
    args = parser.parse_args()

    run_dir = args.run_dir
    spec = yaml.safe_load((run_dir / "spec.yaml").read_text())
    flows = pd.read_csv(run_dir / "flows.csv")
    qdisc = pd.read_csv(run_dir / "qdisc_summary.csv")
    qts_path = run_dir / "queue_timeseries.csv"
    qts = pd.read_csv(qts_path) if qts_path.exists() else None

    protos = [p["name"] for p in spec["protocols"]]
    summary = compute_summary(flows, qdisc, protos)

    summary_path = run_dir / "summary_stats.csv"
    summary.to_csv(summary_path, index=False)
    print(f"Saved {summary_path}\n")
    print(summary.to_string(index=False))
    print()

    plot_fct_and_queue(run_dir, spec, flows, qts, protos)
    if qts is not None:
        plot_queue_timeseries(run_dir, spec, qts, protos)


if __name__ == "__main__":
    main()