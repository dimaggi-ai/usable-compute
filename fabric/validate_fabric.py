#!/usr/bin/env python3
"""Validate fabric-qualification/v1 documents: capacity means coherent clusters.

A capacity figure from any portfolio member is useful capacity only inside a
fabric that can carry its workload. This validator is the portfolio's shared
check (internal tracker #143). It is standard library
only and imports no member code.

It handles two document kinds:

* profile: a dated description of one fabric. It covers the scale-up domain,
  scale-out bandwidth per accelerator, oversubscription, the maximum number of
  accelerators on one fabric, storage and failure domains. Each required number
  needs a non-empty source and an ISO as_of date in provenance, no later than
  the reference date (today, or --as-of).
* claim: a capacity figure. It must name the fabric it assumes, either a profile
  id resolvable from --profiles or an inline profile. Its accelerator count must
  fit within that fabric, and a multi-site claim must not present itself as one
  fabric.

Usage:
  validate_fabric.py [--profiles DIR] [--as-of YYYY-MM-DD] DOC.json [DOC.json ...]
Exit 0 when every document is valid, 1 otherwise; prints a JSON report.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path

SCHEMA = "fabric-qualification/v1"
REQUIRED = (
    ("scale_up", "domain_size"),
    ("scale_up", "bandwidth_gbps_per_accelerator_unidirectional"),
    ("scale_out", "bandwidth_gbps_per_accelerator"),
    ("scale_out", "oversubscription"),
    ("scale_out", "max_accelerators_per_fabric"),
)
INTEGER = {"domain_size", "max_accelerators_per_fabric"}


def _num_errors(path, value):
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


# Dates after this are refused: provenance cannot be dated in the future. None means today (UTC).
# The CLI sets it with --as-of; library callers may set it for a scenario's own date.
REFERENCE_DATE = None


def _reference_date():
    return REFERENCE_DATE or dt.datetime.now(dt.timezone.utc).date()


def _date_ok(value):
    """An ISO date (YYYY-MM-DD) on or before the reference date."""
    try:
        return dt.date.fromisoformat(str(value)) <= _reference_date()
    except ValueError:
        return False


def validate_profile(doc):
    errors = []
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or doc.get("kind") != "profile":
        return [f"not a {SCHEMA} profile"]
    if not isinstance(doc.get("id"), str) or not doc["id"].strip():
        errors.append("id: must be a non-empty string")
    prov = doc.get("provenance")
    if not isinstance(prov, dict):
        return errors + ["provenance: missing"]
    for section, field in REQUIRED:
        path = f"{section}.{field}"
        block = doc.get(section)
        if not isinstance(block, dict) or field not in block:
            errors.append(f"{path}: missing")
            continue
        errors += _num_errors(path, block[field])
        entry = prov.get(path)
        if not isinstance(entry, dict):
            errors.append(f"provenance[{path}]: missing")
            continue
        if not isinstance(entry.get("source"), str) or not entry["source"].strip():
            errors.append(f"provenance[{path}].source: must be non-empty")
        if not _date_ok(entry.get("as_of")):
            errors.append(f"provenance[{path}].as_of: must be an ISO date, not after the reference date")
    storage = doc.get("storage")
    if not isinstance(storage, dict) or "checkpoint_bandwidth_gbps_per_accelerator" not in storage:
        errors.append("storage.checkpoint_bandwidth_gbps_per_accelerator: must be present (a number, or null with a note)")
    else:
        bw = storage["checkpoint_bandwidth_gbps_per_accelerator"]
        if bw is None:
            if not storage.get("note"):
                errors.append("storage: a null checkpoint bandwidth needs a note saying why")
        else:
            errors += _num_errors("storage.checkpoint_bandwidth_gbps_per_accelerator", bw)
            path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
            entry = prov.get(path)
            if not isinstance(entry, dict):
                errors.append(f"provenance[{path}]: missing (a stated checkpoint bandwidth needs a dated source)")
            else:
                if not isinstance(entry.get("source"), str) or not entry["source"].strip():
                    errors.append(f"provenance[{path}].source: must be non-empty")
                if not _date_ok(entry.get("as_of")):
                    errors.append(f"provenance[{path}].as_of: must be an ISO date, not after the reference date")
    if not isinstance(doc.get("failure_domains"), list) or not doc["failure_domains"]:
        errors.append("failure_domains: must be a non-empty list")
    return errors


# What a useful-capacity number measures. "unit" stays free text for people; "measure" is what is checked.
MEASURES = ("useful_accelerator_hours", "useful_accelerator_equivalents", "tokens_per_minute")
# Evidence classes a claim may carry. Production qualification is not something this validator can grant.
EVIDENCE_CLASSES = ("ASSUMPTION", "scenario", "SIMULATED", "EMULATED-MEASURED", "MEASURED")
NEEDS_RECEIPT = ("EMULATED-MEASURED", "MEASURED")
RECEIPT_FIELDS = ("source", "as_of", "cluster_id", "run_id")


def _check_measure(cap, value, acc):
    """Bind the number to a known measure and bound it by the accelerators claimed."""
    measure = cap.get("measure")
    if measure not in MEASURES:
        return [f"useful_capacity.measure: must be one of {MEASURES}"]
    if value is None or isinstance(acc, bool) or not isinstance(acc, int) or acc < 1:
        return []
    if measure == "useful_accelerator_equivalents" and value > acc:
        return [f"useful_capacity: {value:g} useful accelerator-equivalents exceeds the {acc} accelerators claimed"]
    if measure == "useful_accelerator_hours":
        h = cap.get("horizon_hours")
        if isinstance(h, bool) or not isinstance(h, (int, float)) or not math.isfinite(h) or h <= 0:
            return ["useful_capacity.horizon_hours: must be a finite number > 0 for useful_accelerator_hours"]
        if value > acc * h:
            return [f"useful_capacity: {value:g} useful accelerator-hours exceeds {acc} accelerators x {h:g} h"]
    return []


def _check_evidence(doc):
    """A caller cannot raise a claim's evidence class by naming it: measured classes need a receipt."""
    ev = doc.get("evidence_class", "SIMULATED")
    if not isinstance(ev, str) or ev not in EVIDENCE_CLASSES:
        return [f"evidence_class: {ev!r} is not one of {EVIDENCE_CLASSES}; production qualification "
                "cannot be granted by a schema validator"]
    if ev in NEEDS_RECEIPT:
        r = doc.get("measurement_receipt")
        if not isinstance(r, dict):
            return [f"evidence_class {ev}: needs a measurement_receipt with {RECEIPT_FIELDS}"]
        missing = [f for f in RECEIPT_FIELDS if not isinstance(r.get(f), str) or not r[f].strip()]
        if missing:
            return [f"measurement_receipt: missing {missing}"]
        if not _date_ok(r.get("as_of")):
            return ["measurement_receipt.as_of: must be an ISO date, not after the reference date"]
    return []


def validate_claim(doc, profiles):
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or doc.get("kind") != "claim":
        return [f"not a {SCHEMA} claim"]
    errors = []
    acc = doc.get("accelerators")
    if isinstance(acc, bool) or not isinstance(acc, int) or acc < 1:
        errors.append("accelerators: must be a positive integer")
    cap = doc.get("useful_capacity")
    if not isinstance(cap, dict) or not isinstance(cap.get("unit"), str):
        errors.append("useful_capacity: needs a value and a unit")
    else:
        v = cap.get("value")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            errors.append("useful_capacity.value: must be a finite number >= 0")
            v = None
        errors += _check_measure(cap, v, acc)
    errors += _check_evidence(doc)
    fabric = doc.get("fabric")
    if fabric is None:
        return errors + ["fabric: missing; a capacity claim without a fabric counts accelerators, not a coherent cluster"]
    if isinstance(fabric, str):
        profile = profiles.get(fabric)
        if profile is None:
            return errors + [f"fabric: profile {fabric!r} not found"]
    elif isinstance(fabric, dict):
        profile = fabric
        perr = validate_profile(profile)
        if perr:
            return errors + [f"fabric (inline): {e}" for e in perr]
    else:
        return errors + ["fabric: must be a profile id or an inline profile"]
    sites = doc.get("sites", 1)
    if isinstance(sites, bool) or not isinstance(sites, int) or sites < 1:
        errors.append("sites: must be a positive integer")
    elif sites > 1 and doc.get("single_fabric", True):
        errors.append("sites > 1: a multi-site inventory is not one fabric; set single_fabric false and qualify each site")
    if isinstance(acc, int) and not isinstance(acc, bool) and doc.get("single_fabric", True):
        limit = profile.get("scale_out", {}).get("max_accelerators_per_fabric")
        if isinstance(limit, int) and acc > limit:
            errors.append(f"accelerators {acc} exceed max_accelerators_per_fabric {limit}: not one coherent cluster")
    return errors


def load_profiles(directory):
    out = {}
    if directory:
        for p in sorted(Path(directory).glob("*.json")):
            doc = json.loads(p.read_text())
            if not validate_profile(doc):
                out[doc["id"]] = doc
    return out


def validate_document(doc, profiles):
    kind = doc.get("kind") if isinstance(doc, dict) else None
    if kind == "profile":
        return validate_profile(doc)
    if kind == "claim":
        return validate_claim(doc, profiles)
    return [f"kind must be 'profile' or 'claim' ({SCHEMA})"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profiles", default=str(Path(__file__).with_name("profiles")))
    ap.add_argument("--as-of", type=dt.date.fromisoformat, default=None,
                    help="reference date (YYYY-MM-DD); dates after it are refused. Default: today (UTC)")
    ap.add_argument("documents", nargs="+")
    args = ap.parse_args(argv)
    global REFERENCE_DATE
    REFERENCE_DATE = args.as_of
    profiles = load_profiles(args.profiles)
    report = {}
    for d in args.documents:
        try:
            doc = json.loads(Path(d).read_text())
        except (OSError, json.JSONDecodeError) as exc:
            report[d] = [f"unreadable: {exc}"]
            continue
        report[d] = validate_document(doc, profiles)
    ok = all(not e for e in report.values())
    print(json.dumps({"schema": SCHEMA, "passed": ok, "errors": {k: v for k, v in report.items() if v}}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
