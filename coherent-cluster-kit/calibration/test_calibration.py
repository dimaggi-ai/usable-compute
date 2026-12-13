#!/usr/bin/env python3
"""Tests for the Free Calibration Harness (reproducibility and fail-closed anchor checks)."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from run_calibration import REPOS_BASE, evaluate_anchors
from row_match import compare

NETWORK = Path(REPOS_BASE) / "network-vs-more-gpus"
RELIABILITY = Path(REPOS_BASE) / "reliability-economics"
SIBLINGS = (NETWORK / "src/netcap").is_dir() and (RELIABILITY / "sim").is_dir()
HELP = "set DIMAGGI_INFRA_REPOS_BASE to the pinned sibling directory in the kit README"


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
            self.assertEqual(r1, json.loads((Path(here) / "calibration_report.json").read_text()))
            self.assertFalse(r1["all_within_band"])
            self.assertEqual(r1["pre_registered_max_relative_error"], 0.15)
            self.assertEqual(len(r1["results"]), 3)
            # Honest verification: reliability-economics passes <=15%, netcap residuals disclosed
            by_id = {x["id"]: x for x in r1["results"]}
            self.assertTrue(by_id["llama3-16k-ettr"]["within_pre_registered_band"])
            self.assertFalse(by_id["llama3-16k-mfu"]["within_pre_registered_band"])
            self.assertTrue(os.path.isfile(os.path.join(td1, "CALIBRATION.md")))

    def test_invalid_non_finite_anchor_refused(self):
        with tempfile.TemporaryDirectory() as td:
            bad = {
                "schema_version": "dimaggi-calibration-anchors/v1",
                "pre_registered_max_relative_error": -0.1,
                "anchors": [],
            }
            bad_path = os.path.join(td, "bad.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                json.dump(bad, f)
            with self.assertRaises(ValueError):
                evaluate_anchors(bad_path, td)


if __name__ == "__main__":
    unittest.main()
