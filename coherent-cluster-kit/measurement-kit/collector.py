#!/usr/bin/env python3
"""DIMAGGI Coherent-Cluster Measurement Kit (collector.py).

Supports:
  --dry-run --scenario <name>  Run deterministic offline fixture scenarios (CPU-only)
                               emitting raw logs, SHA-256 manifest, fabric-qualification/v1.1
                               JSON claim, and simulated QUALIFICATION_REPORT.md.
  --print-live-commands        Print a proposed command list for authorized review
                               on a real InfiniBand/RoCE cluster (nccl-tests, ib_write_bw,
                               perfquery/ethtool -S, nvidia-smi topo -m, dcgmi dmon, fio).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

from fabric_validator import validate_claim

DRY_RUN_SCENARIOS: dict[str, dict[str, Any]] = {
    "coherent-ib-h100-pass": {
        "evidence_class": "SIMULATED",
        "measurement_level": "level2_multi_leaf",
        "cluster_name": "synthetic-neocloud-ib-4node",
        "site_id": "eu-west-dc1-hall-a",
        "single_coherent_fabric": True,
        "accelerator_model": "H100-SXM5-80GB",
        "raw_accelerators": 32,
        "node_count": 4,
        "node_inventory": ["gpu-node-01", "gpu-node-02", "gpu-node-03", "gpu-node-04"],
        "scale_up": {
            "interconnect": "nvlink_nvswitch",
            "domain_size_accelerators": 8,
            "nominal_bw_gbps_per_accel": 450.0,
            "measured_allreduce_busbw_gbps": 398.4,
            "rail_affinity_verified": True,
        },
        "scale_out": {
            "fabric_type": "infiniband",
            "bw_gbps_per_accel": 400.0,
            "oversubscription_ratio": 1.0,
            "topology": "rail-optimized-fat-tree-2tier",
            "congestion_control": "ib_adaptive_routing_ecn",
            "failure_domains": 4,
            "measured_bisection_busbw_gbps": 356.2,
            "rdma_congestion_ratio": 0.012,
        },
        "checkpoint_storage": {
            "storage_tier": "dedicated-lustre-nvme",
            "nominal_bw_gbps_per_accel": 6.0,
            "measured_ckpt_under_contention_gbps_per_accel": 5.4,
            "shared_with_collectives": False,
        },
        "thermal_and_stragglers": {
            "sustained_burn_minutes": 45,
            "throttle_events": 0,
            "step_time_p99_p50_ratio": 1.04,
        },
        "currency": "USD",
        "raw_price_per_accel_hour": 3.19,
        "effective_goodput_factor": 0.89,
        "not_measured": ["long-horizon 30-day hardware MTTF", "multi-hall optical failover"],
    },
    "roce-congestion-collapse": {
        "evidence_class": "SIMULATED",
        "measurement_level": "level2_multi_leaf",
        "cluster_name": "synthetic-roce-oversubscribed-4node",
        "site_id": "us-east-dc2-hall-b",
        "single_coherent_fabric": True,
        "accelerator_model": "H100-SXM5-80GB",
        "raw_accelerators": 32,
        "node_count": 4,
        "node_inventory": ["roce-01", "roce-02", "roce-03", "roce-04"],
        "scale_up": {
            "interconnect": "nvlink_nvswitch",
            "domain_size_accelerators": 8,
            "nominal_bw_gbps_per_accel": 450.0,
            "measured_allreduce_busbw_gbps": 391.0,
            "rail_affinity_verified": True,
        },
        "scale_out": {
            "fabric_type": "roce_v2",
            "bw_gbps_per_accel": 400.0,
            "oversubscription_ratio": 2.0,
            "topology": "leaf-spine-2to1",
            "congestion_control": "dcqcn_pfc_misconfigured",
            "failure_domains": 2,
            "measured_bisection_busbw_gbps": 142.5,
            "rdma_congestion_ratio": 0.34,
        },
        "checkpoint_storage": {
            "storage_tier": "shared-roce-ceph",
            "nominal_bw_gbps_per_accel": 4.0,
            "measured_ckpt_under_contention_gbps_per_accel": 1.1,
            "shared_with_collectives": True,
        },
        "thermal_and_stragglers": {
            "sustained_burn_minutes": 45,
            "throttle_events": 3,
            "step_time_p99_p50_ratio": 1.38,
        },
        "currency": "USD",
        "raw_price_per_accel_hour": 2.85,
        "effective_goodput_factor": 0.44,
        "not_measured": ["long-horizon 30-day hardware MTTF"],
    },
    "pcie-rail-misaligned": {
        "evidence_class": "SIMULATED",
        "measurement_level": "level1_single_leaf",
        "cluster_name": "synthetic-miswired-2node",
        "site_id": "us-west-dc1-rack-04",
        "single_coherent_fabric": True,
        "accelerator_model": "H100-SXM5-80GB",
        "raw_accelerators": 16,
        "node_count": 2,
        "node_inventory": ["node-a", "node-b"],
        "scale_up": {
            "interconnect": "nvlink_nvswitch",
            "domain_size_accelerators": 8,
            "nominal_bw_gbps_per_accel": 450.0,
            "measured_allreduce_busbw_gbps": 395.0,
            "rail_affinity_verified": False,
        },
        "scale_out": {
            "fabric_type": "infiniband",
            "bw_gbps_per_accel": 400.0,
            "oversubscription_ratio": 1.0,
            "topology": "single-leaf-2node",
            "congestion_control": "ib_standard",
            "failure_domains": 2,
            "measured_bisection_busbw_gbps": 188.0,
            "rdma_congestion_ratio": 0.02,
        },
        "checkpoint_storage": {
            "storage_tier": "local-nvme-raid",
            "nominal_bw_gbps_per_accel": 5.0,
            "measured_ckpt_under_contention_gbps_per_accel": 4.2,
            "shared_with_collectives": False,
        },
        "thermal_and_stragglers": {
            "sustained_burn_minutes": 30,
            "throttle_events": 0,
            "step_time_p99_p50_ratio": 1.06,
        },
        "currency": "USD",
        "raw_price_per_accel_hour": 4.59,
        "effective_goodput_factor": 0.56,
        "not_measured": ["multi-leaf spine oversubscription", "30-day hardware MTTF"],
    },
    "unqualified-multi-site": {
        "evidence_class": "SIMULATED",
        "measurement_level": "none",
        "cluster_name": "synthetic-regional-pool",
        "site_id": "multi-site-us-east-plus-west",
        "single_coherent_fabric": False,
        "accelerator_model": "H100-PCIe-80GB",
        "raw_accelerators": 64,
        "node_count": 8,
        "node_inventory": [],
        "scale_up": {
            "interconnect": "pcie_only",
            "domain_size_accelerators": 8,
            "nominal_bw_gbps_per_accel": 64.0,
            "measured_allreduce_busbw_gbps": None,
            "rail_affinity_verified": False,
        },
        "scale_out": {
            "fabric_type": "ethernet_tcp_only",
            "bw_gbps_per_accel": 25.0,
            "oversubscription_ratio": 4.0,
            "topology": "wan-tcp-routed",
            "congestion_control": "tcp_cubic",
            "failure_domains": 2,
            "measured_bisection_busbw_gbps": None,
            "rdma_congestion_ratio": None,
        },
        "checkpoint_storage": {
            "storage_tier": "object-store-s3",
            "nominal_bw_gbps_per_accel": 0.5,
            "measured_ckpt_under_contention_gbps_per_accel": None,
            "shared_with_collectives": True,
        },
        "thermal_and_stragglers": {
            "sustained_burn_minutes": 0,
            "throttle_events": 0,
            "step_time_p99_p50_ratio": None,
        },
        "currency": "USD",
        "raw_price_per_accel_hour": 2.10,
        "effective_goodput_factor": 0.15,
        "not_measured": ["all live benchmarks (simulated refusal fixture)"],
    },
}

LIVE_COMMAND_MANIFEST = [
    ("01_topology_rail_affinity", "nvidia-smi topo -m && ibstat && env | grep -E 'NCCL_|UCX_' || true"),
    ("02_scale_up_nccl_allreduce", "all_reduce_perf -b 8M -e 4G -f 2 -g 8"),
    ("03_scale_out_perftest_bw", "ib_write_bw -d mlx5_0 --report_gbits -q 8 --run_infinitely=0 -D 30"),
    ("04_scale_out_alltoall_congestion", "mpirun --allow-run-as-root -np ${TOTAL_GPUS} alltoall_perf -b 16M -e 2G -f 2 -g 1"),
    ("05_rdma_counters_delta", "perfquery -x && ethtool -S ${RDMA_IFACE} | grep -iE 'pause|pfc|ecn|retrans|err'"),
    ("06_sustained_burn_dcgm", "dcgmi diag -r 3 && dcgmi dmon -e 150,155,100,110,112 -c 1800"),
    ("07_checkpoint_under_contention", "fio --name=ckpt_allrank --rw=write --bs=4M --iodepth=32 --size=16G --direct=1 --group_reporting"),
]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_dry_run(scenario_name: str, out_dir: str, as_of: str | None = None) -> dict[str, Any]:
    if scenario_name not in DRY_RUN_SCENARIOS:
        raise ValueError(f"unknown scenario {scenario_name!r}; choose from {sorted(DRY_RUN_SCENARIOS)}")

    s = copy.deepcopy(DRY_RUN_SCENARIOS[scenario_name])
    os.makedirs(os.path.join(out_dir, "raw_logs"), exist_ok=True)
    as_of_date = datetime.now(timezone.utc).date().isoformat() if as_of is None else as_of

    raw_hashes: dict[str, str] = {}
    if s["measurement_level"] != "none":
        logs = {
            "01_topology_rail_affinity.log": f"rail_affinity_verified={s['scale_up']['rail_affinity_verified']}\ninterconnect={s['scale_up']['interconnect']}\n",
            "02_scale_up_nccl.log": f"allreduce_busbw_gbps={s['scale_up']['measured_allreduce_busbw_gbps']}\n",
            "03_scale_out_congestion.log": (
                f"bisection_busbw_gbps={s['scale_out']['measured_bisection_busbw_gbps']}\n"
                f"rdma_congestion_ratio={s['scale_out']['rdma_congestion_ratio']}\n"
            ),
            "04_thermal_stragglers.log": (
                f"sustained_burn_minutes={s['thermal_and_stragglers']['sustained_burn_minutes']}\n"
                f"throttle_events={s['thermal_and_stragglers']['throttle_events']}\n"
                f"step_time_p99_p50_ratio={s['thermal_and_stragglers']['step_time_p99_p50_ratio']}\n"
            ),
            "05_checkpoint_contention.log": (
                f"ckpt_under_contention_gbps_per_accel={s['checkpoint_storage']['measured_ckpt_under_contention_gbps_per_accel']}\n"
            ),
        }
        manifest_lines = []
        for fname, content in sorted(logs.items()):
            raw = ("evidence_class=SIMULATED\n" + content).encode("utf-8")
            with open(os.path.join(out_dir, "raw_logs", fname), "wb") as f:
                f.write(raw)
            digest = _sha256_bytes(raw)
            raw_hashes[fname] = digest
            manifest_lines.append(f"{digest}  raw_logs/{fname}")
        with open(os.path.join(out_dir, "manifest.sha256"), "w", encoding="utf-8") as f:
            f.write("\n".join(manifest_lines) + "\n")

    raw_acc = s["raw_accelerators"]
    egf = s["effective_goodput_factor"]
    useful = round(raw_acc * egf, 2)
    raw_price = s["raw_price_per_accel_hour"]
    useful_cost = round(raw_price / egf, 4) if egf > 0 else None

    claim: dict[str, Any] = {
        "schema_version": "fabric-qualification/v1.1",
        "claim_id": f"fq-{scenario_name}-{as_of_date}",
        "evidence_class": "SIMULATED",
        "measurement_level": s["measurement_level"],
        "as_of_date": as_of_date,
        "cluster_identity": {
            "cluster_name": s["cluster_name"],
            "site_id": s["site_id"],
            "single_coherent_fabric": s["single_coherent_fabric"],
            "accelerator_model": s["accelerator_model"],
            "raw_accelerators": raw_acc,
            "node_count": s["node_count"],
            "node_inventory": s["node_inventory"],
        },
        "scale_up": s["scale_up"],
        "scale_out": s["scale_out"],
        "checkpoint_storage": s["checkpoint_storage"],
        "thermal_and_stragglers": s["thermal_and_stragglers"],
        "capacity_summary": {
            "raw_accelerators": raw_acc,
            "effective_goodput_factor": egf,
            "useful_accelerators": useful,
            "currency": s["currency"],
            "raw_price_per_accel_hour": raw_price,
            "cost_per_useful_accel_hour": useful_cost,
        },
        "provenance": {
            "origin": "dry-run" if raw_hashes else "scenario",
            "tool_versions": {
                "collector": "dimaggi-measurement-kit/1.1.0-dry-run",
                "nccl_tests": "2.13.11-fixture",
                "perftest": "24.04-fixture",
                "dcgm": "3.3.8-fixture",
                "fio": "3.37-fixture",
            },
            "raw_log_sha256": raw_hashes,
        },
        "not_measured": ["all hardware telemetry (synthetic fixture)", *s["not_measured"]],
        "verdict": {"status": "REFUSED", "reasons": []},
    }

    res = validate_claim(claim, log_dir=os.path.join(out_dir, "raw_logs") if raw_hashes else None)
    claim["verdict"] = vars(res) | {"ok_for_admission": res.ok_for_admission}
    if res.status == "REFUSED":
        claim["capacity_summary"] = None

    claim_path = os.path.join(out_dir, "qualification_claim.json")
    with open(claim_path, "w", encoding="utf-8") as f:
        json.dump(claim, f, indent=2)

    report_md = [
        f"# Coherent-Cluster Qualification Report: `{s['cluster_name']}`",
        "",
        f"- **Verdict:** **{res.status}**",
        "- **Evidence class** `SIMULATED` (dry-run fixture, no live observations)",
        f"- **Scenario level** `{s['measurement_level']}`",
        f"- **Scenario date** `{as_of_date}`",
        f"- **Site / Coherent Fabric:** `{s['site_id']}` (`single_coherent_fabric={s['single_coherent_fabric']}`)",
        "",
    ]
    if res.status != "REFUSED":
        report_md.extend([
            "## Capacity & Unit Economics",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Raw Accelerators | {raw_acc} × {s['accelerator_model']} ({s['node_count']} nodes) |",
            f"| Effective Goodput Factor | {egf:.2f} |",
            f"| Useful Accelerators | {useful:.2f} |",
            f"| Raw Price | {s['currency']} {raw_price:.2f} / accel-hr |",
            f"| **Cost per Useful Accelerator-Hour** | **{s['currency']} {useful_cost:.2f} / useful accel-hr** |",
            "",
        ])
    report_md.extend([
        "## Verdict Reasons",
        *[f"- {r}" for r in res.reasons],
        "",
        "## Warnings",
        *([f"- {w}" for w in res.warnings] or ["- None"]),
        "",
        "## Explicitly Not Measured",
        *[f"- {nm}" for nm in claim["not_measured"]],
        "",
    ])
    with open(os.path.join(out_dir, "QUALIFICATION_REPORT.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(report_md))

    return claim


def main() -> int:
    ap = argparse.ArgumentParser(description="DIMAGGI Coherent-Cluster Measurement Kit")
    ap.add_argument("--dry-run", action="store_true", help="Run offline deterministic dry-run fixture")
    ap.add_argument("--scenario", default="coherent-ib-h100-pass", choices=sorted(DRY_RUN_SCENARIOS))
    ap.add_argument("--out-dir", default="./out", help="Output directory for claim, logs, and report")
    ap.add_argument("--as-of", default="2026-12-08", help="YYYY-MM-DD date stamp")
    ap.add_argument("--print-live-commands", action="store_true", help="Print live cluster commands")
    args = ap.parse_args()

    if args.print_live_commands:
        for step, cmd in LIVE_COMMAND_MANIFEST:
            print(f"[{step}] {cmd}")
        return 0

    if args.dry_run:
        claim = run_dry_run(args.scenario, args.out_dir, as_of=args.as_of)
        print(json.dumps(claim["verdict"], indent=2))
        return {"QUALIFIED": 0, "REFUSED": 1, "DEGRADED": 2}[claim["verdict"]["status"]]

    ap.error("Specify --dry-run or --print-live-commands (live execution requires authorized cluster environment)")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
