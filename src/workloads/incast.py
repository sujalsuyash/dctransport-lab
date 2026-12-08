#!/usr/bin/env python3
"""Synchronized multi-sender TCP incast workload generator and FCT timer."""

import json
import os
import subprocess
import tempfile
import time


def run_incast_workload(
    senders: list,
    receiver,
    flow_size_kb: int,
    rounds: int,
    warmup_rounds: int = 0,
    seed: int = 42,
    base_port: int = 6000,
) -> list[dict]:
    """Run `warmup_rounds + rounds` synchronized incast bursts from all `senders` to `receiver`.

    Returns a list of per-flow timing records:
      {round, is_warmup, sender, flow_size_bytes, fct_ms, round_max_fct_ms, status}
    """
    _ = seed  # Reserved for deterministic jitter/ordering in later phases
    flow_bytes = int(flow_size_kb) * 1024
    recv_ip = receiver.IP()
    total_rounds = int(warmup_rounds) + int(rounds)
    barrier_lead_s = max(0.4, 0.05 * len(senders))
    records: list[dict] = []

    for r in range(1, total_rounds + 1):
        port = base_port + r
        is_warmup = r <= int(warmup_rounds)
        ready_path = f"/tmp/incast_srv_{port}.ready"
        if os.path.exists(ready_path):
            os.remove(ready_path)

        server_script = f"""
import pathlib, socket, threading

host = "0.0.0.0"
port = {port}
target_bytes = {flow_bytes}
expected = {len(senders)}

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind((host, port))
srv.listen(expected + 16)
srv.settimeout(15.0)
pathlib.Path("{ready_path}").write_text("ready")

def handle_conn(conn):
    remaining = target_bytes
    try:
        while remaining > 0:
            data = conn.recv(min(65536, remaining))
            if not data:
                break
            remaining -= len(data)
        conn.sendall(b"OK")
    finally:
        conn.close()

threads = []
for _ in range(expected):
    try:
        conn, _ = srv.accept()
    except socket.timeout:
        break
    t = threading.Thread(target=handle_conn, args=(conn,), daemon=True)
    t.start()
    threads.append(t)

for t in threads:
    t.join(timeout=15.0)
srv.close()
"""
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
            tf.write(server_script)
            srv_path = tf.name

        os.chmod(srv_path, 0o644)
        receiver.cmd(f"python3 {srv_path} >/tmp/incast_srv_{r}.log 2>&1 &")

        # Wait until receiver socket is actively listening
        deadline = time.monotonic() + 3.0
        while not os.path.exists(ready_path) and time.monotonic() < deadline:
            time.sleep(0.01)

        # Shared wall-clock start timestamp so all senders fire together
        start_at = time.time() + barrier_lead_s

        client_script = f"""
import json, socket, time

wait_s = {start_at!r} - time.time()
if wait_s > 0:
    time.sleep(wait_s)

s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(15.0)
t0 = time.perf_counter()
status = "ok"
try:
    s.connect(("{recv_ip}", {port}))
    chunk = b"x" * 32768
    remaining = {flow_bytes}
    while remaining > 0:
        sent = s.send(chunk[: min(len(chunk), remaining)])
        if sent <= 0:
            status = "short_write"
            break
        remaining -= sent
    ack = s.recv(2)
    if ack != b"OK" and status == "ok":
        status = "no_ack"
except Exception as exc:
    status = f"err:{{type(exc).__name__}}"
finally:
    s.close()

fct_ms = (time.perf_counter() - t0) * 1000.0
print(json.dumps({{"fct_ms": fct_ms, "status": status}}))
"""
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as cf:
            cf.write(client_script)
            cli_path = cf.name

        os.chmod(cli_path, 0o644)
        sender_procs = []
        for sender in senders:
            proc = sender.popen(
                ["python3", cli_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            sender_procs.append((sender.name, proc))

        round_records = []
        for sender_name, proc in sender_procs:
            out, err = proc.communicate(timeout=20)
            try:
                parsed = json.loads(out.strip().splitlines()[-1])
                fct_ms = float(parsed["fct_ms"])
                status = parsed["status"]
            except Exception:
                fct_ms = -1.0
                status = f"parse_err:{err.strip()[:80]}"

            round_records.append(
                {
                    "round": r,
                    "is_warmup": is_warmup,
                    "sender": sender_name,
                    "flow_size_bytes": flow_bytes,
                    "fct_ms": round(fct_ms, 3),
                    "status": status,
                }
            )

        valid_fcts = [rec["fct_ms"] for rec in round_records if rec["fct_ms"] >= 0]
        round_max = max(valid_fcts) if valid_fcts else -1.0
        for rec in round_records:
            rec["round_max_fct_ms"] = round(round_max, 3)

        records.extend(round_records)

        for p in (srv_path, cli_path, ready_path):
            try:
                os.remove(p)
            except OSError:
                pass

        time.sleep(0.15)

    return records