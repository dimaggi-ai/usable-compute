#!/usr/bin/env python3
"""Fail-closed validator for DIMAGGI fabric-qualification/v1.1 claims.

Enforces the Coherent Clusters standard (7 Dec 2026):
- Rejects non-finite (NaN/Inf) or negative numeric inputs.
- Refuses undated claims or claims missing scale-up, scale-out, or checkpoint-storage parameters.
- Refuses multi-site / non-coherent inventory aggregated as one fabric.
- Refuses raw accelerators without qualifying scale-out fabric for multi-node clusters.
- Flags degraded RoCE/IB congestion, PCIe-NIC rail misalignment, sustained thermal throttling,
  or severe checkpoint-under-contention stalls.
- Verifies raw-log SHA-256 digests when log_dir is provided for measured claims.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
QUALIFYING_SCALE_OUT = {"infiniband", "roce_v2", "ultra_ethernet", "ocs_direct"}
QUALIFYING_SCALE_UP = {"nvlink_nvswitch", "tpu_ici_ocs", "ualink"}


@dataclass
class ValidationResult:
    status: str  # QUALIFIED | DEGRADED | REFUSED
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok_for_admission(self) -> bool:
        return self.status == "QUALIFIED"


def _check_finite_number(val: Any, name: str, min_val: float = 0.0) -> list[str]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return [f"{name} must be a finite number (got {type(val).__name__})"]
    if not math.isfinite(val):
        return [f"{name} must be finite (got {val})"]
    if val < min_val:
        return [f"{name} must be >= {min_val} (got {val})"]
    return []


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_claim(claim: dict[str, Any], log_dir: str | None = None) -> ValidationResult:
    """Validate a fabric-qualification/v1.1 claim fail-closed."""
    refusals: list[str] = []
    degradations: list[str] = []
    warnings: list[str] = []

    if not isinstance(claim, dict):
        return ValidationResult("REFUSED", ["claim must be a JSON object"])

    if claim.get("schema_version") != "fabric-qualification/v1.1":
        refusals.append(f"unsupported schema_version: {claim.get('schema_version')!r}")

    ev_class = claim.get("evidence_class")
    if ev_class not in ("simulated", "measured"):
        refusals.append(f"invalid evidence_class: {ev_class!r} (must be 'simulated' or 'measured')")

    as_of = claim.get("as_of_date", "")
    if not isinstance(as_of, str) or not DATE_RE.match(as_of):
        refusals.append(f"as_of_date must be YYYY-MM-DD (got {as_of!r}); undated fabrics are refused")

    ci = claim.get("cluster_identity")
    if not isinstance(ci, dict):
        refusals.append("missing cluster_identity")
        return ValidationResult("REFUSED", refusals)

    if ci.get("single_coherent_fabric") is not True:
        refusals.append(
            "single_coherent_fabric is false/missing: regional or multi-site inventory is not one interconnected fabric"
        )

    raw_accels = ci.get("raw_accelerators")
    node_count = ci.get("node_count")
    if isinstance(raw_accels, bool) or not isinstance(raw_accels, int) or raw_accels < 1:
        refusals.append(f"raw_accelerators must be integer >= 1 (got {raw_accels!r})")
    if isinstance(node_count, bool) or not isinstance(node_count, int) or node_count < 1:
        refusals.append(f"node_count must be integer >= 1 (got {node_count!r})")

    # Scale-up domain checks
    su = claim.get("scale_up")
    if not isinstance(su, dict):
        refusals.append("missing scale_up section")
    else:
        su_type = su.get("interconnect")
        if su_type not in QUALIFYING_SCALE_UP and isinstance(raw_accels, int) and raw_accels > 1:
            refusals.append(f"non-qualifying scale_up interconnect for multi-accelerator node: {su_type!r}")
        refusals.extend(_check_finite_number(su.get("nominal_bw_gbps_per_accel"), "scale_up.nominal_bw_gbps_per_accel", 1.0))
        if su.get("measured_allreduce_busbw_gbps") is not None:
            refusals.extend(_check_finite_number(su.get("measured_allreduce_busbw_gbps"), "scale_up.measured_allreduce_busbw_gbps", 0.0))
        if su.get("rail_affinity_verified") is False:
            degradations.append("PCIe-to-NIC rail affinity failed verification (expected ~2x silent slowdown)")

    # Scale-out fabric checks
    so = claim.get("scale_out")
    if not isinstance(so, dict):
        refusals.append("missing scale_out section")
    else:
        so_type = so.get("fabric_type")
        is_multi_node = isinstance(node_count, int) and node_count > 1
        if is_multi_node and so_type not in QUALIFYING_SCALE_OUT:
            refusals.append(
                f"multi-node cluster ({node_count} nodes) has no qualifying scale-out fabric: {so_type!r}"
            )
        min_so_bw = 100.0 if is_multi_node else 0.0
        refusals.extend(_check_finite_number(so.get("bw_gbps_per_accel"), "scale_out.bw_gbps_per_accel", min_so_bw))
        refusals.extend(_check_finite_number(so.get("oversubscription_ratio"), "scale_out.oversubscription_ratio", 1.0))
        if not so.get("topology") or not so.get("congestion_control"):
            refusals.append("scale_out.topology and scale_out.congestion_control must be declared")
        fd = so.get("failure_domains")
        if isinstance(fd, bool) or not isinstance(fd, int) or fd < 1:
            refusals.append("scale_out.failure_domains must be integer >= 1")
        if so.get("measured_bisection_busbw_gbps") is not None:
            refusals.extend(_check_finite_number(so.get("measured_bisection_busbw_gbps"), "scale_out.measured_bisection_busbw_gbps", 0.0))
        cong = so.get("rdma_congestion_ratio")
        if cong is not None:
            refusals.extend(_check_finite_number(cong, "scale_out.rdma_congestion_ratio", 0.0))
            if isinstance(cong, (int, float)) and math.isfinite(cong) and cong > 0.10:
                degradations.append(
                    f"severe scale-out RDMA congestion/pause ratio ({cong:.1%} > 10% threshold)"
                )

    # Storage & checkpoint bandwidth checks
    ck = claim.get("checkpoint_storage")
    if not isinstance(ck, dict):
        refusals.append("missing checkpoint_storage section")
    else:
        refusals.extend(_check_finite_number(ck.get("nominal_bw_gbps_per_accel"), "checkpoint_storage.nominal_bw_gbps_per_accel", 0.1))
        m_ck = ck.get("measured_ckpt_under_contention_gbps_per_accel")
        if m_ck is not None:
            refusals.extend(_check_finite_number(m_ck, "checkpoint_storage.measured_ckpt_under_contention_gbps_per_accel", 0.0))
            nom_ck = ck.get("nominal_bw_gbps_per_accel", 0.0)
            if isinstance(nom_ck, (int, float)) and nom_ck > 0 and isinstance(m_ck, (int, float)) and m_ck < 0.5 * nom_ck:
                degradations.append(
                    f"checkpoint-under-contention bandwidth ({m_ck:.2f} GB/s/accel) fell below 50% of nominal ({nom_ck:.2f} GB/s/accel)"
                )

    # Sustained thermal & straggler checks
    th = claim.get("thermal_and_stragglers") or {}
    if isinstance(th, dict):
        ratio = th.get("step_time_p99_p50_ratio")
        if ratio is not None:
            refusals.extend(_check_finite_number(ratio, "thermal_and_stragglers.step_time_p99_p50_ratio", 1.0))
            if isinstance(ratio, (int, float)) and math.isfinite(ratio) and ratio > 1.15:
                degradations.append(f"straggler skew p99/p50={ratio:.2f} exceeds 1.15 limit")
        te = th.get("throttle_events", 0)
        if isinstance(te, int) and te > 0:
            degradations.append(f"sustained burn observed {te} thermal/power throttle events")

    # Capacity summary checks
    cs = claim.get("capacity_summary")
    if not isinstance(cs, dict):
        refusals.append("missing capacity_summary")
    else:
        refusals.extend(_check_finite_number(cs.get("effective_goodput_factor"), "capacity_summary.effective_goodput_factor", 0.0))
        egf = cs.get("effective_goodput_factor")
        if isinstance(egf, (int, float)) and math.isfinite(egf) and egf > 1.0:
            refusals.append(f"effective_goodput_factor cannot exceed 1.0 (got {egf})")
        refusals.extend(_check_finite_number(cs.get("raw_price_per_accel_hour"), "capacity_summary.raw_price_per_accel_hour", 0.0))
        if cs.get("cost_per_useful_accel_hour") is not None:
            refusals.extend(_check_finite_number(cs.get("cost_per_useful_accel_hour"), "capacity_summary.cost_per_useful_accel_hour", 0.0))

    # Measured provenance checks
    if ev_class == "measured":
        prov = claim.get("provenance") or {}
        hashes = prov.get("raw_log_sha256") or {}
        tools = prov.get("tool_versions") or {}
        if not hashes or not tools:
            refusals.append("measured claim requires provenance.raw_log_sha256 and provenance.tool_versions")
        if claim.get("measurement_level") == "level1_single_leaf":
            warnings.append(
                "level1_single_leaf measurement: scale-out spine oversubscription and multi-leaf congestion NOT validated"
            )
        if log_dir is not None:
            for rel_name, expected in hashes.items():
                fp = os.path.join(log_dir, rel_name)
                if not os.path.isfile(fp):
                    refusals.append(f"missing raw log file referenced in provenance: {rel_name}")
                else:
                    actual = sha256_file(fp)
                    if actual != expected:
                        refusals.append(
                            f"raw log SHA-256 mismatch for {rel_name}: expected {expected[:12]}..., got {actual[:12]}..."
                        )

    if refusals:
        return ValidationResult("REFUSED", refusals, warnings)
    if degradations:
        return ValidationResult("DEGRADED", degradations, warnings)
    return ValidationResult("QUALIFIED", ["all coherent-cluster fabric, rail, congestion, thermal, and checkpoint gates passed"], warnings)


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Validate a DIMAGGI fabric-qualification/v1.1 JSON claim.")
    ap.add_argument("claim_json", help="Path to qualification_claim.json")
    ap.add_argument("--log-dir", default=None, help="Directory containing raw logs for SHA-256 verification")
    args = ap.parse_args()

    with open(args.claim_json, "r", encoding="utf-8") as f:
        claim = json.load(f)
    res = validate_claim(claim, log_dir=args.log_dir)
    print(json.dumps({"status": res.status, "reasons": res.reasons, "warnings": res.warnings}, indent=2))
    return 0 if res.status == "QUALIFIED" else (2 if res.status == "DEGRADED" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
