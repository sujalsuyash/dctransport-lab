cat << 'EOF' > README.md
# dctransport-lab

A reproducible **Mininet + Linux `tc`** testbed for benchmarking data-center TCP congestion control (**Reno**, **CUBIC**, **CUBIC+ECN**, and **DCTCP**) under synchronized **Incast** bursts and **mixed Web-Search (mice + elephants)** traffic across both single-switch and 2-tier **Layer-3 Leaf-Spine ECMP** topologies.

---

## Key Findings at a Glance

| Experiment | Setup | Headline Result |
| :--- | :--- | :--- |
| **Incast Stress** | 24 senders → 1 receiver, 64 KB replies, 60 KB buffer, $K=15$ KB | DCTCP cuts p99 FCT by **3.86×** vs. CUBIC (`233.7 ms` vs. `901.8 ms`), holds Jain's fairness at **0.91** (vs. `0.57` CUBIC, `0.28` CUBIC+ECN), and avoids the 200 ms `RTO_min` timeout gaps seen in Reno/CUBIC. |
| **Fan-in Scaling** | 8 → 32 senders, 64 KB replies, 60 KB buffer | DCTCP tracks near the wire minimum up to 16 senders (`0%` timeouts vs. `40%–43%` in Reno/CUBIC) and stays **2.67×** faster at p99 than CUBIC at 32 senders (`253.8 ms` vs. `678.1 ms`). |
| **ECN Threshold ($K$) Sweep** | 16 senders, $K \in \{4.5, 15, 30, 48\}$ KB in 60 KB buffer | DCTCP hits its sweet spot at **$K = 15$ KB** (25% of buffer: `0%` timeouts, `93.0 ms` barrier). At $K = 48$ KB (only 12 KB headroom), timeouts jump to `22.1%` and DCTCP regresses toward tail-drop CUBIC. |
| **Mixed Web-Search Load** | 30% / 60% / 80% Poisson load, 300 KB buffer, $K=20$ KB | At 60%–80% load, DCTCP cuts mice p99 FCT by **5.75×–6.36×** vs. CUBIC (`52–66 ms` vs. `331–378 ms`) and p95 queue depth by **7.4×–7.8×** (`35–38 KB` vs. `274–283 KB`) with **0 drops**, while keeping elephant completion times within `3%–12%` of CUBIC. |
| **Linux `tc-red nodrop` Ablation** | 60% mixed load, before vs. after adding `nodrop` | Without `nodrop`, `tc red ... probability 1 ecn` early-drops non-ECT `SYN` packets from RFC 3168 `cubic_ecn`, inflating mice p99 by **44×** (`1,286 ms` → `29.3 ms`). With `nodrop`, `cubic_ecn` matches mice latency but slows elephants by **+30% to +35%** due to sharp multiplicative cuts. |
| **2-Tier Leaf-Spine ECMP** | 2 spines × 2 leafs, L3 5-tuple ECMP, multi-hop ECN, 60% load | Across 3 routed hops (`1.5 ms` base RTT), DCTCP holds mice p99 at `54.9 ms` (**2.27×** faster than CUBIC, **18.66×** faster than Reno) with `0` drops and **7.2×** lower queue occupancy (`38.0 KB` vs. `272.5 KB`), while avoiding `cubic_ecn`'s **+34.5%** elephant slowdown. |

> Full numerical tables, confidence intervals, and deeper analysis live in **[`docs/results.md`](docs/results.md)**.

### Visual Highlights

**24-Sender Incast Collapse (FCT CDF & Active Queue)**
![Incast Stress CDF](docs/figures/incast_stress_cdf.png)

**Fan-in Scaling (8 to 32 Senders)**
![Fan-in Sweep](docs/figures/sweep_fanin.png)

**Mixed Web-Search Workload (30% / 60% / 80% Load)**
![Mixed Load Sweep](docs/figures/sweep_mixed_load.png)

**2-Tier Leaf-Spine ECMP (60% Mixed Load, Multi-Hop ECN)**
![Leaf-Spine Mixed Results](docs/figures/leaf_spine_mixed.png)

---

## How It Works

Every experiment is defined declaratively in a YAML file under `experiments/` and executed by a single orchestrator:

```text
experiments/*.yaml
        │
        ▼
src/orchestrator/runner.py
   ├── src/topology/single_switch.py   (OVSBridge + HTB + pfifo / step-ECN RED + netem)
   ├── src/topology/leaf_spine.py      (Linux L3 routers + 5-tuple ECMP + multi-hop ECN)
   ├── src/workloads/incast.py         (Wall-clock barrier synchronized many-to-one bursts)
   ├── src/workloads/mixed.py          (Seeded Poisson arrivals, heavy-tailed Web-Search CDF)
   └── src/collectors/qdisc.py         (10 ms tc -s queue sampler + /proc/stat CPU monitor)
        │
        ▼
results/<experiment>_<timestamp>/      (flows.csv, qdisc_summary.csv, queue_timeseries.csv, metadata.json)
        │
        ▼
src/analysis/plot_{results,sweep,mixed}.py  →  summary CSVs (95% Student-t CIs) + PNG figures