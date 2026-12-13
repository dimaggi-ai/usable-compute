#!/usr/bin/env python3
"""Tests for the Free Calibration Harness (reproducibility and fail-closed anchor checks)."""

import copy
import json
import shutil
import subprocess
import sys
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import run_calibration as harness

from run_calibration import REPOS_BASE, evaluate_anchors
from row_match import compare

NETWORK = Path(REPOS_BASE) / "network-vs-more-gpus"
RELIABILITY = Path(REPOS_BASE) / "reliability-economics"
SIBLINGS = (NETWORK / "src/netcap").is_dir() and (RELIABILITY / "sim").is_dir()
HELP = "set DIMAGGI_INFRA_REPOS_BASE to the pinned sibling directory in the kit README"


HERE = Path(__file__).resolve().parent
NETWORK_FIELDS = {
    "productive_fraction", "productive_accelerator_seconds", "total_accelerator_seconds",
    "blocked_comm_accelerator_seconds", "blocked_bubble_accelerator_seconds",
}


def _project_v1(report):
    """Test-only projection from freshly evaluated values, never from the old JSON."""
    historical = copy.deepcopy(report)
    historical["schema_version"] = "dimaggi-calibration-report/v1"
    historical["evidence_class"] = "calibrated_against_published_measured_anchors"
    for row in historical["results"]:
        if row["model_target"].startswith("network-vs-more-gpus"):
            diagnostics = row["model_diagnostics"]
            row["model_diagnostics"] = {
                # V1 rounded accelerator-seconds under a misleading label.
                "productive_fraction": round(diagnostics["productive_accelerator_seconds"], 4),
                "blocked_comm": round(diagnostics["blocked_comm_accelerator_seconds"], 4),
                "blocked_bubble": round(diagnostics["blocked_bubble_accelerator_seconds"], 4),
            }
    return historical


class DiagnosticUnitTests(unittest.TestCase):
    def test_fraction_uses_unrounded_seconds_and_validates_its_domain(self):
        fixture = dict(total=10.0, productive=4.12509, blocked_comm=1, blocked_bubble=2)
        for productive in (0, 4.12509, 10):
            case = dict(fixture, productive=productive, blocked_comm=0, blocked_bubble=0)
            output = harness._network_diagnostics(SimpleNamespace(**case))
            self.assertEqual(output["productive_fraction"], productive / 10)
        for key in fixture:
            for value in (True, None, "3", -1, float("inf"), float("nan"), 10**400):
                bad = dict(fixture, **{key: value})
                with self.subTest(field=key, kind=type(value)), self.assertRaises(ValueError):
                    harness._network_diagnostics(SimpleNamespace(**bad))
        for change in (dict(total=0), dict(productive=11), dict(blocked_comm=7), dict(blocked_bubble=12)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                harness._network_diagnostics(SimpleNamespace(**dict(fixture, **change)))
        recovered = harness._network_diagnostics(SimpleNamespace(**fixture))
        self.assertEqual(set(recovered), NETWORK_FIELDS)
        self.assertEqual(recovered["productive_fraction"], 4.12509 / 10.0)


class DiagnosticTests(unittest.TestCase):
    def test_changed_or_incomplete_scenario_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "configs/scenarios/llama3_405b_8k.yaml"
            p.parent.mkdir(parents=True)
            p.write_text("changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                compare(Path(td))

    @unittest.skipUnless(NETWORK.is_dir(), HELP)
    def test_no_silent_rematching_or_lower_bound_pass(self):
        diagnostic = compare(NETWORK)
        self.assertEqual([r["external_mfu"] for r in diagnostic["matched"]], [0.43, 0.41])
        self.assertTrue(all(not r["inside_original_band"] for r in diagnostic["matched"]))
        self.assertIsNone(diagnostic["unmatched"]["simulated_mfu"])
        self.assertLess(diagnostic["ettr"]["relative_error_open_lower"], diagnostic["original_band"])
        self.assertGreater(diagnostic["ettr"]["relative_error_upper"], diagnostic["original_band"])


@unittest.skipUnless(SIBLINGS, HELP)
class CalibrationTests(unittest.TestCase):
    def test_deterministic_reproduction_and_honest_band_evaluation(self):
        here = os.path.dirname(os.path.abspath(__file__))
        anchors = os.path.join(here, "anchors.json")
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            r1 = evaluate_anchors(anchors, td1)
            r2 = evaluate_anchors(anchors, td2)
            self.assertEqual(r1, r2)
            self.assertEqual(r1["schema_version"], "dimaggi-calibration-report/v2")
            self.assertEqual(r1["evidence_class"], "SIMULATED")
            archived = (HERE / "calibration_report.json").read_bytes()
            self.assertEqual(_project_v1(r1), json.loads(archived))
            self.assertEqual(json.dumps(_project_v1(r1), indent=2).encode(), archived)
            self.assertEqual(json.loads((Path(td1) / "calibration_report.v2.json").read_text()), r1)
            self.assertFalse(r1["all_within_band"])
            self.assertEqual(r1["pre_registered_max_relative_error"], 0.15)
            self.assertEqual(len(r1["results"]), 3)
            # Honest verification: reliability-economics passes <=15%, netcap residuals disclosed
            by_id = {x["id"]: x for x in r1["results"]}
            self.assertTrue(by_id["llama3-16k-ettr"]["within_pre_registered_band"])
            self.assertFalse(by_id["llama3-16k-mfu"]["within_pre_registered_band"])
            self.assertFalse(by_id["llama3-8k-mfu"]["within_pre_registered_band"])
            summary = (Path(td1) / "CALIBRATION.v2.md").read_text()
            self.assertIn("dimaggi-calibration-report/v2", summary)
            self.assertIn("accelerator-seconds", summary)
            self.assertIn("unitless", summary)
            import netcap.accounting as accounting
            from netcap.config import load_scenario
            for a in json.loads((HERE / "anchors.json").read_text())["anchors"]:
                if a["metric"] != "mfu":
                    continue
                ledger = accounting.build_ledger(load_scenario(NETWORK / a["scenario_yaml"]))
                diag = by_id[a["id"]]["model_diagnostics"]
                self.assertEqual(set(diag), NETWORK_FIELDS)
                for key in ("productive", "total", "blocked_comm", "blocked_bubble"):
                    self.assertEqual(diag[key + "_accelerator_seconds"], getattr(ledger, key))
                self.assertEqual(diag["productive_fraction"], ledger.productive / ledger.total)
                self.assertEqual(diag["productive_fraction"], ledger.useful_capacity_fraction)
                self.assertTrue(0 <= diag["productive_fraction"] <= 1)
                self.assertNotEqual(diag["productive_fraction"], by_id[a["id"]]["predicted"])

    def test_cli_replay_inside_own_directory_never_clobbers_v1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            names = ("run_calibration.py", "anchors.json", "CALIBRATION.md", "calibration_report.json")
            for name in names:
                shutil.copyfile(HERE / name, root / name)

            def run(*args):
                env = dict(os.environ, DIMAGGI_INFRA_REPOS_BASE=str(Path(REPOS_BASE).resolve()))
                return subprocess.run([sys.executable, "-B", "run_calibration.py", *args], cwd=root,
                                      env=env, capture_output=True, text=True, timeout=30)

            anchors = root / "anchors.json"
            original = anchors.read_bytes()
            spec = json.loads(original)
            spec["anchors"][0]["measured_value"] = 0
            anchors.write_text(json.dumps(spec))
            refused = run("--out-dir", ".")
            self.assertEqual(refused.returncode, 2)
            self.assertEqual(refused.stdout, "")
            self.assertIn("measured_value", refused.stderr)
            self.assertNotIn("Traceback", refused.stderr)
            anchors.write_bytes(original)
            first = run()
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual({f.name for f in root.iterdir()}, set(names))
            report = json.loads(first.stdout)
            self.assertEqual(report["schema_version"], "dimaggi-calibration-report/v2")
            # Versioned filenames must not truncate a link to a frozen report.
            (root / "calibration_report.v2.json").hardlink_to(root / "calibration_report.json")
            (root / "CALIBRATION.v2.md").hardlink_to(root / "CALIBRATION.md")
            second = run("--out-dir", ".")
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(json.loads(second.stdout), report)
            self.assertEqual(json.loads((root / "calibration_report.v2.json").read_text()), report)
            self.assertTrue((root / "CALIBRATION.v2.md").is_file())
            for name in names:
                self.assertEqual((root / name).read_bytes(), (HERE / name).read_bytes())

    def test_invalid_ledger_refuses_before_output_and_corrected_run_recovers(self):
        harness._add_repo_paths()
        with tempfile.TemporaryDirectory() as td:
            destination = Path(td) / "run"
            invalid = SimpleNamespace(total=0, productive=0, blocked_comm=0, blocked_bubble=0)
            with patch("netcap.accounting.build_ledger", return_value=invalid):
                with self.assertRaisesRegex(ValueError, "total"):
                    evaluate_anchors(HERE / "anchors.json", destination)
            self.assertFalse(destination.exists())
            self.assertFalse(evaluate_anchors(HERE / "anchors.json", destination)["all_within_band"])

    def test_invalid_non_finite_anchor_refused(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.json"
            spec = json.loads((HERE / "anchors.json").read_bytes())
            for field in ("measured_value", "pre_registered_max_relative_error"):
                for value in (-0.1, 0, True, "0.4", float("nan"), float("inf"), 10**400):
                    bad = copy.deepcopy(spec)
                    target = bad["anchors"][0] if field == "measured_value" else bad
                    target[field] = value
                    path.write_text(json.dumps(bad))
                    with self.subTest(field=field, kind=type(value)), self.assertRaisesRegex(ValueError, field):
                        evaluate_anchors(path, td)
            path.write_text(json.dumps(dict(spec, anchors=[])))
            with self.assertRaisesRegex(ValueError, "at least one anchor"):
                evaluate_anchors(path, td)
            self.assertEqual(list(Path(td).iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
