#!/usr/bin/env python3
"""Free Calibration Harness (Step 5 of the 90-day coherent-cluster plan).

Evaluates DIMAGGI's actual reliability-economics@16ff30c8 and network-vs-more-gpus@59b1d716
models against dated public measured anchors (Meta Llama 3 arXiv:2407.21783) using a
pre-registered relative-error band (<= 15.0%) without retroactive parameter tuning.
"""

from __future__ import annotations

import json
import math
import os
import sys
from typing import Any

REPOS_BASE = os.environ.get("DIMAGGI_INFRA_REPOS_BASE", "..")


def _add_repo_paths() -> None:
    rel_path = os.path.join(REPOS_BASE, "reliability-economics")
    net_path = os.path.join(REPOS_BASE, "network-vs-more-gpus", "src")
    for p in (rel_path, net_path):
        if p not in sys.path:
            sys.path.insert(0, p)


def evaluate_anchors(anchors_path: str, out_dir: str) -> dict[str, Any]:
    _add_repo_paths()
    import sim.reliability_sim as rsim
    import netcap.accounting as nacc
    import netcap.config as ncfg

    with open(anchors_path, "r", encoding="utf-8") as f:
        spec = json.load(f)

    max_rel_err = float(spec["pre_registered_max_relative_error"])
    if not math.isfinite(max_rel_err) or max_rel_err <= 0:
        raise ValueError("pre_registered_max_relative_error must be finite and > 0")

    results: list[dict[str, Any]] = []
    for a in spec["anchors"]:
        measured = float(a["measured_value"])
        if not math.isfinite(measured) or measured <= 0:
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
            predicted = float(nacc.mfu(cfg))
            extra = {
                "productive_fraction": round(float(ledger.productive), 4),
                "blocked_comm": round(float(ledger.blocked_comm), 4),
                "blocked_bubble": round(float(ledger.blocked_bubble), 4),
            }
        else:
            raise ValueError(f"unknown model_target: {a['model_target']}")

        residual = predicted - measured
        rel_err = abs(residual) / measured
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
        "schema_version": "dimaggi-calibration-report/v1",
        "evidence_class": "calibrated_against_published_measured_anchors",
        "pre_registered_max_relative_error": max_rel_err,
        "all_within_band": all(r["within_pre_registered_band"] for r in results),
        "results": results,
    }

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "calibration_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    lines = [
        "# Free Calibration Report (Predicted vs. Published Measured Anchors)",
        "",
        f"- **Pre-registered acceptance band:** `<= {max_rel_err:.1%}` relative error (no retroactive tuning).",
        f"- **All anchors within band:** `{report['all_within_band']}`",
        "",
        "| Anchor | Model | Metric | Measured | Predicted | Residual | Rel. Error | Pass? |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for r in results:
        lines.append(
            f"| `{r['id']}` | `{r['model_target']}` | `{r['metric']}` | {r['measured']:.4f} | {r['predicted']:.4f} | {r['signed_residual']:+.4f} | {r['relative_error']:.2%} | {'PASS' if r['within_pre_registered_band'] else 'FAIL'} |"
        )
    lines.append("")
    lines.append("Residuals are published verbatim. Calibration against published papers does not replace direct Level-1/Level-2 cluster measurements.")
    with open(os.path.join(out_dir, "CALIBRATION.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return report


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    report = evaluate_anchors(os.path.join(here, "anchors.json"), here)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
