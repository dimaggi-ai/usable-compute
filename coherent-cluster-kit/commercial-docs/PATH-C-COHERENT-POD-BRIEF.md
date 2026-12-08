# Path C Brief: Partner-Built Coherent AI Pod Reference Specification (v0.1 — Draft)

- **Status:** `PROPOSED` (fabric + calibrated lifecycle economics scope only).
- **Boundary Gate:** `cooling-pue-ladder` and `compute-power-placement` are frozen in `PLAN.md` §4. Any future Path C revision incorporating electrical/cooling site sizing MUST first resolve `cooling-pue-ladder` peak no-free-cooling electrical safety (`DEFERRED-SWEEP-REGISTER` item 16) and `compute-power-placement` non-finite/negative refusal (`AIR-compute-power-placement-001/002`).

## 1. Coherent Pod Minimum Qualification Bar (`fabric-qualification/v1.1`)
Every partner-built pod offered under Path C must pass a **Level-2 multi-leaf (`>= 4–8` nodes)** measured qualification before customer handover:
- **Scale-up:** NVLink/NVSwitch, TPU ICI/OCS, or UALink with `rail_affinity_verified = true` and intra-node AllReduce busbw `>= 80%` of nominal.
- **Scale-out:** Non-blocking (`1:1` oversubscription) rail-optimized InfiniBand, RoCEv2 (verified DCQCN/ECN/PFC), or Ultra Ethernet (`>= 400 Gb/s` per accelerator for H100/H200, `>= 800 Gb/s` for B200/GB300, `>= 1,600 Gb/s` for Vera Rubin) with `rdma_congestion_ratio <= 10%`.
- **Checkpoint Storage:** Dedicated or QoS-isolated NVMe/Lustre tier sustaining `>= 50%` of nominal checkpoint bandwidth under simultaneous collective load.
- **Sustained Thermal/Stragglers:** `0` thermal/power throttle events over a `>= 45 min` sustained burn and `step_time_p99_p50_ratio <= 1.15`.

## 2. Unit Economics & Calibration Disclosure (`SIMULATED` until Level-2 Pilot Measured)
- **Calibrated model disclosure (`calibration/CALIBRATION.md`):**
  - `reliability-economics@16ff30c8` predicted `0.7753` ETTR vs Meta Llama 3's measured `0.9000` (`-13.86%` relative error, within pre-registered `<= 15%` band).
  - `network-vs-more-gpus@59b1d716` over-predicted Llama 3 16K/8K MFU by `+24.17%` / `+26.81%` relative (`0.5029` vs `0.4050`, `0.5326` vs `0.4200`), exceeding the `15%` band. Therefore, all Path C goodput projections MUST apply a measured pilot derating factor until `netcap` is recalibrated on Level-2 hardware traces.
- **Owned vs. Rented Comparison (`SIMULATED`, Dec 2026 market anchors):**
  - Public H100 rental list/index: `$2.85–$8.07` raw/GPU-hr; B200: `$7.65–$14.38` raw/GPU-hr (`2026-12-07` external leads).
  - Owned B200 baseline (`simulated owned-B200 lifecycle baseline`, `SIMULATED`): `~$8.90` per sellable accelerator-hour.
  - **Key coherent-cluster insight:** A `$2.85/hr` oversubscribed RoCE cluster with `0.44` effective goodput costs **`$6.48/useful GPU-hr`** (`+$124K/mo` stranded fabric tax on 32 GPUs), whereas a `$3.19/hr` coherent InfiniBand cluster at `0.89` goodput costs **`$3.58/useful GPU-hr`**—saving **45% per useful GPU-hour** despite a higher sticker price.
