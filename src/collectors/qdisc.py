"""Background switch/router queue-length and host CPU utilization collector."""

import re
import subprocess
import threading
import time


def _parse_bytes(val: str, unit: str) -> int:
    num = int(val)
    if unit == "K":
        return num * 1024
    if unit == "M":
        return num * 1024 * 1024
    return num


def _read_cpu_times() -> tuple[int, int]:
    """Return (idle_jiffies, total_jiffies) from /proc/stat."""
    with open("/proc/stat", "r", encoding="utf-8") as f:
        parts = f.readline().split()[1:]
    vals = [int(x) for x in parts]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return idle, sum(vals)


def read_qdisc_snapshot(
    iface: str, handle: str = "10:", netns_pid: int | None = None
) -> dict:
    """Read backlog (bytes & pkts), drops, and ECN marks from a tc child qdisc."""
    cmd = ["tc", "-s", "qdisc", "show", "dev", iface]
    if netns_pid is not None:
        cmd = ["nsenter", "-t", str(netns_pid), "-n"] + cmd

    out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True)
    blocks = re.split(r"(?=^qdisc )", out, flags=re.MULTILINE)
    child = next((b for b in blocks if f" {handle} " in b), "")

    backlog_m = re.search(r"backlog\s+(\d+)([KM]?)b\s+(\d+)p", child)
    drop_m = re.search(r"dropped\s+(\d+)", child)
    mark_m = re.search(r"marked\s+(\d+)", child)

    return {
        "backlog_bytes": _parse_bytes(backlog_m.group(1), backlog_m.group(2)) if backlog_m else 0,
        "backlog_pkts": int(backlog_m.group(3)) if backlog_m else 0,
        "q_drops": int(drop_m.group(1)) if drop_m else 0,
        "ecn_marks": int(mark_m.group(1)) if mark_m else 0,
    }


class QdiscCollector:
    """Polls egress queue stats in a background thread and tracks host CPU %."""

    def __init__(
        self,
        iface: str,
        interval_s: float = 0.01,
        handle: str = "10:",
        netns_pid: int | None = None,
    ):
        self.iface = iface
        self.interval_s = interval_s
        self.handle = handle
        self.netns_pid = netns_pid
        self.samples: list[dict] = []
        self.host_cpu_pct: float = 0.0

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0: float = 0.0
        self._cpu_start: tuple[int, int] = (0, 0)

    def start(self) -> None:
        self.samples = []
        self._stop_event.clear()
        self._t0 = time.monotonic()
        self._cpu_start = _read_cpu_times()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            t_rel = time.monotonic() - self._t0
            try:
                snap = read_qdisc_snapshot(self.iface, self.handle, self.netns_pid)
                snap["t_rel_s"] = round(t_rel, 4)
                self.samples.append(snap)
            except Exception:
                pass
            self._stop_event.wait(self.interval_s)

    def stop(self) -> dict:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

        idle1, total1 = _read_cpu_times()
        d_idle = idle1 - self._cpu_start[0]
        d_total = total1 - self._cpu_start[1]
        self.host_cpu_pct = round(100.0 * (1.0 - d_idle / d_total), 2) if d_total > 0 else 0.0

        try:
            final = read_qdisc_snapshot(self.iface, self.handle, self.netns_pid)
        except Exception:
            final = {"backlog_bytes": 0, "backlog_pkts": 0, "q_drops": 0, "ecn_marks": 0}

        final["host_cpu_pct"] = self.host_cpu_pct
        return final