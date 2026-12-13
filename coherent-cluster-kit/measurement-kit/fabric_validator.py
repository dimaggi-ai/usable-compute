#!/usr/bin/env python3
"""Validate simulated kit scenarios or delegate canonical v1 checks.

Dry runs are previews. Log digests can check fixture integrity, but cannot turn
fixtures or client-supplied receipts into evidence of a live observation.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
QUALIFYING_SCALE_OUT = {"infiniband", "roce_v2", "ultra_ethernet", "ocs_direct"}
QUALIFYING_SCALE_UP = {"nvlink_nvswitch", "tpu_ici_ocs", "ualink"}


@dataclass
class ValidationResult:
    status: str  # QUALIFIED | DEGRADED | CONTRACT_VALID | REFUSED
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    evidence_class: str = "SIMULATED"

    @property
    def ok_for_admission(self) -> bool:
        # There is no trusted observation importer in this offline kit.
        return False


def _check_finite_number(val: Any, name: str, min_val: float = 0.0) -> list[str]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return [f"{name} must be a finite number (got {type(val).__name__})"]
    if abs(val) > 10 ** 15 or not math.isfinite(val):
        return [f"{name} must be finite with magnitude <= 1e15"]
    if val < min_val:
        return [f"{name} must be >= {min_val} (got {val})"]
    return []


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


FIXTURE_LOGS = {
    "01_topology_rail_affinity.log", "02_scale_up_nccl.log", "03_scale_out_congestion.log",
    "04_thermal_stragglers.log", "05_checkpoint_contention.log",
}


def _fixture_errors(claim, log_dir):
    prov = claim.get("provenance", {})
    if not isinstance(prov, dict):
        return ["invalid provenance"]
    hashes = prov.get("raw_log_sha256", {})
    if hashes == {} and log_dir is None and prov.get("origin") != "dry-run":
        return []  # Inline simulation with no log bundle
    if not isinstance(hashes, dict) or set(hashes) != FIXTURE_LOGS:
        return ["expected exactly the five dry-run fixture logs"]
    errors = []
    for name, digest in hashes.items():
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            errors.append(f"invalid SHA-256 digest for {name}")
        elif log_dir is not None:
            path = Path(log_dir) / name
            try:
                if path.is_symlink() or not path.is_file():
                    errors.append(f"missing or non-regular fixture log: {name}")
                elif sha256_file(path) != digest:
                    errors.append(f"raw log SHA-256 mismatch for {name}")
            except OSError:
                errors.append(f"unable to read fixture log: {name}")
    return errors


_V1_OFFLINE = ("ASSUMPTION", "scenario", "SIMULATED")
_V1_PROFILE_BASIS = "vendor-spec and scenario assumptions (see provenance basis)"


def _shadow_key(key):
    """Detect disguised v1 evidence fields without rewriting any metadata."""
    if not isinstance(key, str) or key in {"evidence_class", "ok_for_admission"}:
        return False
    # Fold compatibility forms and ignore separators, punctuation and
    # controls only for this comparison. No receipt is valid offline.
    folded = unicodedata.normalize("NFKC", key).casefold()
    compact = "".join(ch for ch in folded if ch.isalnum())
    return compact in {"evidenceclass", "measurementreceipt", "okforadmission"}


def _offline_errors(document, *, canonical=False, reference_date=None):
    """Check inline metadata, including site profiles. Never trust a nested receipt."""
    pending = [document]
    seen = set()
    while pending:
        block = pending.pop()
        if not isinstance(block, (dict, list)) or id(block) in seen:
            continue
        seen.add(id(block))
        if isinstance(block, list):
            pending.extend(block)
            continue
        # Public v1 delegates its normative checks. The offline adapter
        # must not mistake shadow evidence keys for absent metadata.
        if canonical and any(_shadow_key(key) for key in block):
            return ["ambiguous evidence or admission alias in canonical offline input"]
        if "measurement_receipt" in block or block.get("ok_for_admission", False) is not False:
            return ["offline simulation cannot verify observations or authorize admission"]
        allowed = _V1_OFFLINE if canonical else ("SIMULATED",)
        if canonical and block.get("kind") == "profile":
            allowed += (_V1_PROFILE_BASIS,)
        if "evidence_class" in block and block["evidence_class"] not in allowed:
            return ["unsupported evidence class in offline scenario or nested profile"]
        if canonical and "as_of" in block and not _valid_date(block["as_of"], reference_date):
            return ["canonical source date invalid or later than the UTC reference"]
        pending.extend(block.values())
    return []


def _canonical_v1(claim, log_dir, reference_date):
    """Validate the original v1 document. Never infer missing kit telemetry or pricing."""
    if {"schema_version", "capacity_summary", "cluster_identity"} & claim.keys() or claim.get("kind") != "claim":
        return ValidationResult("REFUSED", ["mixed or unsupported claim schema"])
    label = claim.get("evidence_class", "SIMULATED")
    if label not in _V1_OFFLINE:
        return ValidationResult("REFUSED", ["observation verification unavailable in this offline kit"])

    def refuse(errors):
        return ValidationResult("REFUSED", errors, evidence_class=label)

    if log_dir is not None:
        return refuse(["canonical v1 has no kit fixture logs to verify"])
    if reference_date is not None and type(reference_date) is not dt.date:
        return refuse(["reference_date must be a calendar date"])
    errors = _offline_errors(claim, canonical=True, reference_date=reference_date)
    if errors:
        return refuse(errors)
    try:
        from fabric import validate_fabric as shared

        profiles = shared.load_profiles(Path(shared.__file__).parent / "profiles")
        errors = shared.validate_claim(claim, profiles)
        if errors:
            return refuse(errors)
        # Only inspect referenced profiles. Do not change the validator's global
        # cutoff or reject a valid claim because an unrelated profile is newer.
        sites = [claim] if claim["single_fabric"] else claim["site_claims"]
        for site in sites:
            ref = site["fabric"]
            if isinstance(ref, str):
                errors = _offline_errors(profiles[ref], canonical=True, reference_date=reference_date)
                if errors:
                    return refuse(errors)
    except (ImportError, OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        return refuse(["canonical v1 validator or profiles unavailable or invalid"])
    return ValidationResult("CONTRACT_VALID", ["v1 contract only, no kit telemetry, pricing or admission"],
                            evidence_class=label)


def _valid_date(raw, reference_date):
    if not isinstance(raw, str) or not DATE_RE.fullmatch(raw):
        return False
    today = dt.datetime.now(dt.timezone.utc).date()
    if reference_date is not None and type(reference_date) is not dt.date:
        return False
    try:
        return dt.date.fromisoformat(raw) <= min(today, reference_date or today)
    except ValueError:
        return False


@lru_cache(maxsize=1)
def _scenario_schema():
    # The collector and validator ship with this local file, including in Docker.
    source = Path(__file__).parent / "schema" / "fabric-qualification.v1.1.schema.json"
    return json.loads(source.read_text(encoding="utf-8"))


def _scenario_field_error(value, spec, path="claim"):
    """Use the export schema's field names without requiring a JSON Schema engine.

    Validate only supplied fields here. An inline scenario can omit the generated
    verdict, and the collector computes its verdict *after* checking the inputs.
    """
    if spec.get("$ref") == "#/$defs/label":
        # Read the same scalar ranges as export validation, even when this
        # interpreter uses a different Unicode database.
        forbidden = _scenario_schema()["$defs"]["label"]["not"]["pattern"]
        if not isinstance(value, str) or not value.strip() or re.search(forbidden, value):
            return f"{path} must be nonblank printable single-line text"
    elif "properties" in spec:
        if value is None and "null" in spec["type"]:
            return None
        if not isinstance(value, dict):
            return f"{path} must be an object"
        for key, child in value.items():
            if not isinstance(key, str) or key not in spec["properties"]:
                return f"undeclared v1.1 field in {path}"
            error = _scenario_field_error(child, spec["properties"][key], f"{path}.{key}")
            if error:
                return error
    elif "items" in spec:
        if not isinstance(value, list):
            return f"{path} must be an array"
        for item in value:
            error = _scenario_field_error(item, spec["items"], f"{path}[]")
            if error:
                return error
    elif isinstance(value, (dict, list, tuple)):
        return f"{path} must be a scalar"
    elif spec.get("type") == "string" and not isinstance(value, str):
        return f"{path} must be a string"
    elif "enum" in spec and value not in spec["enum"]:
        return f"unsupported {path}"
    return None


def validate_claim(claim: dict[str, Any], log_dir: str | Path | None = None, *,
                   reference_date: dt.date | None = None) -> ValidationResult:
    """Check eligibility for simulation. A passing fixture cannot authorize admission."""
    refusals: list[str] = []
    degradations: list[str] = []
    warnings: list[str] = []

    if not isinstance(claim, dict):
        return ValidationResult("REFUSED", ["claim must be a JSON object"])

    if "schema" in claim:
        if claim.get("schema") != "fabric-qualification/v1":
            return ValidationResult("REFUSED", ["unsupported public schema"])
        return _canonical_v1(claim, log_dir, reference_date)

    try:
        field_error = _scenario_field_error(claim, _scenario_schema())
    except (OSError, ValueError, TypeError, KeyError, RecursionError, re.error):
        return ValidationResult("REFUSED", ["local v1.1 field schema unavailable or invalid"])
    if field_error:
        return ValidationResult("REFUSED", [field_error])
    limitations = claim.get("not_measured")
    if (not isinstance(limitations, list) or not limitations
            or any(not isinstance(note, str) or not note.strip() for note in limitations)):
        refusals.append("not_measured must list nonblank simulation limitations")
    if "measurement_level" in claim and claim["measurement_level"] not in (
            "none", "level1_single_leaf", "level2_multi_leaf"):
        refusals.append("unsupported measurement_level")
    if claim.get("schema_version") != "fabric-qualification/v1.1":
        refusals.append("unsupported internal schema_version")
    if "evidence_class" not in claim:
        refusals.append("missing SIMULATED evidence_class")
    refusals.extend(_offline_errors(claim))
    if not _valid_date(claim.get("as_of_date"), reference_date):
        refusals.append("as_of_date must be a real YYYY-MM-DD scenario date no later than the UTC reference")
    if not isinstance(claim.get("claim_id"), str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{3,127}", claim["claim_id"]):
        refusals.append("invalid claim_id")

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
    if type(raw_accels) is not int or not 1 <= raw_accels <= 10 ** 15:
        refusals.append("raw_accelerators must be a positive integer <= 1e15")
    if type(node_count) is not int or not 1 <= node_count <= 10 ** 15:
        refusals.append("node_count must be a positive integer <= 1e15")
    elif type(raw_accels) is int and node_count > raw_accels:
        refusals.append("more accelerator nodes than raw accelerators")

    for key in ("site_id", "cluster_name", "accelerator_model"):
        if not isinstance(ci.get(key), str) or not ci[key].strip():
            refusals.append(f"missing cluster_identity.{key}")
    inventory = ci.get("node_inventory")
    if inventory is not None and (not isinstance(inventory, list)
            or not all(isinstance(n, str) and n.strip() for n in inventory)
            or len(set(inventory)) != node_count or len(inventory) != node_count):
        refusals.append("node_inventory must identify every node exactly once")

    # Scale-up domain checks
    su = claim.get("scale_up")
    if not isinstance(su, dict):
        refusals.append("missing scale_up section")
    else:
        su_type = su.get("interconnect")
        domain = su.get("domain_size_accelerators")
        if type(domain) is not int or domain < 1 or (type(raw_accels) is int and domain > raw_accels):
            refusals.append("scale_up domain must be a positive integer within inventory")
        if not isinstance(su_type, str) or su_type not in QUALIFYING_SCALE_UP:
            refusals.append(f"non-qualifying scale_up interconnect for multi-accelerator node: {su_type!r}")
        refusals.extend(_check_finite_number(su.get("nominal_bw_gbps_per_accel"), "scale_up.nominal_bw_gbps_per_accel", 1.0))
        if su.get("measured_allreduce_busbw_gbps") is not None:
            refusals.extend(_check_finite_number(su.get("measured_allreduce_busbw_gbps"), "scale_up.measured_allreduce_busbw_gbps", 0.0))
        if type(su.get("rail_affinity_verified")) is not bool:
            refusals.append("rail_affinity_verified must be a boolean")
        elif su.get("rail_affinity_verified") is False:
            degradations.append("PCIe-to-NIC rail affinity failed the scenario check")

    # Scale-out fabric checks
    so = claim.get("scale_out")
    if not isinstance(so, dict):
        refusals.append("missing scale_out section")
    else:
        so_type = so.get("fabric_type")
        is_multi_node = type(node_count) is int and 1 < node_count <= 10 ** 15
        if not isinstance(so_type, str) or so_type not in QUALIFYING_SCALE_OUT:
            if is_multi_node:
                refusals.append(f"multi-node cluster ({node_count} nodes) has no qualifying scale-out fabric: {so_type!r}")
            else:
                refusals.append(f"no qualifying scale_out.fabric_type: {so_type!r}")
        bw = so.get("bw_gbps_per_accel")
        refusals.extend(_check_finite_number(bw, "scale_out.bw_gbps_per_accel", 100.0 if is_multi_node else 0.0))
        if not is_multi_node and bw == 0:
            refusals.append("scale_out.bw_gbps_per_accel must be positive")
        refusals.extend(_check_finite_number(so.get("oversubscription_ratio"), "scale_out.oversubscription_ratio", 1.0))
        if any(not isinstance(so.get(k), str) or not so[k].strip() for k in ("topology", "congestion_control")):
            refusals.append("scale_out.topology and scale_out.congestion_control must be declared")
        fd = so.get("failure_domains")
        if type(fd) is not int or not 1 <= fd <= 10 ** 15:
            refusals.append("scale_out.failure_domains must be a positive integer <= 1e15")
        if so.get("measured_bisection_busbw_gbps") is not None:
            refusals.extend(_check_finite_number(so.get("measured_bisection_busbw_gbps"), "scale_out.measured_bisection_busbw_gbps", 0.0))
        cong = so.get("rdma_congestion_ratio")
        if cong is not None:
            errors = _check_finite_number(cong, "scale_out.rdma_congestion_ratio")
            if errors:
                refusals.extend(errors)
            elif cong > 1:
                refusals.append("scale_out.rdma_congestion_ratio cannot exceed 1")
            elif cong > 0.10:
                degradations.append(
                    f"severe scale-out RDMA congestion/pause ratio ({cong:.1%} > 10% threshold)"
                )

    # Storage & checkpoint bandwidth checks
    ck = claim.get("checkpoint_storage")
    if not isinstance(ck, dict):
        refusals.append("missing checkpoint_storage section")
    else:
        refusals.extend(_check_finite_number(ck.get("nominal_bw_gbps_per_accel"), "checkpoint_storage.nominal_bw_gbps_per_accel", 0.1))
        if not isinstance(ck.get("storage_tier"), str) or not ck["storage_tier"].strip():
            refusals.append("checkpoint_storage.storage_tier is required")
        if type(ck.get("shared_with_collectives")) is not bool:
            refusals.append("checkpoint_storage.shared_with_collectives must be a boolean")
        m_ck = ck.get("measured_ckpt_under_contention_gbps_per_accel")
        if m_ck is not None:
            refusals.extend(_check_finite_number(m_ck, "checkpoint_storage.measured_ckpt_under_contention_gbps_per_accel", 0.0))
            nom_ck = ck.get("nominal_bw_gbps_per_accel", 0.0)
            if not _check_finite_number(nom_ck, "nominal", 0.1) and not _check_finite_number(m_ck, "checkpoint") and m_ck < 0.5 * nom_ck:
                degradations.append(
                    f"checkpoint-under-contention bandwidth ({m_ck:.2f} GB/s/accel) fell below 50% of nominal ({nom_ck:.2f} GB/s/accel)"
                )

    # Sustained thermal & straggler checks
    th = claim.get("thermal_and_stragglers", {})
    if not isinstance(th, dict):
        refusals.append("invalid thermal_and_stragglers")
    else:
        refusals.extend(_check_finite_number(th.get("sustained_burn_minutes", 0), "sustained_burn_minutes"))
        ratio = th.get("step_time_p99_p50_ratio")
        if ratio is not None:
            refusals.extend(_check_finite_number(ratio, "thermal_and_stragglers.step_time_p99_p50_ratio", 1.0))
            if not _check_finite_number(ratio, "ratio") and ratio > 1.15:
                degradations.append(f"straggler skew p99/p50={ratio:.2f} exceeds 1.15 limit")
        te = th.get("throttle_events", 0)
        if type(te) is not int or not 0 <= te <= 10 ** 15:
            refusals.append("throttle_events must be a non-negative integer <= 1e15")
        elif te > 0:
            degradations.append(f"scenario includes {te} thermal/power throttle events")

    # Capacity summary checks
    cs = claim.get("capacity_summary")
    if not isinstance(cs, dict):
        refusals.append("missing capacity_summary")
    else:
        refusals.extend(_check_finite_number(cs.get("effective_goodput_factor"), "capacity_summary.effective_goodput_factor", 0.0))
        egf = cs.get("effective_goodput_factor")
        if not _check_finite_number(egf, "factor") and not 0 < egf <= 1.0:
            refusals.append(f"effective_goodput_factor must be in (0, 1] (got {egf})")
        refusals.extend(_check_finite_number(cs.get("raw_price_per_accel_hour"), "capacity_summary.raw_price_per_accel_hour", 0.0))
        if cs.get("cost_per_useful_accel_hour") is not None:
            refusals.extend(_check_finite_number(cs.get("cost_per_useful_accel_hour"), "capacity_summary.cost_per_useful_accel_hour", 0.0))

        if type(cs.get("raw_accelerators")) is not int or cs["raw_accelerators"] != raw_accels:
            refusals.append("capacity_summary.raw_accelerators disagrees with physical inventory")
        if not isinstance(cs.get("currency"), str) or not re.fullmatch("[A-Z]{3}", cs["currency"]):
            refusals.append("invalid capacity_summary.currency")
        if not refusals:
            useful = round(raw_accels * egf, 2)
            if _check_finite_number(cs.get("useful_accelerators"), "useful") or cs["useful_accelerators"] != useful:
                refusals.append("useful_accelerators disagrees with inventory and goodput")
            if egf > 0 and cs.get("cost_per_useful_accel_hour") != round(cs["raw_price_per_accel_hour"] / egf, 4):
                refusals.append("cost_per_useful_accel_hour disagrees with price and goodput")

    refusals.extend(_fixture_errors(claim, log_dir))
    if claim.get("measurement_level") == "level1_single_leaf":
        warnings.append("level1_single_leaf simulation excludes multi-leaf congestion")
    warnings.append("SIMULATED preview only. No hardware observation or admission.")
    if log_dir is None:
        warnings.append("No fixture log directory supplied. File integrity was not checked.")

    if refusals:
        return ValidationResult("REFUSED", refusals, warnings)
    if degradations:
        return ValidationResult("DEGRADED", degradations, warnings)
    return ValidationResult("QUALIFIED", ["simulated fabric checks passed"], warnings)


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Validate a DIMAGGI fabric-qualification/v1.1 JSON claim.")
    ap.add_argument("claim_json", help="Path to qualification_claim.json")
    ap.add_argument("--log-dir", default=None, help="Directory containing raw logs for SHA-256 verification")
    args = ap.parse_args()

    try:
        with open(args.claim_json, "r", encoding="utf-8") as f:
            claim = json.load(f)
    except (OSError, ValueError, RecursionError):
        res = ValidationResult("REFUSED", ["cannot read claim as JSON"])
    else:
        res = validate_claim(claim, log_dir=args.log_dir)
    print(json.dumps(vars(res) | {"ok_for_admission": res.ok_for_admission}, indent=2))
    return 0 if res.status in ("QUALIFIED", "CONTRACT_VALID") else (2 if res.status == "DEGRADED" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
