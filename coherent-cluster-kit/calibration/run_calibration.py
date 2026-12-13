#!/usr/bin/env python3
"""Free Calibration Harness (Step 5 of the 90-day coherent-cluster plan).

Evaluates DIMAGGI's actual reliability-economics@16ff30c8 and network-vs-more-gpus@59b1d716
models against dated public measured anchors (Meta Llama 3 arXiv:2407.21783) using a
pre-registered relative-error band (<= 15.0%) without retroactive parameter tuning.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

REPORT_SCHEMA = "dimaggi-calibration-report/v2"
REPOS_BASE = os.environ.get("DIMAGGI_INFRA_REPOS_BASE", "..")


def _add_repo_paths() -> None:
    rel_path = os.path.join(REPOS_BASE, "reliability-economics")
    net_path = os.path.join(REPOS_BASE, "network-vs-more-gpus", "src")
    for p in (rel_path, net_path):
        if p not in sys.path:
            sys.path.insert(0, p)


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        if math.isfinite(value):
            return value
    except OverflowError:
        pass
    raise ValueError(f"{name} must be a finite number")


def _network_diagnostics(ledger: Any) -> dict[str, float]:
    """Time components are accelerator-seconds. Only productive / total is a fraction."""
    total = _finite_number(ledger.total, "total")
    if total <= 0:
        raise ValueError("total accelerator-seconds must be positive")
    components = {}
    for name in ("productive", "blocked_comm", "blocked_bubble"):
        seconds = _finite_number(getattr(ledger, name), name)
        if not 0 <= seconds <= total:
            raise ValueError(f"{name} accelerator-seconds outside [0, total]")
        components[name] = seconds
    # The reported fates are disjoint but do not cover the entire ledger.
    try:
        subtotal = math.fsum(components.values())
    except OverflowError as exc:
        raise ValueError("invalid accelerator-second subtotal") from exc
    if subtotal > total:
        raise ValueError("productive and blocked accelerator-seconds exceed total")
    return {
        "productive_fraction": components["productive"] / total,
        "productive_accelerator_seconds": components["productive"],
        "total_accelerator_seconds": total,
        "blocked_comm_accelerator_seconds": components["blocked_comm"],
        "blocked_bubble_accelerator_seconds": components["blocked_bubble"],
    }


def evaluate_anchors(anchors_path: str | Path, out_dir: str | Path | None = None) -> dict[str, Any]:
    """Return a v2 report. Only an explicit destination writes versioned files."""
    _add_repo_paths()
    import sim.reliability_sim as rsim
    import netcap.accounting as nacc
    import netcap.config as ncfg

    with open(anchors_path, "r", encoding="utf-8") as f:
        spec = json.load(f)

    max_rel_err = _finite_number(spec["pre_registered_max_relative_error"], "pre_registered_max_relative_error")
    if max_rel_err <= 0:
        raise ValueError("pre_registered_max_relative_error must be finite and > 0")

    if not isinstance(spec.get("anchors"), list) or not spec["anchors"]:
        raise ValueError("at least one anchor is required")
    results: list[dict[str, Any]] = []
    for a in spec["anchors"]:
        measured = _finite_number(a["measured_value"], "measured_value")
        if measured <= 0:
            raise ValueError(f"anchor {a['id']} has invalid measured_value {measured}")

        if a["model_target"].startswith("reliability-economics"):
            sc = a["scenario"]
            cfg = rsim.Config(
                nodes=sc["nodes"],
                horizon_h=sc["horizon_h"],
                single_rate_per_node_h=sc["single_rate_per_node_h"],
                spare_nodes=sc["spare_nodes"],
                seed=42,
            )
            out = rsim.run_policy(cfg, sc["policy"])
            predicted = float(out.get("ettr", out.get("goodput", 0.0)))
            extra = {k: out[k] for k in ("ettr", "goodput", "n_interrupts") if k in out}
        elif a["model_target"].startswith("network-vs-more-gpus"):
            yaml_path = os.path.join(REPOS_BASE, "network-vs-more-gpus", a["scenario_yaml"])
            cfg = ncfg.load_scenario(yaml_path)
            ledger = nacc.build_ledger(cfg)
            extra = _network_diagnostics(ledger)
            predicted = float(nacc.mfu(cfg))
        else:
            raise ValueError(f"unknown model_target: {a['model_target']}")

        _finite_number(predicted, "prediction")
        residual = predicted - measured
        rel_err = _finite_number(abs(residual) / measured, "relative_error")
        within_band = rel_err <= max_rel_err
        results.append(
            {
                "id": a["id"],
                "model_target": a["model_target"],
                "metric": a["metric"],
                "source_url": a["source_url"],
                "measured": round(measured, 4),
                "predicted": round(predicted, 4),
                "signed_residual": round(residual, 4),
                "relative_error": round(rel_err, 4),
                "within_pre_registered_band": within_band,
                "model_diagnostics": extra,
            }
        )

    report = {
        "schema_version": REPORT_SCHEMA,
        "evidence_class": "SIMULATED",
        "pre_registered_max_relative_error": max_rel_err,
        "all_within_band": all(r["within_pre_registered_band"] for r in results),
        "results": results,
    }

    if out_dir is not None:
        _write_report(Path(out_dir), report)
    return report


def _write_report(out_dir: Path, report: dict[str, Any]) -> None:
    encoded = json.dumps(report, indent=2, allow_nan=False)
    lines = [
        "# Calibration replay",
        "",
        f"[S] Schema {REPORT_SCHEMA}. Model predictions are SIMULATED.",
        f"Pre-registered relative-error limit {report['pre_registered_max_relative_error']:.1%}.",
        "All anchors passed." if report["all_within_band"] else "The calibration failed.",
        "",
        "| Anchor | Model | Metric | Frozen anchor | Predicted | Residual | Rel. error | Pass? |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for r in report["results"]:
        lines.append(
            f"| {r['id']} | {r['model_target']} | {r['metric']} | {r['measured']:.4f} | "
            f"{r['predicted']:.4f} | {r['signed_residual']:+.4f} | {r['relative_error']:.2%} | "
            f"{'PASS' if r['within_pre_registered_band'] else 'FAIL'} |"
        )
    lines.extend([
        "",
        "## Network diagnostics",
        "",
        "[S] Productive fraction equals productive time divided by total paid time. "
        "All time columns are in accelerator-seconds. Blocked columns show selected causes only.",
        "",
        "| Anchor | Productive fraction (unitless) | Productive | Total | Blocked communication | Blocked bubble |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for row in report["results"]:
        diag = row["model_diagnostics"]
        if "productive_fraction" in diag:
            lines.append(
                f"| {row['id']} | {diag['productive_fraction']:.8f} | "
                f"{diag['productive_accelerator_seconds']:.4f} | {diag['total_accelerator_seconds']:.4f} | "
                f"{diag['blocked_comm_accelerator_seconds']:.4f} | {diag['blocked_bubble_accelerator_seconds']:.4f} |"
            )
    lines.extend(["", "[S] This replay uses the original paper-based anchors. It provides no direct cluster measurement."])
    out_dir.mkdir(parents=True, exist_ok=True)
    # Replace versioned directory entries instead of truncating a link to an archive.
    with TemporaryDirectory(dir=out_dir) as stage:
        for name, content in (("calibration_report.v2.json", encoded), ("CALIBRATION.v2.md", "\n".join(lines))):
            path = Path(stage) / name
            path.write_text(content + "\n", encoding="utf-8")
            path.replace(out_dir / name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, help="also write calibration_report.v2.json and CALIBRATION.v2.md")
    args = parser.parse_args()
    try:
        report = evaluate_anchors(Path(__file__).with_name("anchors.json"), args.out_dir)
        print(json.dumps(report, indent=2, allow_nan=False))
    except (ImportError, KeyError, OSError, TypeError, ValueError, OverflowError) as exc:
        print(f"Calibration replay refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
