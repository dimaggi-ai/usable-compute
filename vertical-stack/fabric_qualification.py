"""Shared fabric-qualification/v1 validator for DIMAGGI vertical-stack components.

Mirrors the normative fabric/validate_fabric.py contract from usable-compute#11
(schema 'fabric-qualification/v1') so vertical-stack works standalone before #11
merges and stays 100% compatible after merge.

Core rule: capacity means coherent clusters, not raw accelerators.
Unspecified, undated, multi-site, or oversized fabric inputs are REFUSED by default.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any, Mapping

SCHEMA = "fabric-qualification/v1"
REQUIRED = (
    ("scale_up", "domain_size"),
    ("scale_up", "bandwidth_gbps_per_accelerator_unidirectional"),
    ("scale_out", "bandwidth_gbps_per_accelerator"),
    ("scale_out", "oversubscription"),
    ("scale_out", "max_accelerators_per_fabric"),
)
INTEGER = {"domain_size", "max_accelerators_per_fabric"}

# Dates after this are refused: provenance cannot be dated in the future.
# None means today (UTC), matching usable-compute#11@40940f7.
REFERENCE_DATE: dt.date | None = None
_STRICT_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _num_errors(path: str, value: Any) -> list[str]:
    field = path.split(".")[-1]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return [f"{path}: must be a number"]
    if not math.isfinite(value):
        return [f"{path}: must be finite"]
    if field in INTEGER and (value != int(value) or value < 1):
        return [f"{path}: must be a positive integer"]
    if field == "oversubscription":
        return [] if value >= 1 else [f"{path}: must be >= 1 (1:N)"]
    return [] if value > 0 else [f"{path}: must be > 0"]


def _resolve_reference_date(reference_date: dt.date | str | None = None) -> dt.date:
    if reference_date is None:
        return REFERENCE_DATE or dt.datetime.now(dt.timezone.utc).date()
    if isinstance(reference_date, dt.datetime):
        return reference_date.date()
    if isinstance(reference_date, dt.date):
        return reference_date
    if isinstance(reference_date, str) and _STRICT_DATE.fullmatch(reference_date):
        return dt.date.fromisoformat(reference_date)
    raise ValueError("reference_date must be a datetime.date or strict YYYY-MM-DD string")


def _date_ok(value: Any, *, reference_date: dt.date | str | None = None) -> bool:
    """A strict YYYY-MM-DD string on or before the reference date (default UTC today)."""
    if not isinstance(value, str) or not _STRICT_DATE.fullmatch(value):
        return False
    try:
        return dt.date.fromisoformat(value) <= _resolve_reference_date(reference_date)
    except ValueError:
        return False


def validate_profile(doc: Any, *, reference_date: dt.date | str | None = None) -> list[str]:
    """Validate a fabric-qualification/v1 profile document."""
    ref_date = _resolve_reference_date(reference_date)
    errors: list[str] = []
    if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA or doc.get("kind") != "profile":
        return [f"not a {SCHEMA} profile"]
    if not isinstance(doc.get("id"), str) or not doc["id"].strip():
        errors.append("id: must be a non-empty string")
    prov = doc.get("provenance")
    if not isinstance(prov, Mapping):
        return errors + ["provenance: missing"]
    checked_paths: set[str] = set()
    for section, field in REQUIRED:
        path = f"{section}.{field}"
        checked_paths.add(path)
        block = doc.get(section)
        if not isinstance(block, Mapping) or field not in block:
            errors.append(f"{path}: missing")
            continue
        errors += _num_errors(path, block[field])
        entry = prov.get(path)
        if not isinstance(entry, Mapping):
            errors.append(f"provenance[{path}]: missing")
            continue
        if not isinstance(entry.get("source"), str) or not entry["source"].strip():
            errors.append(f"provenance[{path}].source: must be non-empty")
        if not _date_ok(entry.get("as_of"), reference_date=ref_date):
            errors.append(
                f"provenance[{path}].as_of: must be an ISO date, not after the reference date"
            )
    for path, entry in prov.items():
        if path in checked_paths:
            continue
        if isinstance(entry, Mapping) and "as_of" in entry:
            if not _date_ok(entry.get("as_of"), reference_date=ref_date):
                errors.append(
                    f"provenance[{path}].as_of: must be an ISO date, not after the reference date"
                )
    storage = doc.get("storage")
    if not isinstance(storage, Mapping) or "checkpoint_bandwidth_gbps_per_accelerator" not in storage:
        errors.append(
            "storage.checkpoint_bandwidth_gbps_per_accelerator: must be present (a number, or null with a note)"
        )
    else:
        bw = storage["checkpoint_bandwidth_gbps_per_accelerator"]
        if bw is None:
            if not storage.get("note"):
                errors.append("storage: a null checkpoint bandwidth needs a note saying why")
        else:
            errors += _num_errors("storage.checkpoint_bandwidth_gbps_per_accelerator", bw)
    fdoms = doc.get("failure_domains")
    if (
        not isinstance(fdoms, (list, tuple))
        or not fdoms
        or any(not isinstance(fd, str) or not fd.strip() for fd in fdoms)
    ):
        errors.append("failure_domains: must be a non-empty list")
    return errors


def validate_claim(
    doc: Any,
    profiles: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    reference_date: dt.date | str | None = None,
) -> list[str]:
    """Validate a fabric-qualification/v1 claim document."""
    ref_date = _resolve_reference_date(reference_date)
    if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA or doc.get("kind") != "claim":
        return [f"not a {SCHEMA} claim"]
    errors: list[str] = []
    acc = doc.get("accelerators")
    if isinstance(acc, bool) or not isinstance(acc, int) or acc < 1:
        errors.append("accelerators: must be a positive integer")
    cap = doc.get("useful_capacity")
    if not isinstance(cap, Mapping) or not isinstance(cap.get("unit"), str):
        errors.append("useful_capacity: needs a value and a unit")
    else:
        v = cap.get("value")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            errors.append("useful_capacity.value: must be a finite number >= 0")
    fabric = doc.get("fabric")
    if fabric is None:
        return errors + [
            "fabric: missing; a capacity claim without a fabric counts accelerators, not a coherent cluster"
        ]
    if isinstance(fabric, str):
        profile = (profiles or {}).get(fabric)
        if profile is None:
            return errors + [f"fabric: profile {fabric!r} not found"]
    elif isinstance(fabric, Mapping):
        profile = fabric
        perr = validate_profile(profile, reference_date=ref_date)
        if perr:
            return errors + [f"fabric (inline): {e}" for e in perr]
    else:
        return errors + ["fabric: must be a profile id or an inline profile"]
    sites = doc.get("sites", 1)
    if isinstance(sites, bool) or not isinstance(sites, int) or sites < 1:
        errors.append("sites: must be a positive integer")
    elif sites > 1 and doc.get("single_fabric", True):
        errors.append(
            "sites > 1: a multi-site inventory is not one fabric; set single_fabric false and qualify each site"
        )
    if isinstance(acc, int) and not isinstance(acc, bool) and doc.get("single_fabric", True):
        limit = profile.get("scale_out", {}).get("max_accelerators_per_fabric")
        if isinstance(limit, int) and acc > limit:
            errors.append(
                f"accelerators {acc} exceed max_accelerators_per_fabric {limit}: not one coherent cluster"
            )
    return errors


def require_qualified_fabric(
    fabric_profile: Any,
    *,
    accelerators: int | None = None,
    sites: int = 1,
    single_fabric: bool = True,
    reference_date: dt.date | str | None = None,
) -> Mapping[str, Any]:
    """Fail-closed gate requiring an explicit valid fabric-qualification/v1 profile.

    Refuses None, missing/undated/future-dated provenance, multi-site claims (sites > 1 or
    single_fabric=False), or accelerator counts exceeding max_accelerators_per_fabric.
    """
    ref_date = _resolve_reference_date(reference_date)
    if fabric_profile is None or not isinstance(fabric_profile, Mapping):
        raise ValueError(
            "Refused: explicit fabric-qualification/v1 profile is required; "
            "ID-only or unspecified clusters are refused by default."
        )
    if single_fabric is not True:
        raise ValueError(
            "Refused: single_fabric must be True; multi-site or disconnected inventory "
            "is not one coherent fabric."
        )
    if isinstance(sites, bool) or not isinstance(sites, int) or sites != 1:
        raise ValueError(
            f"Refused: multi-site inventory (sites={sites!r}) is not one coherent fabric."
        )
    errors = validate_profile(fabric_profile, reference_date=ref_date)
    if errors:
        raise ValueError("Refused (fabric-qualification/v1): " + "; ".join(errors))
    if accelerators is not None:
        claim_doc = {
            "schema": SCHEMA,
            "kind": "claim",
            "accelerators": accelerators,
            "useful_capacity": {"value": float(accelerators), "unit": "accelerators"},
            "fabric": dict(fabric_profile),
            "sites": sites,
            "single_fabric": True,
        }
        claim_errors = validate_claim(claim_doc, reference_date=ref_date)
        if claim_errors:
            raise ValueError("Refused (fabric-qualification/v1 claim): " + "; ".join(claim_errors))
    return fabric_profile


def make_reference_fabric_profile(
    profile_id: str = "hgx-h200-ndr-400g",
    *,
    scale_out_technology: str = "infiniband_ndr",
    scale_out_bw_gbps: float = 400.0,
    oversubscription: float = 1.0,
    max_accelerators: int = 16384,
    domain_size: int = 8,
    scale_up_bw_gbps: float = 3600.0,
    checkpoint_bw_gbps: float | None = 32.0,
    failure_domains: tuple[str, ...] = ("fd-1", "fd-2", "fd-3", "fd-4"),
    as_of: str = "2026-12-10",
) -> dict[str, Any]:
    """Explicit helper for demos/tests to construct a dated fabric-qualification/v1 profile."""
    return {
        "schema": SCHEMA,
        "kind": "profile",
        "id": profile_id,
        "evidence_class": "SIMULATED",
        "scale_up": {
            "technology": "NVLink4_NVSwitch",
            "domain_size": domain_size,
            "bandwidth_gbps_per_accelerator_unidirectional": scale_up_bw_gbps,
        },
        "scale_out": {
            "technology": scale_out_technology,
            "bandwidth_gbps_per_accelerator": scale_out_bw_gbps,
            "oversubscription": oversubscription,
            "topology": "rail_optimized_fat_tree",
            "max_accelerators_per_fabric": max_accelerators,
        },
        "storage": {
            "checkpoint_bandwidth_gbps_per_accelerator": checkpoint_bw_gbps,
            **({"note": "No checkpoint storage attached."} if checkpoint_bw_gbps is None else {}),
        },
        "failure_domains": list(failure_domains),
        "provenance": {
            "scale_up.domain_size": {
                "source": "NVIDIA HGX H200 SXM Datasheet (8-way NVSwitch)",
                "as_of": as_of,
                "basis": "datasheet",
            },
            "scale_up.bandwidth_gbps_per_accelerator_unidirectional": {
                "source": "NVIDIA HGX H200 SXM Datasheet (900 GB/s bidir = 3,600 Gbps unidir)",
                "as_of": as_of,
                "basis": "datasheet",
            },
            "scale_out.bandwidth_gbps_per_accelerator": {
                "source": f"Reference fabric {scale_out_technology} {scale_out_bw_gbps:g} Gbps/accel",
                "as_of": as_of,
                "basis": "reference_architecture",
            },
            "scale_out.oversubscription": {
                "source": f"Reference fabric 1:{oversubscription:g} oversubscription",
                "as_of": as_of,
                "basis": "reference_architecture",
            },
            "scale_out.max_accelerators_per_fabric": {
                "source": "Single-site coherent fabric scale-out ceiling",
                "as_of": as_of,
                "basis": "reference_architecture",
            },
        },
    }
