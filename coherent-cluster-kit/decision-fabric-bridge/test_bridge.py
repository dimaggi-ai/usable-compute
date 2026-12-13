#!/usr/bin/env python3
"""Unit and negative-control tests for Fabric-Qualified Pricing & K8s DRA/Kueue Export."""

import math
import os
import sys
import tempfile
import unittest

KIT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "measurement-kit"))
sys.path.insert(0, KIT_DIR)

from collector import run_dry_run
from k8s_dra_kueue_export import export_k8s_manifests
from pricing_engine import price_coherent_cluster


class DecisionFabricBridgeTests(unittest.TestCase):
    def test_qualified_pricing_usd_and_eur(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")
            q_usd = price_coherent_cluster(claim, target_currency="USD")
            self.assertEqual(q_usd.verdict_status, "QUALIFIED")
            self.assertEqual(q_usd.raw_accelerators, 32)
            self.assertAlmostEqual(q_usd.cost_per_useful_accel_hour, 3.19 / 0.89, places=3)
            self.assertGreater(q_usd.monthly_stranded_fabric_tax, 0.0)

            q_eur = price_coherent_cluster(claim, target_currency="EUR")
            self.assertEqual(q_eur.currency, "EUR")
            self.assertAlmostEqual(q_eur.raw_price_per_accel_hour, 3.19 * 0.92, places=3)

            q_aed = price_coherent_cluster(claim, target_currency="AED")
            self.assertEqual(q_aed.currency, "AED")
            self.assertAlmostEqual(q_aed.raw_price_per_accel_hour, 3.19 * 3.6725, places=2)

    def test_refused_multi_site_blocks_pricing_and_k8s_export(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("unqualified-multi-site", td, as_of="2026-12-08")
            with self.assertRaises(ValueError):
                price_coherent_cluster(claim)
            with self.assertRaises(ValueError):
                export_k8s_manifests(claim)

    def test_degraded_roce_refused_by_default_and_blocks_k8s(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("roce-congestion-collapse", td, as_of="2026-12-08")
            with self.assertRaises(ValueError):
                price_coherent_cluster(claim, allow_degraded=False)
            with self.assertRaises(ValueError):
                export_k8s_manifests(claim)
            # Explicit penalty pricing allowed when caller opts in
            q = price_coherent_cluster(claim, allow_degraded=True)
            self.assertEqual(q.verdict_status, "DEGRADED")
            self.assertGreater(q.cost_per_useful_accel_hour, 2.0 * q.raw_price_per_accel_hour)

    def test_non_finite_hours_and_bad_currency_refused(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")
            with self.assertRaises(ValueError):
                price_coherent_cluster(claim, hours_per_month=math.nan)
            with self.assertRaises(ValueError):
                price_coherent_cluster(claim, target_currency="XYZ")

    def test_k8s_dra_and_kueue_export_structure(self):
        with tempfile.TemporaryDirectory() as td:
            claim = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")
            yaml_out = export_k8s_manifests(claim, namespace="ml-prod")
            self.assertIn("apiVersion: kueue.x-k8s.io/v1beta2", yaml_out)
            self.assertIn("kind: Topology", yaml_out)
            self.assertIn("apiVersion: resource.k8s.io/v1", yaml_out)
            self.assertIn("kind: DeviceClass", yaml_out)
            self.assertIn("kind: ResourceClaimTemplate", yaml_out)
            self.assertIn("railAffinityVerified == true", yaml_out)
            self.assertIn('namespace: "ml-prod"', yaml_out)


if __name__ == "__main__":
    unittest.main()
