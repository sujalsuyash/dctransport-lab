#!/usr/bin/env python3
"""Week 1 sanity check: verify Mininet link delay, HTB rate, ECN marking,
and compare CUBIC vs. CUBIC+ECN vs. DCTCP queue occupancy and throughput."""

import json
import os
import re
import subprocess
import sys
import time
from statistics import mean

from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSBridge
from mininet.topo import SingleSwitchTopo


DURATION_S = 6
WARMUP_S = 1.0
POLL_INTERVAL_S = 0.05


def run_root(cmd: str) -> None:
    subprocess.run(cmd, shell=True, check=True, stdout=subprocess.DEVNULL)


def parse_bytes(val: str, unit: str) -> int:
    num = int(val)
    if unit == "K":
        return num * 1024
    if unit == "M":
        return num * 1024 * 1024
    return num


def read_child_qdisc(switch, iface: str) -> dict:
    """Parse backlog (bytes), drops, and ECN marks from child qdisc handle 10:."""
    out = switch.cmd(f"tc -s qdisc show dev {iface}")
    blocks = re.split(r"(?=^qdisc )", out, flags=re.MULTILINE)
    child = next((b for b in blocks if " 10: " in b), "")

    backlog_m = re.search(r"backlog\s+(\d+)([KM]?)b", child)
    drop_m = re.search(r"dropped\s+(\d+)", child)
    mark_m = re.search(r"marked\s+(\d+)", child)

    return {
        "backlog_bytes": parse_bytes(backlog_m.group(1), backlog_m.group(2)) if backlog_m else 0,
        "dropped": int(drop_m.group(1)) if drop_m else 0,
        "marked": int(mark_m.group(1)) if mark_m else 0,
    }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def configure_qdisc(switch, iface: str, qtype: str, k_bytes: int | None = None) -> None:
    switch.cmd(f"tc qdisc del dev {iface} parent 1:10 2>/dev/null || true")
    if qtype == "pfifo":
        switch.cmd(f"tc qdisc add dev {iface} parent 1:10 handle 10: pfifo limit 200")
    elif qtype == "red":
        assert k_bytes is not None
        burst = max(2, (k_bytes // 1500) + 1)
        switch.cmd(
            f"tc qdisc add dev {iface} parent 1:10 handle 10: red "
            f"limit 300000 min {k_bytes} max {k_bytes + 1} avpkt 1500 "
            f"burst {burst} bandwidth 10mbit probability 1 ecn"
        )


def run_regime(h1, h2, s1, label: str, cc: str, ecn: int, qtype: str, k_bytes: int | None) -> dict:
    configure_qdisc(s1, "s1-eth2", qtype, k_bytes)

    for host in (h1, h2):
        host.cmd(f"sysctl -w net.ipv4.tcp_congestion_control={cc} net.ipv4.tcp_ecn={ecn}")

    # Restart iperf3 server so the listening socket adopts the new CC and ECN settings
    h2.cmd("pkill -x iperf3 2>/dev/null || true")
    h2.cmd("iperf3 -s -D")
    time.sleep(0.3)

    start = time.monotonic()
    proc = h1.popen(
        ["iperf3", "-c", h2.IP(), "-t", str(DURATION_S), "-J"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    q_samples_kb: list[float] = []
    while proc.poll() is None:
        elapsed = time.monotonic() - start
        if elapsed >= WARMUP_S:
            stats = read_child_qdisc(s1, "s1-eth2")
            q_samples_kb.append(stats["backlog_bytes"] / 1024.0)
        time.sleep(POLL_INTERVAL_S)

    stdout, stderr = proc.communicate()
    final_q = read_child_qdisc(s1, "s1-eth2")

    if proc.returncode != 0:
        raise RuntimeError(f"iperf3 failed in {label}: {stderr}")

    data = json.loads(stdout)
    rx_mbps = data["end"]["sum_received"]["bits_per_second"] / 1e6
    retrans = data["end"]["sum_sent"].get("retransmits", 0)
    mean_rtt_ms = data["end"]["streams"][0]["sender"].get("mean_rtt", 0) / 1000.0

    return {
        "label": label,
        "rx_mbps": rx_mbps,
        "mean_rtt_ms": mean_rtt_ms,
        "avg_q_kb": mean(q_samples_kb) if q_samples_kb else 0.0,
        "p95_q_kb": percentile(q_samples_kb, 95),
        "retrans": retrans,
        "ecn_marks": final_q["marked"],
        "q_drops": final_q["dropped"],
    }


def main() -> None:
    if os.geteuid() != 0:
        sys.exit("Run with sudo: sudo python3 scripts/sanity_check.py")

    setLogLevel("warning")

    # Ensure DCTCP module is loaded and permitted inside Mininet namespaces
    run_root("modprobe tcp_dctcp")
    run_root('sysctl -w net.ipv4.tcp_allowed_congestion_control="reno cubic dctcp"')

    net = Mininet(topo=SingleSwitchTopo(2), switch=OVSBridge, controller=None, autoSetMacs=True)
    net.start()
    try:
        h1, h2, s1 = net.get("h1", "h2", "s1")

        # Disable virtual NIC offloads to keep packet sizing realistic
        for node, iface in ((h1, "h1-eth0"), (h2, "h2-eth0"), (s1, "s1-eth1"), (s1, "s1-eth2")):
            node.cmd(f"ethtool -K {iface} tso off gso off gro off")

        # Host-side propagation delay (2 ms base RTT) + 10 Mbps bottleneck on switch egress
        h1.cmd("tc qdisc add dev h1-eth0 root netem delay 1ms")
        h2.cmd("tc qdisc add dev h2-eth0 root netem delay 1ms")
        s1.cmd("tc qdisc add dev s1-eth2 root handle 1: htb default 10")
        s1.cmd("tc class add dev s1-eth2 parent 1: classid 1:10 htb rate 10mbit ceil 10mbit")

        # Baseline unloaded ping check
        ping_out = h1.cmd(f"ping -c 5 -i 0.2 {h2.IP()}")
        rtt_m = re.search(r"rtt min/avg/max/mdev = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)", ping_out)
        if rtt_m:
            print(f"Baseline RTT (unloaded): min={rtt_m.group(1)} ms  avg={rtt_m.group(2)} ms  max={rtt_m.group(3)} ms\n")

        regimes = [
            ("CUBIC (pfifo 200p)", "cubic", 0, "pfifo", None),
            ("CUBIC+ECN (K=30KB)", "cubic", 1, "red", 30000),
            ("DCTCP (K=30KB)",     "dctcp", 1, "red", 30000),
            ("CUBIC+ECN (K=6KB)",  "cubic", 1, "red", 6000),
            ("DCTCP (K=6KB)",      "dctcp", 1, "red", 6000),
        ]

        results = []
        for label, cc, ecn, qtype, k_bytes in regimes:
            print(f"Running {label} ({DURATION_S}s)...", flush=True)
            results.append(run_regime(h1, h2, s1, label, cc, ecn, qtype, k_bytes))

        print()
        header = f"{'Regime':<20} {'Rx Mbps':>8} {'TCP RTT':>9} {'Avg Q':>8} {'p95 Q':>8} {'Retr':>6} {'Marks':>7} {'Drops':>6}"
        print(header)
        print("-" * len(header))
        for r in results:
            print(
                f"{r['label']:<20} "
                f"{r['rx_mbps']:>8.2f} "
                f"{r['mean_rtt_ms']:>7.1f}ms "
                f"{r['avg_q_kb']:>6.1f}KB "
                f"{r['p95_q_kb']:>6.1f}KB "
                f"{r['retrans']:>6d} "
                f"{r['ecn_marks']:>7d} "
                f"{r['q_drops']:>6d}"
            )
    finally:
        net.stop()


if __name__ == "__main__":
    main()