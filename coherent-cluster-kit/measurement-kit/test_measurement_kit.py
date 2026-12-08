#!/usr/bin/env python3
"""Unit and adversarial negative-control tests for the Coherent-Cluster Measurement Kit."""

import copy
import json
import math
import os
import tempfile
import unittest

from collector import run_dry_run
from fabric_validator import validate_claim


class MeasurementKitTests(unittest.TestCase):
    def test_coherent_ib_passes_and_hashes_verify(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")
            self.assertEqual(claim["verdict"]["status"], "QUALIFIED")
            self.assertEqual(claim["capacity_summary"]["raw_accelerators"], 32)
            self.assertAlmostEqual(claim["capacity_summary"]["useful_accelerators"], 28.48, places=2)
            self.assertTrue(os.path.isfile(os.path.join(td, "manifest.sha256")))
            self.assertTrue(os.path.isfile(os.path.join(td, "QUALIFICATION_REPORT.md")))

    def test_roce_congestion_collapse_is_degraded(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("roce-congestion-collapse", td, as_of="2026-12-08")
            self.assertEqual(claim["verdict"]["status"], "DEGRADED")
            joined = " ".join(claim["verdict"]["reasons"])
            self.assertIn("congestion", joined)
            self.assertIn("checkpoint-under-contention", joined)
            self.assertIn("straggler skew", joined)
            self.assertIn("throttle events", joined)

    def test_pcie_rail_misalignment_and_single_leaf_warning(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("pcie-rail-misaligned", td, as_of="2026-12-08")
            self.assertEqual(claim["verdict"]["status"], "DEGRADED")
            self.assertIn("rail affinity", " ".join(claim["verdict"]["reasons"]))
            self.assertIn("level1_single_leaf", " ".join(claim["verdict"]["warnings"]))

    def test_unqualified_multi_site_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("unqualified-multi-site", td, as_of="2026-12-08")
            self.assertEqual(claim["verdict"]["status"], "REFUSED")
            joined = " ".join(claim["verdict"]["reasons"])
            self.assertIn("single_coherent_fabric", joined)
            self.assertIn("scale_out", joined)

    def test_tampered_raw_log_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")
            log_file = os.path.join(td, "raw_logs", "02_scale_up_nccl.log")
            with open(log_file, "a", encoding="utf-8") as f:
                f.write("tampered=true\n")
            res = validate_claim(claim, log_dir=os.path.join(td, "raw_logs"))
            self.assertEqual(res.status, "REFUSED")
            self.assertIn("SHA-256 mismatch", " ".join(res.reasons))

    def test_undated_and_non_finite_inputs_refused(self):
        with tempfile.TemporaryDirectory() as td:
            base = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")

            undated = copy.deepcopy(base)
            undated["as_of_date"] = ""
            res = validate_claim(undated)
            self.assertEqual(res.status, "REFUSED")

            nan_claim = copy.deepcopy(base)
            nan_claim["scale_out"]["bw_gbps_per_accel"] = math.nan
            res2 = validate_claim(nan_claim)
            self.assertEqual(res2.status, "REFUSED")

            inf_claim = copy.deepcopy(base)
            inf_claim["capacity_summary"]["effective_goodput_factor"] = math.inf
            res3 = validate_claim(inf_claim)
            self.assertEqual(res3.status, "REFUSED")


if __name__ == "__main__":
    unittest.main()
