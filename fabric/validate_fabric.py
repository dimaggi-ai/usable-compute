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
* claim: a capacity figure. It states `sites` and a boolean `single_fabric`.
  A single-fabric claim names the fabric it assumes, either a profile id
  resolvable from --profiles or an inline profile, and its accelerator count
  must fit within that fabric. A multi-site claim (`single_fabric` false) never
  presents itself as one fabric: it carries one sub-claim per site in
  `site_claims`, and each site is checked as its own fabric.
* workload requirements (fabric-qualification/v1 workload contract, version 1,
  dimaggi-cto decision on internal tracker #150): a claim that carries the
  `workload_requirements` key, with any value, is also checked against the
  workload's needs by `check_workload_requirements`. See fabric/README.md and
  fabric/conformance/workload_requirements.json.

Usage:
  validate_fabric.py [--profiles DIR] [--as-of YYYY-MM-DD] DOC.json [DOC.json ...]
Exit 0 when every input is readable and every document is valid, 1 otherwise.
Prints a JSON report.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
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


# Any number whose magnitude exceeds this is refused, never converted: 10**400 would raise OverflowError.
MAX_MAGNITUDE = 10 ** 15


def _is_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _too_big(value):
    """True for |value| > 10**15 or infinity. Safe for arbitrarily large integers; False for NaN."""
    return abs(value) > MAX_MAGNITUDE


def _num_errors(path, value):
    field = path.split(".")[-1]
    if not _is_number(value):
        return [f"{path}: must be a number"]
    if _too_big(value):
        return [f"{path}: magnitude must not exceed 1e15"]
    if not math.isfinite(value):
        return [f"{path}: must be finite"]
    if field in INTEGER and (not isinstance(value, int) or value < 1):
        return [f"{path}: must be a positive integer (an integer, not {value!r})"]
    if field == "oversubscription":
        return [] if value >= 1 else [f"{path}: must be >= 1 (1:N)"]
    return [] if value > 0 else [f"{path}: must be > 0"]


# Dates after this are refused: provenance cannot be dated in the future. None means today (UTC).
# The CLI sets it with --as-of; library callers may set it for a scenario's own date.
REFERENCE_DATE = None


def _reference_date():
    today = dt.datetime.now(dt.timezone.utc).date()
    return min(REFERENCE_DATE, today) if REFERENCE_DATE is not None else today


_STRICT_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _date_ok(value):
    """A strict YYYY-MM-DD string on or before the reference date.

    date.fromisoformat alone also accepts 20240731 and 2024-W01 on Python 3.11+.
    """
    if not isinstance(value, str) or not _STRICT_DATE.fullmatch(value):
        return False
    try:
        return dt.date.fromisoformat(value) <= _reference_date()
    except ValueError:
        return False


def _parse_reference_date(value):
    error = "use YYYY-MM-DD on or before today (UTC)"
    try:
        day = dt.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(error) from exc
    if day.isoformat() != value or day > dt.datetime.now(dt.timezone.utc).date():
        raise argparse.ArgumentTypeError(error)
    return day


def _source_errors(path, entry):
    errors = []
    if not isinstance(entry.get("source"), str) or not entry["source"].strip():
        errors.append(f"provenance[{path}].source: must be non-empty")
    if not _date_ok(entry.get("as_of")):
        errors.append(f"provenance[{path}].as_of: must be an ISO date, not after the reference date")
    return errors


def _is_profile(doc):
    return isinstance(doc, dict) and doc.get("schema") == SCHEMA and doc.get("kind") == "profile"


def _profile_site_errors(profile):
    """Only the claim declares sites. Leave provenance and extension metadata alone."""
    errors = []
    for section in (None, "scale_up", "scale_out", "storage"):
        block = profile if section is None else profile.get(section)
        if not isinstance(block, dict):
            continue
        for key in ("sites", "single_fabric", "site_claims"):
            if key in block:
                path = f"{section}.{key}" if section else key
                errors.append(f"{path}: belongs on a claim because a profile describes one fabric")
    return errors


def validate_profile(doc):
    if not _is_profile(doc):
        return [f"not a {SCHEMA} profile"]
    errors = _profile_site_errors(doc)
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
        errors += _source_errors(path, entry)
    checked = {f"{section}.{field}" for section, field in REQUIRED}
    storage = doc.get("storage")
    if not isinstance(storage, dict) or "checkpoint_bandwidth_gbps_per_accelerator" not in storage:
        errors.append("storage.checkpoint_bandwidth_gbps_per_accelerator: must be present (a number, or null with a note)")
    else:
        bw = storage["checkpoint_bandwidth_gbps_per_accelerator"]
        if bw is None:
            if not isinstance(storage.get("note"), str) or not storage["note"].strip():
                errors.append("storage: a null checkpoint bandwidth needs a note saying why")
        else:
            errors += _num_errors("storage.checkpoint_bandwidth_gbps_per_accelerator", bw)
            path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
            entry = prov.get(path)
            if not isinstance(entry, dict):
                errors.append(f"provenance[{path}]: missing (a stated checkpoint bandwidth needs a dated source)")
            else:
                errors += _source_errors(path, entry)
            checked.add(path)
    # Additional dated sources can affect the oldest date reported by consumers.
    for path, entry in prov.items():
        if not isinstance(path, str):
            errors.append("provenance: keys must be strings")
        elif path not in checked and isinstance(entry, dict) and "as_of" in entry:
            errors += _source_errors(path, entry)
    domains = doc.get("failure_domains")
    if not isinstance(domains, list) or not domains:
        errors.append("failure_domains: must be a non-empty list")
    elif any(not isinstance(d, str) or not d.strip() for d in domains):
        errors.append("failure_domains: entries must be non-blank strings")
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
    if value is None or not _int_in(acc, 1):
        return []
    if measure == "useful_accelerator_equivalents" and value > acc:
        return [f"useful_capacity: {value:g} useful accelerator-equivalents exceeds the {acc} accelerators claimed"]
    if measure == "useful_accelerator_hours":
        h = cap.get("horizon_hours")
        if not _is_number(h) or _too_big(h) or not math.isfinite(h) or h <= 0:
            return ["useful_capacity.horizon_hours: must be a finite number > 0 for useful_accelerator_hours"]
        if value > acc * h:
            return [f"useful_capacity: {value:g} useful accelerator-hours exceeds {acc} accelerators x {h:g} h"]
    return []


def _check_evidence(doc):
    """A caller cannot raise a claim's evidence class by naming it: measured classes need a receipt."""
    ev = doc.get("evidence_class", "SIMULATED")
    if not isinstance(ev, str) or ev not in EVIDENCE_CLASSES:
        return [f"evidence_class: must be a string in {EVIDENCE_CLASSES}; production qualification "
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


# ---------------------------------------------------------------------------
# Workload requirements: fabric-qualification/v1 workload contract, version 1
# (dimaggi-cto decision on internal tracker #150). This module is the normative
# implementation; fabric/conformance/workload_requirements.json is the case table
# every implementation must pass. A change to either is a version 2 decision.
# ---------------------------------------------------------------------------
WORKLOAD_CONTRACT_VERSION = 1
REQUIRED_REQUIREMENTS = ("min_scale_up_domain", "min_scale_out_gbps_per_accel", "min_checkpoint_gbps_per_accel")
OPTIONAL_REQUIREMENTS = ("max_oversubscription",)
FABRIC_KEYS = ("scale_up_domain", "scale_out_gbps_per_accel", "oversubscription", "checkpoint_gbps_per_accel")
# Reason codes, in the order they are tested: the first match wins.
REASON_CODES = ("empty_requirements", "bad_value", "unknown_key", "missing_key", "fabric_invalid",
                "checkpoint_null", "scale_up_domain", "scale_out", "checkpoint", "oversubscription_limit")


def fabric_view(profile):
    """The four fabric values a workload check reads, copied raw from a profile.

    No conversion and no default: a value missing from the profile is absent here,
    which check_workload_requirements refuses as fabric_invalid. A profile with
    claim-only site fields has no single-fabric view.
    """
    if not isinstance(profile, dict) or _profile_site_errors(profile):
        return {}
    out = {}
    for key, (section, field) in zip(FABRIC_KEYS, (
            ("scale_up", "domain_size"),
            ("scale_out", "bandwidth_gbps_per_accelerator"),
            ("scale_out", "oversubscription"),
            ("storage", "checkpoint_bandwidth_gbps_per_accelerator"))):
        block = profile.get(section)
        if isinstance(block, dict) and field in block:
            out[key] = block[field]
    return out


def _finite_in(value, low, strict=False):
    """A non-boolean number with |value| <= 1e15, finite, and >= low (> low when strict)."""
    if not _is_number(value) or _too_big(value) or not math.isfinite(value):
        return False
    return value > low if strict else value >= low


def _int_in(value, low):
    return isinstance(value, int) and not isinstance(value, bool) and not _too_big(value) and value >= low


def _requirements_error(req):
    """(reason_code, detail) for requirements that are unusable on any fabric, else None."""
    if req is None or (isinstance(req, dict) and not req):
        return "empty_requirements", "a workload must state its requirements"
    if not isinstance(req, dict):
        return "bad_value", "workload_requirements must be an object"
    checks = {
        "min_scale_up_domain": (lambda v: _int_in(v, 1), "an integer >= 1"),
        "min_scale_out_gbps_per_accel": (lambda v: _finite_in(v, 0), "a finite number >= 0"),
        "min_checkpoint_gbps_per_accel": (lambda v: _finite_in(v, 0), "a finite number >= 0"),
        "max_oversubscription": (lambda v: _finite_in(v, 1), "a finite number >= 1"),
    }
    for key, (ok, want) in checks.items():
        if key in req and not ok(req[key]):
            return "bad_value", f"{key} must be {want} (not a boolean, magnitude <= 1e15)"
    if any(not isinstance(k, str) for k in req):
        return "unknown_key", "requirement keys must be strings"
    unknown = sorted(k for k in req if k not in REQUIRED_REQUIREMENTS + OPTIONAL_REQUIREMENTS)
    if unknown:
        return "unknown_key", f"unknown requirement keys {unknown}"
    missing = [k for k in REQUIRED_REQUIREMENTS if k not in req]
    if missing:
        return "missing_key", f"missing requirement keys {missing}"
    return None


def _workload_check(fabric, req):
    """(qualifies, reason_code, detail). See check_workload_requirements."""
    err = _requirements_error(req)
    if err:
        return (False,) + err
    if not isinstance(fabric, dict) or set(fabric) != set(FABRIC_KEYS):
        return False, "fabric_invalid", f"fabric must have exactly the keys {list(FABRIC_KEYS)}"
    ckpt = fabric["checkpoint_gbps_per_accel"]
    if not (_int_in(fabric["scale_up_domain"], 1) and _finite_in(fabric["scale_out_gbps_per_accel"], 0, strict=True)
            and _finite_in(fabric["oversubscription"], 1)
            and (ckpt is None or _finite_in(ckpt, 0, strict=True))):
        return False, "fabric_invalid", "a fabric value is missing, of the wrong type or out of range"
    if ckpt is None:
        return False, "checkpoint_null", "the fabric states no checkpoint bandwidth; no workload qualifies on it"
    domain, so, over = fabric["scale_up_domain"], fabric["scale_out_gbps_per_accel"], fabric["oversubscription"]
    if domain < req["min_scale_up_domain"]:
        return False, "scale_up_domain", f"scale-up domain {domain} < required {req['min_scale_up_domain']}"
    if so / over < req["min_scale_out_gbps_per_accel"]:
        return False, "scale_out", (f"scale-out {so:g} / oversubscription {over:g} = {so / over:g} Gbps per accelerator"
                                    f" < required {req['min_scale_out_gbps_per_accel']:g}")
    if ckpt < req["min_checkpoint_gbps_per_accel"]:
        return False, "checkpoint", f"checkpoint {ckpt:g} Gbps per accelerator < required {req['min_checkpoint_gbps_per_accel']:g}"
    if "max_oversubscription" in req and over > req["max_oversubscription"]:
        return False, "oversubscription_limit", f"oversubscription {over:g} > limit {req['max_oversubscription']:g}"
    return True, None, ""


def check_workload_requirements(fabric, requirements):
    """Can this fabric carry this workload? Returns (qualifies, reason_code); reason_code is None on success.

    fabric: exactly the keys FABRIC_KEYS (see fabric_view). requirements: the three
    required keys plus optional max_oversubscription, with no defaults. Every bound
    is inclusive; scale-out is compared after dividing by oversubscription. Never raises.
    """
    qualifies, code, _ = _workload_check(fabric, requirements)
    return qualifies, code


# Keys a site sub-claim may carry. workload_requirements is stated once, at the top level.
SITE_CLAIM_KEYS = ("site", "fabric", "accelerators", "note")


def _resolve_fabric(fabric, profiles, where):
    """(profile, errors) for a profile id or an inline profile."""
    if fabric is None:
        return None, [f"{where}: missing; a capacity claim without a fabric counts accelerators, not a coherent cluster"]
    if isinstance(fabric, str):
        profile = profiles.get(fabric)
        if profile is None:
            return None, [f"{where}: profile {fabric!r} not found"]
        label = f"{where} (profile {fabric!r})"
    elif isinstance(fabric, dict):
        profile, label = fabric, f"{where} (inline)"
    else:
        return None, [f"{where}: must be a profile id or an inline profile"]
    # Library callers may supply a mapping directly instead of calling load_profiles.
    perr = validate_profile(profile)
    if perr:
        return None, [f"{label}: {e}" for e in perr]
    if isinstance(fabric, str) and profile["id"] != fabric:
        return None, [f"{label}: id does not match the requested fabric"]
    return profile, []


def _size_errors(acc, profile, where):
    limit = profile["scale_out"]["max_accelerators_per_fabric"]
    if _int_in(acc, 1) and acc > limit:
        return [f"{where}accelerators {acc} exceed max_accelerators_per_fabric {limit}: not one coherent cluster"]
    return []


def _site_claims(doc, acc, sites, profiles):
    """Validate a multi-site claim's per-site sub-claims. Returns (errors, [(site_id, profile)], carries_key)."""
    errors, fabrics, carries = [], [], []
    subs = doc.get("site_claims")
    if not isinstance(subs, list) or not subs:
        return ["site_claims: a multi-site claim (single_fabric false) needs one sub-claim per site"], [], []
    if isinstance(sites, int) and len(subs) != sites:
        errors.append(f"site_claims: {len(subs)} sub-claims for sites {sites}")
    seen, total = set(), 0
    for i, sub in enumerate(subs):
        where = f"site_claims[{i}]"
        if not isinstance(sub, dict):
            errors.append(f"{where}: must be an object")
            fabrics.append((where, None))
            continue
        if "workload_requirements" in sub:
            carries.append(i)
        extra = sorted(k if isinstance(k, str) else "<non-string>" for k in sub
                       if k not in SITE_CLAIM_KEYS and k != "workload_requirements")
        if extra:
            errors.append(f"{where}: unknown keys {extra}")
        site = sub.get("site")
        if not isinstance(site, str) or not site.strip():
            errors.append(f"{where}.site: must be a non-empty string")
            site = where
        elif site in seen:
            errors.append(f"{where}.site: duplicate site {site!r}")
        seen.add(site)
        sacc = sub.get("accelerators")
        if not _int_in(sacc, 1):
            errors.append(f"{where}.accelerators: must be a positive integer")
        else:
            total += sacc
        profile, ferr = _resolve_fabric(sub.get("fabric"), profiles, f"{where}.fabric")
        errors += ferr
        if profile is not None:
            errors += _size_errors(sacc, profile, f"{where} (site {site!r}): ")
        # Keep unresolved sites in claim order. fabric_view(None) fails with fabric_invalid.
        fabrics.append((site, profile))
    if _int_in(acc, 1) and not errors and total != acc:
        errors.append(f"site_claims: site accelerators sum to {total}, not the claimed {acc}")
    return errors, fabrics, carries


def _workload_errors(doc, fabrics):
    """Errors from the workload check. Each error string starts with its reason code."""
    req = doc["workload_requirements"]
    err = _requirements_error(req)
    if err:
        return [f"{err[0]}: workload_requirements: {err[1]}"]
    for site, profile in fabrics:
        qualifies, code, detail = _workload_check(fabric_view(profile), req)
        if not qualifies:
            where = f"site {site!r}: " if site is not None else ""
            return [f"{code}: workload_requirements: {where}{detail}"]
    return []


def validate_claim(doc, profiles):
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or doc.get("kind") != "claim":
        return [f"not a {SCHEMA} claim"]
    errors = []
    acc = doc.get("accelerators")
    if not _int_in(acc, 1):
        errors.append("accelerators: must be a positive integer")
    cap = doc.get("useful_capacity")
    if not isinstance(cap, dict) or not isinstance(cap.get("unit"), str):
        errors.append("useful_capacity: needs a value and a unit")
    else:
        v = cap.get("value")
        if not _finite_in(v, 0):
            errors.append("useful_capacity.value: must be a finite number >= 0 (magnitude <= 1e15)")
            v = None
        errors += _check_measure(cap, v, acc)
    errors += _check_evidence(doc)
    sites, single = doc.get("sites"), doc.get("single_fabric")
    if not _int_in(sites, 1):
        errors.append("sites: required, a positive integer")
        sites = None
    fabrics, carries = [], []
    if not isinstance(single, bool):
        errors.append("single_fabric: required, a boolean (true for one fabric; false for a multi-site claim with site_claims)")
    elif single:
        if sites is not None and sites > 1:
            errors.append("sites > 1: a multi-site inventory is not one fabric; set single_fabric false and qualify each site in site_claims")
        if "site_claims" in doc:
            errors.append("site_claims: only a multi-site claim (single_fabric false) carries site_claims")
        profile, ferr = _resolve_fabric(doc.get("fabric"), profiles, "fabric")
        errors += ferr
        if profile is not None:
            errors += _size_errors(acc, profile, "")
        fabrics = [(None, profile)]
    else:
        if "fabric" in doc:
            errors.append("fabric: a multi-site claim names one fabric per site in site_claims, not one top-level fabric")
        serr, fabrics, carries = _site_claims(doc, acc, sites, profiles)
        errors += serr
    if carries:
        # Refused whether or not the top-level claim states requirements, and before they are checked.
        errors.insert(0, f"unknown_key: site_claims[{carries[0]}] carries its own workload_requirements;"
                         " a multi-site claim states them once, at the top level")
    elif "workload_requirements" in doc:
        # Report the contract reason first, preserving the underlying claim diagnostics.
        errors = _workload_errors(doc, fabrics) + errors
    return errors


def _read_files(paths, report):
    """Yield decoded documents. Only CLI batches collect errors and continue."""
    for path in paths:
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            if report is None:
                raise
            report[str(path)] = [f"unreadable: {str(exc)[:240]}"]
            continue
        yield path, doc


def _load_profiles(directory, report):
    if not directory:
        return {}
    if report is None:
        paths = sorted(Path(directory).glob("*.json"))
    else:
        # glob can silently omit an unreadable directory. The CLI must report it.
        try:
            paths = sorted(p for p in Path(directory).iterdir() if p.match("*.json"))
        except OSError as exc:
            report[str(directory)] = [f"unreadable: {str(exc)[:240]}"]
            return {}
    profiles = {}
    for _, doc in _read_files(paths, report):
        if not validate_profile(doc):
            profiles[doc["id"]] = doc
        elif (report is not None and _is_profile(doc) and isinstance(doc.get("id"), str)
              and _profile_site_errors(doc)):
            # CLI only: let _resolve_fabric report the offending fields if selected.
            # Never displace a valid entry or return an invalid one to load_profiles callers.
            profiles.setdefault(doc["id"], doc)
    return profiles


def load_profiles(directory):
    """Index valid profiles. File read and decoding errors propagate to the caller."""
    return _load_profiles(directory, None)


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
    ap.add_argument("--as-of", type=_parse_reference_date, default=None,
                    help="cutoff date in YYYY-MM-DD format, at most today (UTC)")
    ap.add_argument("documents", nargs="+")
    args = ap.parse_args(argv)
    global REFERENCE_DATE
    previous = REFERENCE_DATE
    REFERENCE_DATE = args.as_of
    try:
        return _validate_files(args)
    finally:
        REFERENCE_DATE = previous


def _validate_files(args):
    report = {}
    profiles = _load_profiles(args.profiles, report)
    for path, doc in _read_files(args.documents, report):
        errors = validate_document(doc, profiles)
        if errors:
            report.setdefault(str(path), errors)
    ok = not report
    print(json.dumps({"schema": SCHEMA, "passed": ok, "errors": report}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
