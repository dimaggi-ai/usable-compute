# Coherent-Cluster Qualification Pilot — Security Posture & Scope (SOW Template)

- **Pilot Tiers (`PLAN.md` Step 11):** Two free Level-2 pilots (`>= 4–8` nodes, multi-leaf), followed by one paid pilot.
- **Independent Verification Gate:** Every delivered report is reproduced from raw logs + `manifest.sha256` by Ronnie (`mutebironald`) before delivery.

## 1. Zero-Egress, Non-Destructive Security Posture
- **Signed, non-root OCI container (`measurement-kit/Dockerfile`):** Runs as UID `10001`, read-only root filesystem, zero outbound network calls, zero telemetry phone-home.
- **Customer-owned logs:** All raw logs (`nvidia-smi topo -m`, `nccl-tests`, `ib_write_bw`, `perfquery`/`ethtool -S`, `dcgmi dmon`, `fio`) remain inside the customer's mounted `/output` volume; the customer inspects and redacts node hostnames before sharing the archive with DIMAGGI.
- **No cluster mutation:** The kit never edits switch configs, firmware, kernel sysctls, Kubernetes RBAC, or production storage volumes (checkpoint stress writes only to a designated scratch path and cleans up on exit).
- **Tool Guard boundary:** If any agentic automation invokes the kit, every step runs behind `tool-guard-core` in `enforcement` mode with hash-chained audit receipts.

## 2. Measurement Scope & Deliverables

[S] The [offline collector](../measurement-kit/collector.py) generates synthetic
fixtures. The live checks below would require a separate, authorized run on the
target fabric and independent verification of the dated observations and raw
logs. Fixture hashes verify file integrity only. The [offline validator](../measurement-kit/fabric_validator.py)
cannot verify a live measurement or authorize admission.

1. **Topology & PCIe-to-NIC rail affinity** (`nvidia-smi topo -m`, `ibstat`, `NCCL_NET_GDR_LEVEL`).
2. **Scale-up domain** (intra-node `nccl-tests` AllReduce & AllToAll bus bandwidth).
3. **Scale-out under congestion** (multi-node `ib_write_bw` + `alltoall_perf` bisection stress + RDMA counter deltas: `port_xmit_wait`, PFC pauses, ECN marks, retransmits).
4. **Sustained thermal & straggler skew** (`>= 45 min` GEMM + AllReduce burn with `dcgmi dmon` throttle counters and p99/p50 step-time ratio).
5. **Checkpoint-under-contention** (synchronized all-rank `fio` write bandwidth while collectives share the fabric).
6. **Offline artifacts** include `qualification_claim.json` (`fabric-qualification/v1.1`, `evidence_class: SIMULATED`), `manifest.sha256` and `QUALIFICATION_REPORT.md` with explicit `not_measured[]` limitations. Refused scenarios withhold capacity and pricing. Supported scenarios may include a simulated cost per useful accelerator-hour and optional Kubernetes v1.34 DRA and Kueue topology previews.

## 3. Explicit Non-Guarantee
Measurements reflect the tested cluster, topology, software stack, and time window only. A qualification report is an evidence-backed engineering audit, not a production uptime or revenue guarantee.
