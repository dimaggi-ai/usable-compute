"""External reports remain distinct from simulated pricing and admission previews."""

import json
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for sub in ("measurement-kit", "decision-fabric-bridge"):
    p = os.path.join(ROOT, sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from fabric_validator import validate_claim
from k8s_dra_kueue_export import export_k8s_manifests
from pricing_engine import price_coherent_cluster


class OpenSourceBenchmarkTests(unittest.TestCase):
    def setUp(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "opensource_cluster_benchmarks.json"), "r", encoding="utf-8") as f:
            self.rows = json.load(f)

    def test_dataset_integrity_and_citations(self):
        self.assertEqual(len(self.rows), 12)
        for r in self.rows:
            self.assertTrue(r["source_url"].startswith("https://"))
            self.assertTrue(r["date"])
            self.assertTrue(r["summary"])
            self.assertIn(r["evidence_class"], {"external_report", "unverified", "vendor_claim"})

    def test_vendor_and_unverified_entries_do_not_supply_measured_values(self):
        unverified = [r for r in self.rows if r["id"].startswith("mlperf-v60-azure-")]
        self.assertEqual(len(unverified), 2)
        for row in unverified:
            self.assertEqual(row["evidence_class"], "unverified")
            self.assertNotIn("measured_value", row)
        vendor = next(r for r in self.rows if r["id"].startswith("nvidia-spectrum-x"))
        self.assertEqual(vendor["evidence_class"], "vendor_claim")
        self.assertNotIn("measured_value", vendor)
        ettr = next(r for r in self.rows if r["id"] == "meta-llama3-16384-h100-ettr")
        self.assertEqual(ettr["exclusive_lower_bound"], 90)

    def test_synthetic_roce_cost_and_dra_preview(self):
        # Explicit scenario inputs. No conversion from benchmark scaling to goodput.
        claim = {
            "schema_version": "fabric-qualification/v1.1",
            "claim_id": "test-synthetic-roce",
            "evidence_class": "SIMULATED",
            "measurement_level": "level2_multi_leaf",
            "as_of_date": "2026-12-08",
            "cluster_identity": {
                "cluster_name": "synthetic-roce",
                "site_id": "synthetic",
                "single_coherent_fabric": True,
                "accelerator_model": "synthetic-device",
                "raw_accelerators": 32,
                "node_count": 4,
            },
            "scale_up": {
                "interconnect": "nvlink_nvswitch",
                "domain_size_accelerators": 8,
                "nominal_bw_gbps_per_accel": 1800.0,
                "rail_affinity_verified": True,
            },
            "scale_out": {
                "fabric_type": "roce_v2",
                "bw_gbps_per_accel": 400.0,
                "oversubscription_ratio": 1.0,
                "topology": "synthetic-two-leaf",
                "congestion_control": "ecn",
                "failure_domains": 2,
            },
            "checkpoint_storage": {
                "storage_tier": "scratch",
                "nominal_bw_gbps_per_accel": 4.0,
                "shared_with_collectives": False,
            },
            "capacity_summary": {
                "raw_accelerators": 32,
                "effective_goodput_factor": 0.83,
                "useful_accelerators": round(32 * 0.83, 2),
                "currency": "USD",
                "raw_price_per_accel_hour": 10.50,
                "cost_per_useful_accel_hour": round(10.50 / 0.83, 4),
            },
            "not_measured": ["synthetic fixture, no hardware observation"],
            "verdict": {"status": "QUALIFIED", "reasons": []},
        }
        res = validate_claim(claim)
        self.assertEqual(res.status, "QUALIFIED")
        quote = price_coherent_cluster(claim, target_currency="USD")
        self.assertAlmostEqual(quote.effective_goodput_factor, 0.83, places=2)
        self.assertAlmostEqual(quote.cost_per_useful_accel_hour, 10.50 / 0.83, places=3)
        k8s_yaml = export_k8s_manifests(claim)
        self.assertIn("kind: Topology", k8s_yaml)
        self.assertIn("count: 8", k8s_yaml)
        self.assertIn("synthetic-roce-roce-v2", k8s_yaml)

    def test_meta_llama3_tectonic_checkpoint_per_gpu_math(self):
        # Tectonic sustained 2 TB/s across 16,384 GPUs = 0.122 GB/s/GPU (> 0.1 GB/s floor)
        tectonic = next(r for r in self.rows if r["id"] == "meta-llama3-tectonic-checkpoint-bw")
        bw_gbps_per_gpu = (tectonic["measured_value"] * 1000.0) / tectonic["gpu_count"]
        self.assertGreater(bw_gbps_per_gpu, 0.1)


if __name__ == "__main__":
    unittest.main()
