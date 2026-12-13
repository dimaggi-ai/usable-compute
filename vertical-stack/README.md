# DIMAGGI Vertically Integrated AI Infrastructure Stack (`vertical-stack/`)

**Maturity:** `M2` (verified offline contracts, state machines, negative controls, and synthetic simulations — `SIMULATED` unit economics until backed by measured hardware telemetry; not production guarantees).  
**Design Principle:** *Coherent Clusters, Not Raw Accelerators* (2026-12-07) + *Agentic-First with Tool Guard Enforcement* + *Zero Duplication* across existing DIMAGGI repositories.

---

## Bottom-to-Top Product Architecture

| Layer | Product | Path | What It Does | Avoids Duplicating |
|---|---|---|---|---|
| **L5 — Commercial Token Layer** | **DIMAGGI Token Factory (delegated)** | the Token Factory engine (separate, internal) | Tokens Per Minute (TPM) dissection, short-term contracts, and Lease vs. Own economics live in the Token Factory engine (separate, internal). This stack delegates TPM calls to the Token Factory engine (separate, internal) rather than duplicating an engine. | One-writer rule (internal tracker). |
| **L4 — Dynamic Scheduling & Routing** | **DIMAGGI Dispatch** | `dispatch/dynamic_router.py` | Fabric- & KV-cache-aware dynamic load balancer with Prefill/Decode (P/D) disaggregation, prefix-hit locality, live TTFT/TPOT SLO gating, per-pod circuit breakers, and automatic refusal of missing/invalid/multi-site fabrics (`fabric-qualification/v1`). | Complements `scheduler-vs-more-gpus`. |
| **L3 — Agentic Networking** | **DIMAGGI FabricOps** | `fabricops/agentic_net_loop.py` | Explicit `observe -> propose -> validate -> execute -> independent_effect_observe -> rollback -> measure_vs_baseline` control loop for RoCEv2 PFC storms, degraded IB rails, and optical drift with stateful circuit breakers, idempotency keys, SHA-256 audit receipts, and fail-closed `fabric-qualification/v1` gating. | Complements `governed-autonomy` & `optical-circuit-intent`. |
| **L2 — Hot-Swap & Redundancy** | **DIMAGGI Reserve** | `reserve/hotswap_controller.py` | Sizes N+K hot-spare pools across distinct failure domains inside a `fabric-qualification/v1`-validated coherent fabric, executes fail-closed hot-swap cutovers (`DETECT -> VERIFY_SPARE_FABRIC -> CORDON -> DRAIN -> PROMOTE -> VERIFY_GOODPUT` with auto-rollback), and prices reserve overhead per useful GPU-hour. | Complements `reliability-economics`. |
| **L1 — Coherent Fabric & Security** | **fabric-qualification/v1 + Tool Guard** | `fabric_qualification.py` (`usable-compute#11` contract) + `tool-guard-core` | Per-parameter dated provenance (`scale_up`, `scale_out`, `storage`, `failure_domains`, `max_accelerators_per_fabric`); refuses ID-only, undated, or multi-site inputs by default. | Shared `fabric-qualification/v1` contract. |

---

## Reserve sizing limits

A simulated hot-spare pool occupies one fabric. Reserve checks active **plus**
spare accelerators against its stated ceiling. Only active accelerators count
toward useful capacity. For example, eight active nodes and three spare nodes
with eight accelerators each require room for 88 accelerators. A ceiling of 87
refuses that plan. The simulator supports up to 1,000,000 active nodes,
accelerators per node or failure domains per input field and refuses
unrepresentable costs. These limits apply only to the simulation.

## Unified Interface (`suite/`)
- `suite/mcp_vertical_server.py`: Typed MCP JSON-RPC 2.0 stdio server exposing Reserve, Dispatch, and Stack Catalog behind Tool Guard (TPM calls delegate to the Token Factory engine (separate, internal)).
- `suite/build_vertical_dashboard.py` -> `suite/dashboard/index.html`: Zero-CDN interactive executive dashboard using the approved DIMAGGI star mark (`shared-mark-dark.svg`).
