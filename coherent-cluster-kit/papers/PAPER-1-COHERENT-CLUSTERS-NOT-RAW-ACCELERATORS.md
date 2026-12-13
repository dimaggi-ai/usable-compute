# Coherent Clusters, Not Raw Accelerators: Measuring Fabric-Qualified Goodput and Cost per Useful Accelerator-Hour

**DIMAGGI AI Technical Paper #1 (Draft for Review & Publication Approval)**  
**Date:** 2026-12-08 | **Evidence Classes:** `VERIFIED` (code & tests), `EXTERNAL` (dated public benchmarks), `SIMULATED` (analytical curves & dry-run fixtures), `PROPOSED` (reference architecture).

---

## Abstract

[J] A useful accelerator-hour depends on scale-up locality, scale-out
bandwidth and checkpoint storage under load. This draft examines the cost
of treating all inventory as interchangeable. [S] The [kit](../README.md)
generates simulated scenarios. Its [original calibration](../calibration/calibration_report.json)
failed both model FLOP utilization (MFU) comparisons. The effective training
time comparison used a lower bound. No hardware measurement or admission
trial was performed by this software.

---

## 1. What the fixtures illustrate

[J] An operator can compare point-to-point and collective traffic, inspect
PCIe-to-NIC rail affinity and test simultaneous checkpoint writes before
assuming that raw inventory is useful capacity. The following differences
come from illustrative goodput assumptions. They do not estimate a causal
advantage for any network technology.

![Raw Sticker Price vs. Cost per Useful Accelerator-Hour](figures/fig1_raw_vs_useful_cost.png)

*Figure 1 (`SIMULATED` dry-run fixtures): A `$2.85/hr` oversubscribed RoCEv2 cluster at `44%` effective goodput costs **`$6.48/useful GPU-hr`**, whereas a `$3.19/hr` coherent 1:1 InfiniBand cluster at `89%` goodput costs **`$3.58/useful GPU-hr`**—a **45% unit-cost advantage** despite a higher sticker price. Multi-site TCP pools are **REFUSED** by `fabric_validator.py` and excluded from pricing.*

---

## 2. Qualification boundaries

[S] The [validator](../measurement-kit/fabric_validator.py) delegates public
v1 contract checks to the shared validator. It uses a separate internal
scenario for the `SIMULATED` examples. It refuses invalid or future dates and
multi-site scenarios that lack a single coherent fabric. Congestion, failed
rail affinity, thermal events, straggler skew and checkpoint stalls can
downgrade a scenario to `DEGRADED`, blocking the manifest preview.

[S] [Collector](../measurement-kit/collector.py) logs are generated from
constants. With an explicit directory, the kit checks the five fixture log
digests. Neither those digests nor a receipt supplied by a client establishes
an observation. The kit refuses measured inputs and never grants admission.

![Goodput Cliff Under Scale-Out Congestion](figures/fig3_goodput_cliff.png)

*Figure 2 (`SIMULATED` analytical curves anchored to `fabric-qualification/v1.1` fixtures): Dedicated 1:1 InfiniBand with isolated Lustre checkpointing degrades gracefully, whereas oversubscribed RoCEv2 sharing storage and collective traffic hits a sharp goodput cliff past the `10%` RDMA congestion gate.*

---

## 3. Calibration failed the original band

[S] The frozen [anchors](../calibration/anchors.json) and
[results](../calibration/calibration_report.json) use a 15% relative-error
limit. The reference values are proxies. The original MFU comparisons used
midpoints across configurations and the effective training time comparison
used the boundary of a strict inequality. Both predictions and their
residuals remain unchanged.

![Model Calibration vs. Meta Llama 3 Published Anchors](figures/fig2_calibration_residuals.png)

| Anchor | Model | Metric | Reference proxy | Predicted (`SIMULATED`) | Signed Residual | Rel. Error | Pre-Registered `<=15%` Gate |
|---|---|---|---:|---:|---:|---:|---|
| `llama3-16k-ettr` | `reliability-economics@16ff30c8` | ETTR | `0.9000` | `0.7753` | `-0.1247` | `13.86%` | **PASS** |
| `llama3-16k-mfu` | `network-vs-more-gpus@59b1d716` | MFU | `0.4050` | `0.5029` | `+0.0979` | `24.17%` | **FAIL** |
| `llama3-8k-mfu` | `network-vs-more-gpus@59b1d716` | MFU | `0.4200` | `0.5326` | `+0.1126` | `26.81%` | **FAIL** |

[S] A [separate retrospective diagnostic](../calibration/row_match.py)
uses the [row-matching plan](../calibration/ROW-MATCH-PLAN.md) and
[Dubey et al., Table 4](https://arxiv.org/pdf/2407.21783v3#page=10).
Against the 8,192-token rows, the 8,192-GPU estimate is 53.26% versus
43% (23.86% relative error) and the 16,384-GPU estimate is 50.29% versus
41% (22.66% relative error). Both still miss the band. The 131,072-token
configuration has no matching simulation.

[S] [Section 3.3.4](https://arxiv.org/html/2407.21783v3) reports effective
training time above 90%. With the frozen 77.53% prediction, relative error
ranges from just above 13.8555% to 22.47%, crossing 15% at approximately
91.21% actual effective time. [J] The published bound does not establish a
pass. The discrepancy alone cannot identify its cause.

---

## 4. Simulated pricing and Kubernetes previews

[`decision-fabric-bridge/pricing_engine.py`](../decision-fabric-bridge/pricing_engine.py) couples `fabric-qualification/v1.1` directly to unit economics across `USD`, `EUR`, `GBP`, and `AED` (FX dated `2026-12-08`), refusing unqualified fabrics and surfacing the **monthly stranded fabric tax**:

![Monthly Productive Compute vs. Stranded Fabric Tax](figures/fig4_monthly_stranded_tax.png)

*Figure 4 (`SIMULATED` dry-run fixtures normalized to 32 GPUs × 730 hours/month): On a 32-GPU cluster, an oversubscribed RoCEv2 fabric burns **`$37.3K/month`** in stranded fabric tax (`56%` of spend), and a PCIe-NIC misaligned cluster burns **`$47.2K/month`**, versus **`$8.2K/month`** on a qualified 1:1 InfiniBand cluster.*

[S] For a qualifying simulated fixture, the [exporter](../decision-fabric-bridge/k8s_dra_kueue_export.py)
renders a Kueue Topology and Kubernetes DRA DeviceClass and ResourceClaimTemplate.
[Schema checks](../decision-fabric-bridge/test_pinned_manifests.py) parse all
three documents. They do not exercise device discovery, CEL evaluation,
Kueue placement or API-server admission.

---

## 5. Limitations & Non-Guarantees

[J] Independent measurement requires authorized hardware, a trusted capture
path, a dated source, cluster and run identities, raw logs and independent
reproduction. Changing a flag or running the offline collector cannot satisfy
those requirements. The published reference data and the simulated previews
support no production guarantee.
