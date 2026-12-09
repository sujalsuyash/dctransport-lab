# Experimental Results & Analysis

All experiments ran on Ubuntu 26.04.1 LTS (`7.0.0-44-generic`, Intel Core Ultra 5 225H, Python 3.14.4) with NIC offloads (`tso`, `gso`, `gro`) disabled on every host and router interface, identical seeded workloads across protocols, warm-up exclusion, and 10 ms switch queue polling via `tc -s`. Host CPU utilization stayed between `3.8%` and `24.6%` across all runs, indicating that host scheduling did not bottleneck the emulator.

---

## 1. 24-Sender Incast Stress Test (`experiments/incast_stress.yaml`)

**Setup:** 24 senders transmit synchronized 64 KB RPC replies into a 100 Mbps bottleneck (`1 ms` base RTT, `60 KB` switch buffer, `15 KB` ECN threshold $K$, Linux default `RTO_min = 200 ms`, 3 repetitions × 6 measured rounds = `432` measured flows per protocol, excluding 1 warm-up round per repetition). Theoretical wire minimum is `~131.6 ms` including Ethernet/IP/TCP headers.

| Protocol | p50 FCT | p95 FCT | p99 FCT | Mean Barrier | Flows $>220$ ms | Jain's Fairness | Active Q (med / p95) | Drops / rep |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Reno** (`pfifo`) | 101.6 ms | 299.9 ms | 308.1 ms | 335.8 ms | 207 / 432 (47.9%) | 0.575 | 45.8 / 58.6 KB | 2,184.3 |
| **CUBIC** (`pfifo`) | 227.1 ms | 293.1 ms | 901.8 ms | 388.2 ms | 219 / 432 (50.7%) | 0.567 | 51.7 / 59.1 KB | 2,328.3 |
| **CUBIC+ECN** (`red`) | 465.7 ms | 858.5 ms | 880.5 ms | 785.7 ms | 360 / 432 (83.3%) | 0.283 | 11.8 / 46.3 KB | 2,151.0 |
| **DCTCP** (`red`) | **126.0 ms** | **139.0 ms** | **233.7 ms** | **173.4 ms** | **10 / 432 (2.3%)** | **0.913** | 42.9 / 57.2 KB | **1,860.3** |

* **Timeout mitigation:** 422 of 432 DCTCP flows (97.7%) completed under `150 ms` near the `131.6 ms` wire limit. Every measured round under Reno and CUBIC experienced `200 ms` `RTO_min` stalls, visible in the queue trace as double spikes separated by idle link gaps.
* **Initial-window burst floor:** With Linux's `IW10` ($\approx 14.3$ KB/sender), 24 simultaneous senders inject `342.2 KB` (`5.7×` the `60 KB` buffer) on RTT 1 before any ECN feedback can return. Every protocol drops packets on RTT 1; DCTCP outperforms Reno and CUBIC because proportional window reduction prevents follow-on timeout spirals.
* **Why `cubic_ecn` degraded:** Pairing RFC 3168 CUBIC with a sharp step-function ECN threshold ($K = 15$ KB) triggers repeated multiplicative window cuts, leaving too few packets in flight for Fast Retransmit and producing a multi-step `~200 ms` RTO staircase. *(This pre-`nodrop` run also early-dropped non-ECT control packets at $K$; see Section 5.1.)*

![Incast Stress CDF](figures/incast_stress_cdf.png)
![Incast Queue Timeseries](figures/incast_stress_queue.png)

---

## 2. Fan-in Scaling Sweep (`experiments/sweep_fanin.yaml`)

**Setup:** Swept $N \in \{8, 16, 24, 32\}$ senders transmitting 64 KB replies into a `60 KB` buffer ($K = 15$ KB, 3 repetitions × 5 measured rounds per point).

| Fan-in ($N$) | Wire Min | DCTCP p99 / Barrier | CUBIC p99 / Barrier | Reno p99 / Barrier | CUBIC+ECN p99 / Barrier | DCTCP Fairness |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **8** | 43.9 ms | **48.8** / **47.6 ms** | 233.5 / 191.9 ms | 230.3 / 179.6 ms | 247.1 / 243.9 ms | 0.951 |
| **16** | 87.7 ms | **93.1** / **91.8 ms** | 266.2 / 254.8 ms | 268.6 / 251.3 ms | 659.2 / 480.1 ms | 0.953 |
| **24** | 131.6 ms | **231.4** / **158.5 ms** | 295.8 / 278.4 ms | 292.7 / 293.9 ms | 1,069.2 / 868.7 ms | 0.924 |
| **32** | 175.4 ms | **253.8** / **238.3 ms** | 678.1 / 362.2 ms | 519.9 / 435.0 ms | 1,515.7 / 1,362.2 ms | 0.906 |

* **Near-wire scaling up to $N = 16$:** DCTCP recorded `0.0%` timeouts at 8 and 16 senders, compared to `40.4%–42.5%` for Reno and CUBIC at $N = 16$.
* **High fan-in resilience ($N = 32$):** Even when the RTT 1 `IW10` burst (`456.2 KB`) reached `7.6×` the switch buffer, DCTCP maintained `0.906` Jain's fairness (vs. `0.506–0.516` for Reno/CUBIC and `0.235` for `cubic_ecn`) and a **2.67×** p99 speedup over CUBIC (`253.8 ms` vs. `678.1 ms`).

![Fan-in Scaling Sweep](figures/sweep_fanin.png)

---

## 3. ECN Marking Threshold ($K$) Sweep (`experiments/sweep_ecn_k.yaml`)

**Setup:** 16 senders, 64 KB replies, `60 KB` buffer (`87.7 ms` wire minimum), sweeping $K \in \{4.5, 15, 30, 48\}$ KB across 3 repetitions × 5 measured rounds (`240` measured flows per point).

| Threshold $K$ (Headroom) | DCTCP p99 / Barrier | DCTCP $>200$ ms | DCTCP Fairness | CUBIC+ECN p99 / Barrier | CUBIC (`pfifo`) p99 / Barrier |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **4.5 KB** (55.5 KB left) | 94.0 / 102.5 ms | 1 / 240 (0.4%) | 0.959 | 855.8 / 758.7 ms | 267.5 / 304.2 ms |
| **15 KB** (45.0 KB left) | **94.6** / **93.0 ms** | **0 / 240 (0.0%)** | **0.946** | 579.5 / 480.9 ms | 259.0 / 250.7 ms |
| **30 KB** (30.0 KB left) | 93.2 / 100.9 ms | 1 / 240 (0.4%) | 0.864 | 655.4 / 577.4 ms | 266.9 / 254.2 ms |
| **48 KB** (12.0 KB left) | 252.7 / 229.7 ms | 53 / 240 (22.1%) | 0.746 | 470.1 / 368.1 ms | 265.1 / 248.8 ms |

* **DCTCP sweet spot:** **$K = 15$ KB** (25% of the `60 KB` buffer) produced `0` timeouts and locked barrier latency at `93.0 ± 1.2 ms` (within ~6% of the `87.7 ms` wire minimum).
* **Headroom exhaustion:** At $K = 48$ KB (only 12 KB remaining before tail-drop), ECN marks fell by more than half (`5,196` at 4.5 KB → `2,191` at 48 KB), drops climbed (`825` → `976`), and DCTCP timeouts jumped to `22.1%`, converging toward tail-drop CUBIC (`252.7 ms` vs. `265.1 ms` p99).
* **Opposite slope for `cubic_ecn`:** Raising $K$ from `4.5 KB` to `48 KB` reduced ECN marking frequency and aggressive window cuts, cutting `cubic_ecn` barrier latency from `758.7 ms` down to `368.1 ms`, though it still trailed tail-drop CUBIC across the sweep.

![ECN Threshold Sweep](figures/sweep_ecn_k.png)

---

## 4. `RTO_min` Timer Sensitivity Sweep (`experiments/sweep_rto_min.yaml`)

**Motivation:** Under Linux's default `200 ms` WAN `RTO_min`, Incast losses incur huge idle gaps. Following Vasudevan et al. (SIGCOMM 2009), we swept `RTO_min` across `{200, 10, 5} ms` (enforced via `tcp_rto_min_us` and locked kernel route metrics `rto_min lock`) on 24-sender Incast (`60 KB` buffer, $K = 15$ KB, 3 repetitions × 5 measured rounds = `360` flows/point, `131.6 ms` wire min) to isolate **timer tuning** from **congestion control**.

| `RTO_min` | Protocol | p99 FCT | Mean Barrier ($\pm$ 95% CI) | Flows $>200$ ms | Jain's Fairness | Drops / rep |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **200 ms** | Reno | 819.9 ms | 438.4 $\pm$ 455.2 ms | 177 / 360 (49.2%) | 0.559 | 1,843.3 |
| | CUBIC | 370.2 ms | 363.8 $\pm$ 310.4 ms | 176 / 360 (48.9%) | 0.571 | 2,001.3 |
| | **DCTCP** | **235.2 ms** | **160.7 $\pm$ 46.0 ms** | **6 / 360 (1.7%)** | **0.932** | **1,605.7** |
| **10 ms** | Reno | 139.0 ms | 138.5 $\pm$ 7.2 ms | 0 / 360 (0.0%) | 0.640 | 2,201.0 |
| | CUBIC | 141.5 ms | 196.6 $\pm$ 245.9 ms* | 1 / 360 (0.3%) | 0.664 | 2,284.7 |
| | **DCTCP** | **140.7 ms** | **139.3 $\pm$ 1.4 ms** | **0 / 360 (0.0%)** | **0.909** | **1,601.0** |
| **5 ms** | Reno | 135.6 ms | 135.4 $\pm$ 1.0 ms | 0 / 360 (0.0%) | 0.644 | 2,243.3 |
| | CUBIC | 137.5 ms | 137.1 $\pm$ 2.1 ms | 0 / 360 (0.0%) | 0.654 | 2,349.0 |
| | **DCTCP** | **139.7 ms** | **139.1 $\pm$ 0.8 ms** | **0 / 360 (0.0%)** | **0.927** | **1,601.3** |

*\*CUBIC at `10 ms` experienced one `1,010.9 ms` `SYN` RTO outlier across 15 rounds; the other 14 rounds completed in `134.9–147.9 ms`.*

* **Low `RTO_min` eliminates isolated Incast barrier collapse:** At `5 ms`, Reno (`135.4 ms`) and CUBIC (`137.1 ms`) improve by **3.24×** and **2.65×** in barrier latency and match DCTCP (`139.1 ms`) near the `131.6 ms` wire limit. DCTCP also clears its rare RTT-1 timeout tail (`235.2 ms` → `139.7 ms`).
* **Timer tuning does not solve congestion or fairness:** Dropping `RTO_min` from `200 ms` to `5 ms` *increased* switch drops by **+21.7%** for Reno (`1,843 → 2,243`) and **+17.4%** for CUBIC (`2,001 → 2,349`) due to faster retransmissions into a saturated buffer, whereas DCTCP held flat at `1,601` drops (**28.6%–31.8% fewer drops**). Per-round Jain's fairness remained `0.64–0.65` for Reno/CUBIC (`4.1×` p90/p10 FCT spread: `32 ms` vs. `133 ms`) compared to **`0.927`** for DCTCP (`1.31×` spread: `104 ms` vs. `136 ms`).
* **Complementary roles:** Low `RTO_min` handles pure Incast recovery when RTT-1 bursts exceed buffer capacity, while ECN/DCTCP is still required to prevent standing queues and mice tail latency in mixed workloads (Sections 5 and 6).

![RTO_min Sweep](figures/sweep_rto_min.png)

---

## 5. Mixed Web-Search Workload & Linux `tc-red nodrop` Ablation

**Setup:** 8 senders generating seeded Poisson flow arrivals drawn from a heavy-tailed Web-Search empirical CDF (`78%` small flows $\le 100$ KB carrying `12.9%` of bytes; `4%` large elephants $1\text{–}4$ MB carrying `48.2%` of bytes; analytical mean size `167.1 KB`), `300 KB` switch buffer (`~24 ms` max queueing delay at 100 Mbps), $K = 20$ KB, 3 s warm-up + 15 s measured window × 3 repetitions.

### 5.1 Linux `tc-red nodrop` Ablation (60% Target Load)

Without `nodrop`, Linux's `tc red ... probability 1 ecn` early-drops non-ECT packets whenever the queue exceeds $K$. Because Linux `tcp_dctcp` sets `TCP_CONG_NEEDS_ECN` (marking control packets including `SYN` as ECT) while RFC 3168 `cubic` (`tcp_ecn=1`) sends non-ECT `SYN` packets, `tc red` repeatedly early-dropped `cubic_ecn` `SYN`s—stalling `156 / 1,555` small flows on Linux's `1 s` `SYN` RTO:

| `cubic_ecn` @ 60% Load | Small p50 | Small p99 | Small p99 Slowdown | Drops / rep |
| :--- | ---: | ---: | ---: | ---: |
| Without `nodrop` (`mixed_websearch`) | 6.1 ms | 1,286.1 ms | 428.0× | 1,016.0 |
| **With `nodrop`** (`sweep_mixed_load`) | **6.0 ms** | **29.3 ms** (**44.0× lower**) | **4.25×** | **0.0** |

Adding `nodrop` ensures non-ECT packets are only dropped on actual buffer overflow (`limit`), making the comparison between `cubic_ecn` and `dctcp` reflect congestion-control behavior rather than `SYN` drops.

![Mixed Pre-nodrop Ablation](figures/mixed_pre_nodrop.png)

### 5.2 Offered Load Sweep: 30% / 60% / 80% (`experiments/sweep_mixed_load.yaml`, with `nodrop`)

| Target Load (Realized) | Protocol | Small p50 | Small p99 | Small p99 Slowdown | Large Mean | p95 Active Q | Drops / rep |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **30%** (`27.1 Mbps`) | Reno | 5.5 ms | 305.5 ms | 75.7× | 195.1 ms | 283.6 KB | 2,523.7 |
| | CUBIC | 5.5 ms | 61.0 ms | 10.5× | 209.9 ms | 200.3 KB | 76.3 |
| | CUBIC+ECN | 5.0 ms | 19.3 ms | 3.0× | 253.0 ms | 26.8 KB | 0.0 |
| | **DCTCP** | 5.3 ms | **33.4 ms** | **4.3×** | **212.9 ms** | **32.7 KB** | **0.0** |
| **60%** (`56.5 Mbps`) | Reno | 10.5 ms | 1,050.8 ms | 194.2× | 284.0 ms | 285.4 KB | 6,390.0 |
| | CUBIC | 10.4 ms | 331.2 ms | 68.8× | 332.0 ms | 273.9 KB | 769.0 |
| | CUBIC+ECN | 6.0 ms | 29.3 ms | 4.3× | 455.7 ms | 31.5 KB | 0.0 |
| | **DCTCP** | 6.6 ms | **52.1 ms** | **6.2×** | **341.1 ms** | **35.2 KB** | **0.0** |
| **80%** (`78.4 Mbps`) | Reno | 35.5 ms | 1,062.1 ms | 250.4× | 591.6 ms | 285.7 KB | 8,447.3 |
| | CUBIC | 33.1 ms | 378.5 ms | 133.9× | 580.4 ms | 282.5 KB | 2,597.7 |
| | CUBIC+ECN | 7.2 ms | 59.0 ms | 6.6× | 839.0 ms | 39.0 KB | 0.0 |
| | **DCTCP** | 8.6 ms | **65.8 ms** | **7.6×** | **647.2 ms** | **38.2 KB** | **0.0** |

* **Bufferbloat reduction:** At 60%–80% load, Reno and CUBIC fill the switch buffer to `274–286 KB` p95, stalling mice behind ~23 ms of standing queue and thousands of drops. DCTCP holds p95 standing queue at `35–38 KB` (**7.4×–7.8× smaller** than CUBIC), cutting mice p99 FCT by **5.75×–6.36×** vs. CUBIC and **16.1×–20.2×** vs. Reno with **0** drops.

![Mixed Load Sweep](figures/sweep_mixed_load.png)

### 5.3 Reconciling `cubic_ecn` (`29.3 ms`) vs. `dctcp` (`52.1 ms`) Small-Flow p99

After adding `nodrop`, `cubic_ecn` beats `dctcp` on aggregate small-flow ($\le 100\text{ KB}$) p99 in both topologies (`29.3 ms` vs. `52.1 ms` single-switch; `28.3 ms` vs. `54.9 ms` leaf-spine). Sub-bucketing small flows from `leaf_spine_mixed` (60% load) reveals where the gap sits:

| Small-Flow Sub-Bucket (`leaf_spine_mixed`, 60% load) | Flows | `cubic_ecn` p50 / p95 / p99 | `dctcp` p50 / p95 / p99 |
| :--- | ---: | ---: | ---: |
| **0–20 KB** (true 1–2 RTT mice) | 849 | 5.4 / 10.1 / **12.3 ms** | 5.6 / 11.9 / **14.7 ms** |
| **20–50 KB** | 408 | 8.7 / 16.6 / **22.7 ms** | 9.4 / 23.3 / **33.7 ms** |
| **50–100 KB** | 298 | 13.7 / 28.3 / **47.3 ms** | 15.3 / 55.7 / **74.3 ms** |

True `0–20 KB` mice finish within `2.4 ms` of each other at p99; all 10 of DCTCP's slowest "small" flows were `68–98 KB`. Two mechanisms explain the `50–100 KB` divergence:
1. **Elephant under-utilization funds `cubic_ecn`'s mice headroom:** Cutting `cwnd` by 30% on a single ECN mark causes `cubic_ecn` elephants to repeatedly under-utilize the bottleneck (lower queue occupancy: `27.0%` active time and `10.4 KB` median active depth vs. `32.7%` and `16.3 KB` under DCTCP on leaf-spine). Newly arriving `50–100 KB` flows claim that unused link capacity—paid for directly by a **+33.6% to +34.5% slowdown on large elephants** (`455.7 ms` vs. `341.1 ms` single-switch; `468.7 ms` vs. `348.4 ms` leaf-spine).
2. **Linux `tcp_dctcp` initializes $\alpha = 1.0$ (`dctcp_alpha_on_init = 1024`):** Before DCTCP's EWMA ($g = 1/16$) decays $\alpha$ over several RTTs, a newly started flow hitting an ECN mark cuts `cwnd` by $\alpha / 2 = 50\%$—steeper than CUBIC's 30% cut. Flows under `20 KB` largely finish inside `IW10` ($\approx 14.3$ KB) before this applies, whereas `50–100 KB` flows sit directly in the 4–10 RTT window where full-rate competing elephants and initial $\alpha = 1.0$ backoff compound (consistent with DCTCP logging `1.7×–2.0×` more ECN marks than `cubic_ecn`).

---

## 6. Multi-Hop 2-Tier Leaf-Spine ECMP (`experiments/leaf_spine_mixed.yaml`)

**Setup:** 2 spines × 2 leafs (`LinuxRouter` network namespaces with `fib_multipath_hash_policy=1` L4 5-tuple ECMP), `200 Mbps` bisection fabric (`2 × 100 Mbps`), `100 Mbps` host links, uniform `1.5 ms` base RTT (`0.75 ms` host-egress one-way propagation delay across 3 routed hops), `300 KB` buffers, multi-hop ECN ($K = 20$ KB, `nodrop`) on every fabric and downlink port, and 60% mixed Web-Search load (`2,000` measured flows per protocol across 3 repetitions).

| Protocol | Min FCT (Slowdown) | Small p50 | Small p99 | Small p99 Slowdown | Large Mean (Goodput) | p95 Active Q | Drops / rep | Marks / rep |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Reno** (`pfifo`) | 3.82 ms (1.04×) | 11.0 ms | 1,023.9 ms | 143.8× | 329.3 ms (63.5 Mbps) | 288.2 KB | 1,608.0 | 0.0 |
| **CUBIC** (`pfifo`) | 3.82 ms (1.04×) | 10.7 ms | 124.8 ms | 20.4× | 320.8 ms (59.3 Mbps) | 272.5 KB | 469.3 | 0.0 |
| **CUBIC+ECN** (`red`) | 3.78 ms (1.04×) | 7.2 ms | 28.3 ms | 3.4× | 468.7 ms (41.5 Mbps) | 31.9 KB | 0.0 | 8,773.3 |
| **DCTCP** (`red`) | 3.81 ms (1.03×) | **7.9 ms** | **54.9 ms** | **5.9×** | **348.4 ms (54.4 Mbps)** | **38.0 KB** | **0.0** | **17,607.3** |

* **Base RTT parity across qdiscs:** Placing propagation delay exclusively on host egress interfaces avoided a Linux `tc` pitfall where nesting `netem` beneath classless `pfifo` fails while succeeding beneath classful `red`. All four protocols started from an identical `~3.8 ms` minimum FCT (`1.03×–1.04×` slowdown).
* **Multi-hop bufferbloat control:** Across 3 routed hops, DCTCP held mice p99 at `54.9 ms` (**2.27×** faster than CUBIC, **18.66×** faster than Reno) with `0` bottleneck drops and a **7.18×** smaller p95 queue (`38.0 KB` vs. `272.5 KB`).
* **Consistent elephant trade-off:** `cubic_ecn` slowed large flows by **+34.5%** vs. DCTCP (`468.7 ms` vs. `348.4 ms`; `41.5` vs. `54.4 Mbps` goodput) and **+46.1%** vs. CUBIC, while DCTCP stayed within **+8.6%** of CUBIC.

![Leaf-Spine Mixed Results](figures/leaf_spine_mixed.png)

---

## 7. Limitations & Emulation Caveats

Mininet runs real Linux kernel TCP stacks, which makes it effective for studying protocol dynamics and `tc` interactions, but single-host software emulation differs from production hardware data centers in five important ways:

* **Shared kernel, CPU scheduling, and timer granularity:** All host and router network namespaces share one Linux kernel, softirq scheduler, and clock tick. Although aggregate host CPU stayed between `3.8%` and `24.6%` across all runs, virtualized interrupt coalescing, `htb` token-bucket burstiness, and 10 ms `tc -s` polling intervals cannot reproduce hardware-switch microsecond pacing or telemetry.
* **Link-rate scaling vs. fixed kernel parameters:** Links are scaled to `100 Mbps` with `1.0–1.5 ms` base RTT to avoid single-host CPU saturation, with switch buffers and ECN thresholds scaled proportionally to BDP. However, fixed TCP parameters do not scale down proportionally: Linux's default `RTO_min = 200 ms` is `200×` a `1 ms` emulated RTT rather than the `4,000–20,000×` ratio seen in a `10–50 μs` production fabric, and `IW10` ($\approx 14.3$ KB) occupies a much larger fraction of a `60 KB` emulated buffer than of a multi-megabyte shared ASIC buffer.
* **Software `tc-red` vs. hardware switch ECN/MMU:** Production data-center switches mark ECN based on instantaneous egress queue length over dynamically shared multi-port MMU buffer pools. Linux `tc red` approximates step-function marking on a static per-port byte limit (`min == max - 1`, `probability 1 ecn nodrop`), requiring `nodrop` to avoid early-dropping non-ECT `SYN` packets from RFC 3168 stacks.
* **Host-egress delay aggregation in `leaf_spine.py`:** Because nesting `netem` beneath classless `pfifo` fails in Linux `tc` while succeeding beneath classful `red`, `leaf_spine.py` applies the full 3-hop one-way propagation delay (`0.75 ms`) on host egress interfaces. This guarantees uniform `1.5 ms` base RTT across all four protocols, at the modeling trade-off that intermediate fabric hops carry zero individual propagation delay.
* **Traffic matrix & sample size:** Even in the 2-tier Leaf-Spine run, traffic is many-to-one (`h1..h8 -> h_recv`) rather than all-to-all rack traffic with competing cross-flows on spine links, so spine ECMP hash collisions are not stressed. Additionally, `repetitions = 3` ($df = 2$, Student-$t_{0.975} = 4.30$) yields wide symmetric 95% confidence intervals on tail p99 metrics whenever a single repetition experiences a 1 s timeout; increasing `repetitions` to `5–7` tightens these intervals linearly with runtime.