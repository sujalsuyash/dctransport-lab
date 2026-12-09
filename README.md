# dctransport-lab

A reproducible **Mininet + Linux `tc`** testbed for benchmarking data-center TCP congestion control (**Reno**, **CUBIC**, **CUBIC+ECN**, and **DCTCP**) under synchronized **Incast** bursts and **mixed Web-Search (mice + elephants)** traffic across both single-switch and 2-tier **Layer-3 Leaf-Spine ECMP** topologies.

---

## Key Findings at a Glance

| Experiment | Setup | Headline Result |
| :--- | :--- | :--- |
| **Incast Stress** | 24 senders → 1 receiver, 64 KB replies, 60 KB buffer, $K=15$ KB | DCTCP cuts p99 FCT by **3.86×** vs. CUBIC (`233.7 ms` vs. `901.8 ms`), holds Jain's fairness at **0.91** (vs. `0.57` CUBIC, `0.28` CUBIC+ECN), and avoids the 200 ms `RTO_min` timeout gaps seen in Reno/CUBIC. |
| **Fan-in Scaling** | 8 → 32 senders, 64 KB replies, 60 KB buffer | DCTCP tracks near the wire minimum up to 16 senders (`0%` timeouts vs. `40%–43%` in Reno/CUBIC) and stays **2.67×** faster at p99 than CUBIC at 32 senders (`253.8 ms` vs. `678.1 ms`). |
| **ECN Threshold ($K$) Sweep** | 16 senders, $K \in \{4.5, 15, 30, 48\}$ KB in 60 KB buffer | DCTCP hits its sweet spot at **$K = 15$ KB** (25% of buffer: `0%` timeouts, `93.0 ms` barrier). At $K = 48$ KB (only 12 KB headroom), timeouts jump to `22.1%` and DCTCP regresses toward tail-drop CUBIC. |
| **`RTO_min` Timer Sweep** | 24 senders, `RTO_min` $\in \{200, 10, 5\}$ ms (`rto_min lock`) | Lowering `RTO_min` to `5 ms` cuts Reno/CUBIC barrier latency by **2.65×–3.24×** (`135–137 ms`, matching DCTCP's `139.1 ms`), but *increases* Reno/CUBIC drops by **+17%–22%** and leaves Jain's fairness at `0.64–0.65` vs. DCTCP's **0.93**. |
| **Mixed Web-Search Load** | 30% / 60% / 80% Poisson load, 300 KB buffer, $K=20$ KB | At 60%–80% load, DCTCP cuts mice p99 FCT by **5.75×–6.36×** vs. CUBIC (`52–66 ms` vs. `331–378 ms`) and p95 queue depth by **7.4×–7.8×** (`35–38 KB` vs. `274–283 KB`) with **0 drops**, while keeping elephant completion times within `3%–12%` of CUBIC. |
| **Linux `tc-red nodrop` Ablation** | 60% mixed load, before vs. after adding `nodrop` | Without `nodrop`, `tc red ... probability 1 ecn` early-drops non-ECT `SYN` packets from RFC 3168 `cubic_ecn`, inflating mice p99 by **44×** (`1,286 ms` → `29.3 ms`). With `nodrop`, `cubic_ecn` beats DCTCP on `50–100 KB` flows (`29.3 ms` vs. `52.1 ms` aggregate p99; true `0–20 KB` mice stay within `2.4 ms`) by starving elephants (**+30% to +35%** slower) while DCTCP starts with initial $\alpha = 1.0$. |
| **2-Tier Leaf-Spine ECMP** | 2 spines × 2 leafs, L3 5-tuple ECMP, multi-hop ECN, 60% load | Across 3 routed hops (`1.5 ms` base RTT), DCTCP holds mice p99 at `54.9 ms` (**2.27×** faster than CUBIC, **18.66×** faster than Reno) with `0` drops and **7.2×** lower queue occupancy (`38.0 KB` vs. `272.5 KB`), while avoiding `cubic_ecn`'s **+34.5%** elephant slowdown. |

> Full numerical tables, confidence intervals, sub-bucket analysis, and methodology notes live in **[`docs/results.md`](docs/results.md)**.

### Visual Highlights

**24-Sender Incast Collapse (FCT CDF & Active Queue)**
![Incast Stress CDF](docs/figures/incast_stress_cdf.png)

**Fan-in Scaling (8 to 32 Senders)**
![Fan-in Sweep](docs/figures/sweep_fanin.png)

**`RTO_min` Timer Sensitivity (200 ms vs. 10 ms vs. 5 ms)**
![RTO_min Sweep](docs/figures/sweep_rto_min.png)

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
   ├── src/topology/single_switch.py   (OVSBridge + HTB + pfifo / step-ECN RED + netem + rto_min)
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
```

### Repository Structure

```text
dctransport-lab/
├── experiments/                # Declarative YAML specs (single runs & parameter sweeps)
│   ├── incast_mvp.yaml
│   ├── incast_stress.yaml
│   ├── sweep_fanin.yaml
│   ├── sweep_ecn_k.yaml
│   ├── sweep_rto_min.yaml
│   ├── mixed_websearch.yaml
│   ├── sweep_mixed_load.yaml
│   └── leaf_spine_mixed.yaml
├── src/
│   ├── topology/               # single_switch.py, leaf_spine.py
│   ├── workloads/              # incast.py, mixed.py
│   ├── collectors/             # qdisc.py (queue depth, drops, ECN marks, host CPU %)
│   ├── orchestrator/           # runner.py
│   └── analysis/               # plot_results.py, plot_sweep.py, plot_mixed.py
├── docs/
│   ├── results.md              # Full experimental write-up, reconciliation & caveats
│   └── figures/                # Generated publication-ready plots
├── scripts/
│   └── sanity_check.py         # Environment & kernel TCP module verification
├── requirements.txt
└── README.md
```

---

## Quickstart

### Prerequisites (Ubuntu / Debian Linux)

```bash
sudo apt update
sudo apt install -y mininet openvswitch-switch iproute2 ethtool \
                    python3-yaml python3-pandas python3-matplotlib python3-numpy
```

*(Or install the Python analysis packages from `requirements.txt` after installing system `mininet`.)* Ensure the `tcp_dctcp` kernel module is available:

```bash
sudo modprobe tcp_dctcp
python3 scripts/sanity_check.py
```

### Run an Experiment & Generate Plots

All experiments run with `sudo` (required by Mininet and `tc`). Using `python3 -B` avoids creating root-owned `__pycache__` directories, and `runner.py` automatically restores file ownership of `results/` back to your user.

```bash
# 1. 24-sender Incast stress test (~2–3 min)
sudo PYTHONPATH=. python3 -B src/orchestrator/runner.py --spec experiments/incast_stress.yaml
python3 src/analysis/plot_results.py "$(ls -td results/incast_stress_* | head -n 1)"

# 2. Fan-in scaling sweep: 8, 16, 24, 32 senders (~6–8 min)
sudo PYTHONPATH=. python3 -B src/orchestrator/runner.py --spec experiments/sweep_fanin.yaml
python3 src/analysis/plot_sweep.py "$(ls -td results/sweep_fanin_* | head -n 1)"

# 3. ECN marking threshold K sweep (~4–5 min)
sudo PYTHONPATH=. python3 -B src/orchestrator/runner.py --spec experiments/sweep_ecn_k.yaml
python3 src/analysis/plot_sweep.py "$(ls -td results/sweep_ecn_k_* | head -n 1)"

# 4. TCP RTO_min sensitivity sweep: 200, 10, 5 ms (~5 min)
sudo PYTHONPATH=. python3 -B src/orchestrator/runner.py --spec experiments/sweep_rto_min.yaml
python3 src/analysis/plot_sweep.py "$(ls -td results/sweep_rto_min_* | head -n 1)"

# 5. Mixed Web-Search load sweep: 30%, 60%, 80% (~10–12 min)
sudo PYTHONPATH=. python3 -B src/orchestrator/runner.py --spec experiments/sweep_mixed_load.yaml
python3 src/analysis/plot_mixed.py "$(ls -td results/sweep_mixed_load_* | head -n 1)"

# 6. 2-tier Layer-3 Leaf-Spine ECMP mixed workload (~4 min)
sudo PYTHONPATH=. python3 -B src/orchestrator/runner.py --spec experiments/leaf_spine_mixed.yaml
python3 src/analysis/plot_mixed.py "$(ls -td results/leaf_spine_mixed_* | head -n 1)"
```

---

## Experimental Hygiene

* **No NIC offload distortion:** `tso`, `gso`, and `gro` are disabled on every host and router interface so `tc` queues operate on true MTU-sized packets rather than 64 KB super-frames.
* **Uniform base RTT across qdiscs:** Propagation delay (`netem`) is applied exclusively on host egress interfaces rather than nested beneath `pfifo`/`red`, ensuring identical base RTT across tail-drop and ECN regimes.
* **Verified timer enforcement:** `RTO_min` sweeps set both `net.ipv4.tcp_rto_min_us` and a locked kernel route metric (`rto_min lock`), verifying the active route table so low timers cannot silently fall back to `200 ms`.
* **Warm-up exclusion & deterministic traces:** Warm-up rounds (Incast) and warm-up windows (first 3 s of Poisson arrivals) are tagged and excluded from summary statistics, while seeded flow traces keep traffic identical across protocols.
* **CPU headroom verification:** Every repetition logs host CPU usage from `/proc/stat` (all reported runs stayed between `3.8%` and `24.6%` CPU, avoiding emulator starvation).

## Limitations

Single-host Mininet emulation shares one Linux kernel and scales links to `100 Mbps` (`1.0–1.5 ms` RTT), so fixed parameters (`IW10`, default `200 ms` `RTO_min`), static per-port software `tc-red` queues, host-aggregated multi-hop delay, and many-to-one traffic differ from hardware ASIC data-center fabrics. See **[Section 7 of `docs/results.md`](docs/results.md#7-limitations--emulation-caveats)** for the full list of emulation caveats.

## Testbed Environment

* **OS / Kernel:** Ubuntu 26.04.1 LTS (`7.0.0-44-generic`)
* **CPU:** Intel Core Ultra 5 225H
* **Python:** 3.14.4