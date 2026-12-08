"""Poisson mixed-traffic workload generator (Web-Search heavy-tailed CDF).

Runs one persistent multi-threaded worker per sender and one persistent receiver
sink so hundreds of Poisson flows fire with minimal process-launch jitter and
identical seeded arrival schedules across protocols.
"""

import json
import os
import random
import subprocess
import tempfile
import time


# Empirical Web-Search-inspired CDF (size_bytes, cumulative_prob)
# 78% of flows <= 100 KB (~12.9% of bytes); 4% of flows >= 1 MB (~48.2% of bytes).
# Mean flow size = 171,100 bytes (~167.1 KB).
WEBSEARCH_CDF = [
    (6_000, 0.00),
    (10_000, 0.20),
    (20_000, 0.45),
    (50_000, 0.65),
    (100_000, 0.78),
    (250_000, 0.86),
    (500_000, 0.92),
    (1_000_000, 0.96),
    (2_000_000, 0.985),
    (4_000_000, 1.00),
]


def cdf_mean_bytes(cdf: list[tuple[int, float]]) -> float:
    mean_b = 0.0
    for (s0, p0), (s1, p1) in zip(cdf[:-1], cdf[1:]):
        mean_b += (p1 - p0) * 0.5 * (s0 + s1)
    return mean_b


def sample_cdf_bytes(rng: random.Random, cdf: list[tuple[int, float]]) -> int:
    u = rng.random()
    for (s0, p0), (s1, p1) in zip(cdf[:-1], cdf[1:]):
        if u <= p1:
            frac = (u - p0) / (p1 - p0) if p1 > p0 else 0.0
            return int(round(s0 + frac * (s1 - s0)))
    return int(cdf[-1][0])


def classify_size(flow_bytes: int) -> str:
    if flow_bytes <= 100_000:
        return "small"
    if flow_bytes <= 1_000_000:
        return "medium"
    return "large"


def generate_poisson_schedule(
    num_senders: int,
    bandwidth_mbps: float,
    target_load: float,
    warmup_s: float,
    duration_s: float,
    seed: int,
) -> list[dict]:
    """Generate a deterministic list of Poisson flow arrivals across senders."""
    rng = random.Random(seed)
    mean_b = cdf_mean_bytes(WEBSEARCH_CDF)
    target_bytes_per_s = float(target_load) * (float(bandwidth_mbps) * 1e6 / 8.0)
    lam = target_bytes_per_s / mean_b  # aggregate flows/second

    total_s = float(warmup_s) + float(duration_s)
    t = 0.0
    flow_id = 0
    schedule: list[dict] = []

    while True:
        t += rng.expovariate(lam)
        if t >= total_s:
            break
        flow_id += 1
        size_b = sample_cdf_bytes(rng, WEBSEARCH_CDF)
        sender_idx = rng.randrange(num_senders)
        schedule.append(
            {
                "flow_id": flow_id,
                "arrival_offset_s": round(t, 5),
                "is_warmup": t < float(warmup_s),
                "sender_idx": sender_idx,
                "flow_size_bytes": size_b,
                "size_class": classify_size(size_b),
            }
        )
    return schedule


def run_mixed_workload(
    senders: list,
    receiver,
    bandwidth_mbps: float,
    base_rtt_ms: float,
    target_load: float = 0.6,
    warmup_s: float = 3.0,
    duration_s: float = 15.0,
    drain_timeout_s: float = 10.0,
    seed: int = 42,
    port: int = 7000,
) -> list[dict]:
    """Execute a Poisson mixed-traffic workload and return per-flow records."""
    schedule = generate_poisson_schedule(
        num_senders=len(senders),
        bandwidth_mbps=bandwidth_mbps,
        target_load=target_load,
        warmup_s=warmup_s,
        duration_s=duration_s,
        seed=seed,
    )

    recv_ip = receiver.IP()
    ready_path = f"/tmp/mixed_srv_{port}.ready"
    stop_path = f"/tmp/mixed_srv_{port}.stop"
    for p in (ready_path, stop_path):
        if os.path.exists(p):
            os.remove(p)

    server_script = f"""
import os, pathlib, socket, struct, threading

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", {port}))
srv.listen(512)
srv.settimeout(0.25)
pathlib.Path("{ready_path}").write_text("ready")

def recv_exact(conn, n):
    rem = n
    chunks = []
    while rem > 0:
        data = conn.recv(min(65536, rem))
        if not data:
            return None
        if n <= 16:
            chunks.append(data)
        rem -= len(data)
    return b"".join(chunks) if n <= 16 else b""

def handle_conn(conn):
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(20.0)
        hdr = recv_exact(conn, 8)
        if hdr is None or len(hdr) != 8:
            return
        target_bytes = struct.unpack("!Q", hdr)[0]
        if recv_exact(conn, target_bytes) is not None:
            conn.sendall(b"OK")
    except Exception:
        pass
    finally:
        conn.close()

threads = []
while not os.path.exists("{stop_path}"):
    try:
        conn, _ = srv.accept()
    except socket.timeout:
        continue
    except OSError:
        break
    t = threading.Thread(target=handle_conn, args=(conn,), daemon=True)
    t.start()
    threads.append(t)

for t in threads:
    t.join(timeout=5.0)
srv.close()
"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as sf:
        sf.write(server_script)
        srv_path = sf.name
    os.chmod(srv_path, 0o644)

    receiver.cmd(f"python3 {srv_path} >/tmp/mixed_srv_{port}.log 2>&1 &")
    deadline = time.monotonic() + 3.0
    while not os.path.exists(ready_path) and time.monotonic() < deadline:
        time.sleep(0.01)

    worker_script = """
import json, socket, struct, sys, threading, time

recv_ip = sys.argv[1]
port = int(sys.argv[2])
start_at = float(sys.argv[3])
sched_path = sys.argv[4]
out_path = sys.argv[5]
drain_timeout = float(sys.argv[6])

with open(sched_path, "r", encoding="utf-8") as f:
    flows = json.load(f)

results = []
lock = threading.Lock()
CHUNK = b"x" * 32768

def run_one(flow):
    size_b = int(flow["flow_size_bytes"])
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.settimeout(20.0)
    t0 = time.perf_counter()
    status = "ok"
    try:
        s.connect((recv_ip, port))
        s.sendall(struct.pack("!Q", size_b))
        rem = size_b
        while rem > 0:
            sent = s.send(CHUNK[: min(len(CHUNK), rem)])
            if sent <= 0:
                status = "short_write"
                break
            rem -= sent
        ack = s.recv(2)
        if ack != b"OK" and status == "ok":
            status = "no_ack"
    except Exception as exc:
        status = f"err:{type(exc).__name__}"
    finally:
        s.close()

    fct_ms = (time.perf_counter() - t0) * 1000.0
    rec = dict(flow)
    rec["fct_ms"] = round(fct_ms, 3)
    rec["status"] = status
    with lock:
        results.append(rec)

wait0 = start_at - time.time()
if wait0 > 0:
    time.sleep(wait0)

threads = []
for flow in flows:
    target_t = start_at + float(flow["arrival_offset_s"])
    dt = target_t - time.time()
    if dt > 0:
        time.sleep(dt)
    t = threading.Thread(target=run_one, args=(flow,), daemon=True)
    t.start()
    threads.append(t)

join_deadline = time.monotonic() + drain_timeout
for t in threads:
    rem = max(0.05, join_deadline - time.monotonic())
    t.join(timeout=rem)

with open(out_path, "w", encoding="utf-8") as f:
    json.dump(results, f)
"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as wf:
        wf.write(worker_script)
        worker_path = wf.name
    os.chmod(worker_path, 0o644)

    by_sender: list[list[dict]] = [[] for _ in senders]
    for item in schedule:
        by_sender[item["sender_idx"]].append(item)

    start_at = time.time() + max(0.5, 0.05 * len(senders))
    temp_files = [srv_path, worker_path, ready_path, stop_path]
    sender_procs = []

    for idx, sender in enumerate(senders):
        sched_path = f"/tmp/mixed_sched_{port}_{sender.name}.json"
        out_path = f"/tmp/mixed_out_{port}_{sender.name}.json"
        temp_files.extend([sched_path, out_path])
        with open(sched_path, "w", encoding="utf-8") as f:
            json.dump(by_sender[idx], f)
        proc = sender.popen(
            [
                "python3",
                worker_path,
                recv_ip,
                str(port),
                repr(start_at),
                sched_path,
                out_path,
                str(drain_timeout_s),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        sender_procs.append((sender.name, proc, out_path))

    records: list[dict] = []
    proc_timeout = warmup_s + duration_s + drain_timeout_s + 15.0

    for sender_name, proc, out_path in sender_procs:
        proc.communicate(timeout=proc_timeout)
        if os.path.exists(out_path):
            with open(out_path, "r", encoding="utf-8") as f:
                sender_recs = json.load(f)
            for rec in sender_recs:
                size_b = int(rec["flow_size_bytes"])
                # Ideal unloaded FCT: 1 RTT handshake + wire tx (w/ header overhead) + 1 RTT data/OK
                wire_tx_ms = (
                    (size_b * 8.0 / (float(bandwidth_mbps) * 1e6))
                    * 1000.0
                    * (1514.0 / 1448.0)
                )
                ideal_ms = 2.0 * float(base_rtt_ms) + wire_tx_ms
                slowdown = (rec["fct_ms"] / ideal_ms) if (rec["fct_ms"] > 0 and ideal_ms > 0) else -1.0
                records.append(
                    {
                        "flow_id": rec["flow_id"],
                        "arrival_offset_s": rec["arrival_offset_s"],
                        "is_warmup": rec["is_warmup"],
                        "sender": sender_name,
                        "flow_size_bytes": size_b,
                        "size_class": rec["size_class"],
                        "fct_ms": rec["fct_ms"],
                        "ideal_fct_ms": round(ideal_ms, 3),
                        "slowdown": round(slowdown, 3),
                        "status": rec["status"],
                    }
                )

    # Signal receiver sink to stop cleanly
    with open(stop_path, "w", encoding="utf-8") as f:
        f.write("stop")
    time.sleep(0.35)

    for p in temp_files:
        try:
            os.remove(p)
        except OSError:
            pass

    records.sort(key=lambda r: r["flow_id"])
    return records