#!/usr/bin/env python3
"""Tests for the Free Calibration Harness (reproducibility and fail-closed anchor checks)."""

import json
import os
import tempfile
import unittest

from run_calibration import evaluate_anchors


class CalibrationTests(unittest.TestCase):
    def test_deterministic_reproduction_and_honest_band_evaluation(self):
        here = os.path.dirname(os.path.abspath(__file__))
        anchors = os.path.join(here, "anchors.json")
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            r1 = evaluate_anchors(anchors, td1)
            r2 = evaluate_anchors(anchors, td2)
            self.assertEqual(r1, r2)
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
