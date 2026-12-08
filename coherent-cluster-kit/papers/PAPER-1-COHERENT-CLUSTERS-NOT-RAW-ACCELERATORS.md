# Coherent Clusters, Not Raw Accelerators: Measuring Fabric-Qualified Goodput and Cost per Useful Accelerator-Hour

**DIMAGGI AI Technical Paper #1 (Draft for Review & Publication Approval)**  
**Date:** 2026-12-08 | **Evidence Classes:** `VERIFIED` (code & tests), `EXTERNAL` (dated public benchmarks), `SIMULATED` (analytical curves & dry-run fixtures), `PROPOSED` (reference architecture).

---

## Abstract

AI infrastructure buyers routinely price and procure accelerators by raw GPU or TPU count. Yet an accelerator contributes useful capacity only inside a coherent fabric spanning three coupled domains: (1) **scale-up** (NVLink/NVSwitch, TPU ICI/OCS, UALink) with verified PCIe-to-NIC rail affinity; (2) **scale-out** (InfiniBand, RoCEv2, Ultra Ethernet, or direct OCS) characterized by per-accelerator bandwidth, oversubscription, topology, congestion control, and failure domains; and (3) **storage and checkpoint bandwidth** under simultaneous collective load. We introduce the **`fabric-qualification/v1.1`** contract, a fail-closed measurement kit and validator that refuses undated, multi-site, or fabric-unqualified capacity, and reports cluster-level goodput and **cost per useful accelerator-hour** alongside raw counts. Evaluating DIMAGGI's analytical models (`reliability-economics@16ff30c8`, `network-vs-more-gpus@59b1d716`) against Meta's published Llama 3 16,384-GPU and 8,192-GPU measured anchors (`arXiv:2407.21783`) under a pre-registered `<= 15%` relative-error band shows `reliability-economics` passing at `-13.86%` while `network-vs-more-gpus` over-predicts MFU by `+24.17%` to `+26.81%`, quantifying the exact empirical gap that direct cluster measurements must close.

---

## 1. The Raw-Accelerator Fallacy (`VERIFIED` + `SIMULATED`)

A read-only audit of DIMAGGI's own portfolio on 2026-12-07 (`NEON-015`) confirmed that standard scheduling and pricing tools still accept raw GPU counts with zero scale-out fabric or checkpoint-bandwidth qualification. On rented or newly built clusters, three failure modes silently destroy goodput while raw GPU utilization counters remain green:
1. **Scale-out RoCEv2 / IB congestion & PFC pause storms:** Idle point-to-point `ib_write_bw` looks nominal while many-to-many AllToAll under 2:1 oversubscription collapses effective goodput by >50%.
2. **PCIe-to-NIC rail misalignment:** Miswired `nvidia-smi topo -m` / `NCCL_NET_GDR_LEVEL` affinity forces RDMA traffic across CPU root complexes, silently halving multi-node bus bandwidth.
3. **Checkpoint-under-contention & sustained thermal throttling:** Synchronized all-rank checkpoint writes sharing a RoCE/Ethernet fabric with collectives stall training steps, while unmonitored 45-minute burns induce clock throttling and p99 straggler skew.

![Raw Sticker Price vs. Cost per Useful Accelerator-Hour](figures/fig1_raw_vs_useful_cost.png)

*Figure 1 (`SIMULATED` dry-run fixtures): A `$2.85/hr` oversubscribed RoCEv2 cluster at `44%` effective goodput costs **`$6.48/useful GPU-hr`**, whereas a `$3.19/hr` coherent 1:1 InfiniBand cluster at `89%` goodput costs **`$3.58/useful GPU-hr`**—a **45% unit-cost advantage** despite a higher sticker price. Multi-site TCP pools are **REFUSED** by `fabric_validator.py` and excluded from pricing.*

---

## 2. The `fabric-qualification/v1.1` Contract & Measurement Kit (`VERIFIED`)

Implemented in [`measurement-kit/`](../measurement-kit/), the contract enforces five fail-closed invariants:
- **Dated assumptions:** Undated fabric claims (`as_of_date` missing or malformed) are `REFUSED`.
- **Single coherent fabric:** Setting `single_coherent_fabric: false` (regional/multi-site inventory) is `REFUSED`.
- **IEEE-754 safety:** Non-finite (`NaN`, `+/-Inf`) or negative parameters are `REFUSED`.
- **Congestion, rail, thermal, and checkpoint gates:** RDMA congestion ratio `> 10%`, `rail_affinity_verified: false`, thermal throttle events `> 0`, p99/p50 step-time skew `> 1.15`, or checkpoint-under-contention `< 50%` of nominal trigger `DEGRADED` and block Kubernetes DRA/Kueue admission export.
- **Cryptographic log provenance:** Every `evidence_class: measured` claim binds SHA-256 digests (`manifest.sha256`) for all raw logs; any log tamper fails validation (`test_tampered_raw_log_is_refused` **PASS**).

![Goodput Cliff Under Scale-Out Congestion](figures/fig3_goodput_cliff.png)

*Figure 2 (`SIMULATED` analytical curves anchored to `fabric-qualification/v1.1` fixtures): Dedicated 1:1 InfiniBand with isolated Lustre checkpointing degrades gracefully, whereas oversubscribed RoCEv2 sharing storage and collective traffic hits a sharp goodput cliff past the `10%` RDMA congestion gate.*

---

## 3. Empirical Calibration Against Published Open-Source Cluster Data (`VERIFIED` + `EXTERNAL`)

Before fitting any parameters, we pre-registered a **`<= 15.0%`** relative-error acceptance band (`calibration/anchors.json`) and evaluated DIMAGGI's unmodified models (`reliability-economics@16ff30c8` and `network-vs-more-gpus@59b1d716`) against Meta AI's published Llama 3 measurements (`arXiv:2407.21783`: 16,384 H100 GPUs, 54 days, 466 interruptions, `>90%` ETTR, `38%–43%` MFU).

![Model Calibration vs. Meta Llama 3 Published Anchors](figures/fig2_calibration_residuals.png)

| Anchor | Model | Metric | Measured (`EXTERNAL`) | Predicted | Signed Residual | Rel. Error | Pre-Registered `<=15%` Gate |
|---|---|---|---:|---:|---:|---:|---|
| `llama3-16k-ettr` | `reliability-economics@16ff30c8` | ETTR | `0.9000` | `0.7753` | `-0.1247` | `13.86%` | **PASS** |
| `llama3-16k-mfu` | `network-vs-more-gpus@59b1d716` | MFU | `0.4050` | `0.5029` | `+0.0979` | `24.17%` | **FAIL** |
| `llama3-8k-mfu` | `network-vs-more-gpus@59b1d716` | MFU | `0.4200` | `0.5326` | `+0.1126` | `26.81%` | **FAIL** |

Publishing these residuals verbatim without retroactive tuning exposes a concrete engineering finding: `network-vs-more-gpus` systematically over-predicts MFU by `+9.8` to `+11.3` percentage points because it omits real-world kernel launch, memory-bandwidth, and straggler overheads. Every Path C / commercial goodput projection must therefore carry an explicit derating band until recalibrated on Level-2 multi-leaf hardware traces.

---

## 4. Unit Economics, Multi-Currency Pricing & Kubernetes DRA/Kueue Admission (`VERIFIED`)

[`decision-fabric-bridge/pricing_engine.py`](../decision-fabric-bridge/pricing_engine.py) couples `fabric-qualification/v1.1` directly to unit economics across `USD`, `EUR`, `GBP`, and `AED` (FX dated `2026-12-08`), refusing unqualified fabrics and surfacing the **monthly stranded fabric tax**:

![Monthly Productive Compute vs. Stranded Fabric Tax](figures/fig4_monthly_stranded_tax.png)

*Figure 4 (`SIMULATED` dry-run fixtures normalized to 32 GPUs × 730 hours/month): On a 32-GPU cluster, an oversubscribed RoCEv2 fabric burns **`$37.3K/month`** in stranded fabric tax (`56%` of spend), and a PCIe-NIC misaligned cluster burns **`$47.2K/month`**, versus **`$8.2K/month`** on a qualified 1:1 InfiniBand cluster.*

For `QUALIFIED` clusters only, [`decision-fabric-bridge/k8s_dra_kueue_export.py`](../decision-fabric-bridge/k8s_dra_kueue_export.py) exports Kubernetes v1.34 GA Dynamic Resource Allocation (`resource.k8s.io/v1` `DeviceClass` + `ResourceClaimTemplate`) and Kueue `Topology` CRD manifests enforcing `railAffinityVerified == true` and single-leaf locality—ensuring admission control enforces the exact fabric contract that was qualified.

---

## 5. Limitations & Non-Guarantees

All dry-run cluster fixtures and analytical curves in this draft are labelled `SIMULATED` and are not measured hardware telemetry or production guarantees. Converting `evidence_class` from `simulated` to `measured` requires executing `measurement-kit/collector.py` on authorized Level-1 (2-node single-leaf) and Level-2 (`>= 4–8` node multi-leaf) InfiniBand/RoCE hardware with independent reproduction by Ronnie (`mutebironald`).
