#!/usr/bin/env python3
"""Experiment orchestrator: reads a YAML spec (single run or parameter sweep,
incast or mixed Poisson workload), runs all protocols and repetitions, collects
flow FCTs + switch queue time series + host CPU usage, and prints a summary."""

import argparse
import copy
import csv
import json
import os
import platform
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

import yaml
from mininet.log import setLogLevel

from src.collectors.qdisc import QdiscCollector
from src.topology.leaf_spine import build_leaf_spine_net
from src.topology.single_switch import build_single_switch_net
from src.workloads.incast import run_incast_workload
from src.workloads.mixed import run_mixed_workload


def run_root(cmd: str) -> None:
    subprocess.run(cmd, shell=True, check=True, stdout=subprocess.DEVNULL)


def _restore_ownership(run_dir: Path) -> None:
    """When run under sudo, hand ownership of results/ and run_dir back to the invoking user."""
    uid = os.environ.get("SUDO_UID")
    gid = os.environ.get("SUDO_GID")
    if uid is None or gid is None:
        return
    uid_i, gid_i = int(uid), int(gid)
    if run_dir.parent.exists():
        os.chown(run_dir.parent, uid_i, gid_i)
    os.chown(run_dir, uid_i, gid_i)
    for item in run_dir.rglob("*"):
        os.chown(item, uid_i, gid_i)


def _set_nested(cfg: dict, dotted_key: str, value) -> None:
    """Set a nested dict field using dot notation, e.g. 'workload.target_load'."""
    parts = dotted_key.split(".")
    curr = cfg
    for key in parts[:-1]:
        curr = curr[key]
    curr[parts[-1]] = value


def get_env_metadata() -> dict:
    def safe_cmd(cmd: str) -> str:
        try:
            return subprocess.check_output(
                cmd, shell=True, stderr=subprocess.DEVNULL, text=True
            ).strip()
        except Exception:
            return "unknown"

    cpu_line = safe_cmd("lscpu | grep -m1 'Model name'")
    cpu_model = cpu_line.split(":", 1)[1].strip() if ":" in cpu_line else "unknown"

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "kernel": platform.release(),
        "os": safe_cmd("lsb_release -ds"),
        "cpu_model": cpu_model,
        "python_version": platform.python_version(),
        "git_commit": safe_cmd("git rev-parse --short HEAD"),
    }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def _print_incast_summary(
    protocols: list[dict],
    flows: list[dict],
    qdisc_rows: list[dict],
    title: str | None = None,
) -> None:
    if title:
        print(f"\n=== {title} ===")
    header = (
        f"{'Protocol':<10} {'OK/Tot':>8} {'p50 FCT':>9} {'p95 FCT':>9} {'p99 FCT':>9} "
        f"{'Avg Max':>9} {'p95 Q':>8} {'Max Q':>8} {'Drops/r':>8} {'CPU%':>6}"
    )
    print(header)
    print("-" * len(header))

    for proto in protocols:
        pname = proto["name"]
        p_flows = [r for r in flows if r["protocol"] == pname and not r["is_warmup"]]
        ok_fcts = [r["fct_ms"] for r in p_flows if r["status"] == "ok" and r["fct_ms"] >= 0]

        by_round: dict[tuple[int, int], list[dict]] = defaultdict(list)
        for r in p_flows:
            if r["status"] == "ok" and r["fct_ms"] > 0:
                by_round[(r["repetition"], r["round"])].append(r)

        round_maxes = [grp[0]["round_max_fct_ms"] for grp in by_round.values()]
        p_q = [q for q in qdisc_rows if q["protocol"] == pname]

        avg_p95_q = mean(q["p95_active_q_kb"] for q in p_q) if p_q else 0.0
        avg_max_q = mean(q["max_q_kb"] for q in p_q) if p_q else 0.0
        avg_drops = mean(q["q_drops"] for q in p_q) if p_q else 0.0
        avg_cpu = mean(q["host_cpu_pct"] for q in p_q) if p_q else 0.0

        print(
            f"{pname:<10} "
            f"{len(ok_fcts):>3d}/{len(p_flows):<4d} "
            f"{percentile(ok_fcts, 50):>7.1f}ms "
            f"{percentile(ok_fcts, 95):>7.1f}ms "
            f"{percentile(ok_fcts, 99):>7.1f}ms "
            f"{(mean(round_maxes) if round_maxes else 0.0):>7.1f}ms "
            f"{avg_p95_q:>6.1f}KB "
            f"{avg_max_q:>6.1f}KB "
            f"{avg_drops:>8.1f} "
            f"{avg_cpu:>5.1f}%"
        )


def _print_mixed_summary(
    protocols: list[dict],
    flows: list[dict],
    qdisc_rows: list[dict],
    title: str | None = None,
) -> None:
    if title:
        print(f"\n=== {title} ===")
    header = (
        f"{'Protocol':<10} {'OK/Tot':>9} {'Sm p50':>8} {'Sm p99':>8} {'Sm Slw99':>9} "
        f"{'Lg Mean':>9} {'p95 Q':>8} {'Drops/r':>8} {'Marks/r':>8} {'CPU%':>6}"
    )
    print(header)
    print("-" * len(header))

    for proto in protocols:
        pname = proto["name"]
        p_flows = [r for r in flows if r["protocol"] == pname and not r["is_warmup"]]
        ok_flows = [r for r in p_flows if r["status"] == "ok" and r["fct_ms"] >= 0]

        sm_fcts = [r["fct_ms"] for r in ok_flows if r["size_class"] == "small"]
        sm_slw = [r["slowdown"] for r in ok_flows if r["size_class"] == "small" and r["slowdown"] > 0]
        lg_fcts = [r["fct_ms"] for r in ok_flows if r["size_class"] == "large"]

        p_q = [q for q in qdisc_rows if q["protocol"] == pname]
        avg_p95_q = mean(q["p95_active_q_kb"] for q in p_q) if p_q else 0.0
        avg_drops = mean(q["q_drops"] for q in p_q) if p_q else 0.0
        avg_marks = mean(q["ecn_marks"] for q in p_q) if p_q else 0.0
        avg_cpu = mean(q["host_cpu_pct"] for q in p_q) if p_q else 0.0

        print(
            f"{pname:<10} "
            f"{len(ok_flows):>4d}/{len(p_flows):<4d} "
            f"{percentile(sm_fcts, 50):>6.1f}ms "
            f"{percentile(sm_fcts, 99):>6.1f}ms "
            f"{percentile(sm_slw, 99):>8.2f}x "
            f"{(mean(lg_fcts) if lg_fcts else 0.0):>7.1f}ms "
            f"{avg_p95_q:>6.1f}KB "
            f"{avg_drops:>8.1f} "
            f"{avg_marks:>8.1f} "
            f"{avg_cpu:>5.1f}%"
        )


def run_experiment(spec_path: Path) -> Path:
    spec = yaml.safe_load(spec_path.read_text())
    exp_name = spec["experiment_name"]
    wl_type = spec["workload"]["type"]
    reps = int(spec.get("repetitions", 1))
    seed = int(spec.get("seed", 42))
    collector_cfg = spec.get("collector", {})
    poll_interval = float(collector_cfg.get("poll_interval_s", 0.01))
    save_timeseries = bool(collector_cfg.get("save_timeseries", True))
    protocols = spec["protocols"]
    sweep_cfg = spec.get("sweep")

    run_root("modprobe tcp_dctcp")
    run_root('sysctl -w net.ipv4.tcp_allowed_congestion_control="reno cubic dctcp"')

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path("results") / f"{exp_name}_{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)

    metadata = get_env_metadata()
    (out_dir / "metadata.json").write_text(json.dumps(metadata, indent=2))
    (out_dir / "spec.yaml").write_text(yaml.safe_dump(spec, sort_keys=False))

    if sweep_cfg:
        sweep_param = sweep_cfg["param"]
        sweep_points = []
        for val in sweep_cfg["values"]:
            pt_spec = copy.deepcopy(spec)
            _set_nested(pt_spec, sweep_param, val)
            sweep_points.append((sweep_param, val, pt_spec))
    else:
        sweep_param = None
        sweep_points = [(None, None, spec)]

    all_flows: list[dict] = []
    all_q_series: list[dict] = []
    qdisc_rows: list[dict] = []

    setLogLevel("warning")

    for s_param, s_val, pt_spec in sweep_points:
        topo_cfg = pt_spec["topology"]
        wl_cfg = pt_spec["workload"]
        tag = f"{s_param.split('.')[-1]}={s_val} | " if s_param else ""

        for proto in protocols:
            pname = proto["name"]
            for rep in range(1, reps + 1):
                print(f"[{tag}{pname}] repetition {rep}/{reps}...", flush=True)
                topo_type = topo_cfg.get("type", "single_switch")
                if topo_type == "single_switch":
                    net, handles = build_single_switch_net(topo_cfg, proto)
                elif topo_type == "leaf_spine":
                    net, handles = build_leaf_spine_net(topo_cfg, proto)
                else:
                    raise ValueError(f"Unsupported topology type '{topo_type}'")
                collector = QdiscCollector(
                    handles["recv_port"],
                    interval_s=poll_interval,
                    netns_pid=handles.get("recv_port_pid"),
                )
                try:
                    collector.start()
                    if wl_type == "incast":
                        records = run_incast_workload(
                            senders=handles["senders"],
                            receiver=handles["receiver"],
                            flow_size_kb=int(wl_cfg["flow_size_kb"]),
                            rounds=int(wl_cfg["rounds"]),
                            warmup_rounds=int(wl_cfg.get("warmup_rounds", 0)),
                            seed=seed + rep,
                            base_port=6000 + rep * 100,
                        )
                    elif wl_type == "mixed":
                        base_rtt_ms = (6.0 if topo_cfg.get("type") == "leaf_spine" else 2.0) * float(topo_cfg["delay_ms"])
                        records = run_mixed_workload(
                            senders=handles["senders"],
                            receiver=handles["receiver"],
                            bandwidth_mbps=float(topo_cfg["bandwidth_mbps"]),
                            base_rtt_ms=base_rtt_ms,
                            target_load=float(wl_cfg["target_load"]),
                            warmup_s=float(wl_cfg.get("warmup_s", 3.0)),
                            duration_s=float(wl_cfg.get("duration_s", 15.0)),
                            drain_timeout_s=float(wl_cfg.get("drain_timeout_s", 10.0)),
                            seed=seed + rep,
                            port=7000 + rep * 10,
                        )
                    else:
                        raise ValueError(f"Unsupported workload type '{wl_type}'")
                finally:
                    q_final = collector.stop()
                    net.stop()
                    time.sleep(0.2)

                for rec in records:
                    rec["protocol"] = pname
                    rec["repetition"] = rep
                    if s_param is not None:
                        rec["sweep_param"] = s_param
                        rec["sweep_value"] = s_val
                    all_flows.append(rec)

                active_kb = [
                    s["backlog_bytes"] / 1024.0
                    for s in collector.samples
                    if s["backlog_bytes"] > 0
                ]
                if save_timeseries:
                    for s in collector.samples:
                        row = {
                            "protocol": pname,
                            "repetition": rep,
                            "t_rel_s": s["t_rel_s"],
                            "backlog_bytes": s["backlog_bytes"],
                            "backlog_pkts": s["backlog_pkts"],
                            "ecn_marks": s["ecn_marks"],
                            "q_drops": s["q_drops"],
                        }
                        if s_param is not None:
                            row["sweep_param"] = s_param
                            row["sweep_value"] = s_val
                        all_q_series.append(row)

                q_row = {
                    "protocol": pname,
                    "repetition": rep,
                    "ecn_marks": q_final["ecn_marks"],
                    "q_drops": q_final["q_drops"],
                    "p95_active_q_kb": round(percentile(active_kb, 95), 2),
                    "max_q_kb": round(max(active_kb), 2) if active_kb else 0.0,
                    "host_cpu_pct": q_final["host_cpu_pct"],
                }
                if s_param is not None:
                    q_row["sweep_param"] = s_param
                    q_row["sweep_value"] = s_val
                qdisc_rows.append(q_row)

    sweep_cols = ["sweep_param", "sweep_value"] if sweep_param is not None else []

    if wl_type == "incast":
        flow_fields = sweep_cols + [
            "protocol",
            "repetition",
            "round",
            "is_warmup",
            "sender",
            "flow_size_bytes",
            "fct_ms",
            "round_max_fct_ms",
            "status",
        ]
    else:
        flow_fields = sweep_cols + [
            "protocol",
            "repetition",
            "flow_id",
            "arrival_offset_s",
            "is_warmup",
            "sender",
            "flow_size_bytes",
            "size_class",
            "fct_ms",
            "ideal_fct_ms",
            "slowdown",
            "status",
        ]

    with (out_dir / "flows.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=flow_fields)
        writer.writeheader()
        writer.writerows(all_flows)

    qdisc_fields = sweep_cols + [
        "protocol",
        "repetition",
        "ecn_marks",
        "q_drops",
        "p95_active_q_kb",
        "max_q_kb",
        "host_cpu_pct",
    ]
    with (out_dir / "qdisc_summary.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=qdisc_fields)
        writer.writeheader()
        writer.writerows(qdisc_rows)

    if save_timeseries:
        qts_fields = sweep_cols + [
            "protocol",
            "repetition",
            "t_rel_s",
            "backlog_bytes",
            "backlog_pkts",
            "ecn_marks",
            "q_drops",
        ]
        with (out_dir / "queue_timeseries.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=qts_fields)
            writer.writeheader()
            writer.writerows(all_q_series)

    _restore_ownership(out_dir)

    print(f"\nResults saved to: {out_dir}")
    printer = _print_incast_summary if wl_type == "incast" else _print_mixed_summary

    if sweep_param is not None:
        for _, s_val, _ in sweep_points:
            f_sub = [r for r in all_flows if r["sweep_value"] == s_val]
            q_sub = [q for q in qdisc_rows if q["sweep_value"] == s_val]
            printer(protocols, f_sub, q_sub, title=f"{sweep_param} = {s_val}")
    else:
        print()
        printer(protocols, all_flows, qdisc_rows)

    return out_dir


def main() -> None:
    if os.geteuid() != 0:
        sys.exit("Run with sudo: sudo PYTHONPATH=. python3 src/orchestrator/runner.py")

    parser = argparse.ArgumentParser(
        description="Run a dctransport-lab experiment (single run or sweep) from a YAML spec."
    )
    parser.add_argument(
        "--spec",
        type=Path,
        default=Path("experiments/incast_mvp.yaml"),
        help="Path to experiment YAML file",
    )
    args = parser.parse_args()
    run_experiment(args.spec)


if __name__ == "__main__":
    main()