#!/usr/bin/env python3
"""Test DIMAGGI fabric-qualification/v1.1, pricing, and K8s export against real open-source
cluster benchmarks (MLPerf Training v5.0/v5.1/v6.0, Azure Fairwater 8,192 GB200, Meta Llama 3,
and ByteDance MegaScale).
"""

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
            self.assertTrue(r["quote"])

    def test_azure_fairwater_8192_gb200_qualifies_and_exports_k8s(self):
        row = next(r for r in self.rows if r["id"] == "mlperf-v60-azure-fairwater-gb200-8192-scaling")
        claim = {
            "schema_version": "fabric-qualification/v1.1",
            "claim_id": "os-azure-fairwater-8192-gb200",
            "evidence_class": "simulated",
            "measurement_level": "level2_multi_leaf",
            "as_of_date": row["date"],
            "cluster_identity": {
                "cluster_name": "azure-fairwater-gb200-nvl72",
                "site_id": "azure-fairwater-single-dc",
                "single_coherent_fabric": True,
                "accelerator_model": row["accelerator"],
                "raw_accelerators": row["gpu_count"],
                "node_count": 128,
            },
            "scale_up": {
                "interconnect": "nvlink_nvswitch",
                "domain_size_accelerators": 72,
                "nominal_bw_gbps_per_accel": 1800.0,
                "rail_affinity_verified": True,
            },
            "scale_out": {
                "fabric_type": "roce_v2",
                "bw_gbps_per_accel": float(row["fabric_bw_gbps_per_gpu"]),
                "oversubscription_ratio": 1.0,
                "topology": "spectrum-x-mrc-128rack",
                "congestion_control": "spectrum_x_adaptive_ecn",
                "failure_domains": 128,
            },
            "checkpoint_storage": {
                "storage_tier": "azure-hpc-nvme-lustre",
                "nominal_bw_gbps_per_accel": 4.0,
                "shared_with_collectives": False,
            },
            "capacity_summary": {
                "raw_accelerators": row["gpu_count"],
                "effective_goodput_factor": row["measured_value"] / 100.0,
                "useful_accelerators": round(row["gpu_count"] * (row["measured_value"] / 100.0), 2),
                "currency": "USD",
                "raw_price_per_accel_hour": 10.50,
                "cost_per_useful_accel_hour": round(10.50 / (row["measured_value"] / 100.0), 4),
            },
            "not_measured": ["direct DIMAGGI raw-log capture (public MLPerf v6.0 benchmark anchor)"],
            "verdict": {"status": "QUALIFIED", "reasons": []},
        }
        res = validate_claim(claim)
        self.assertEqual(res.status, "QUALIFIED")
        quote = price_coherent_cluster(claim, target_currency="USD")
        self.assertAlmostEqual(quote.effective_goodput_factor, 0.83, places=2)
        self.assertAlmostEqual(quote.cost_per_useful_accel_hour, 10.50 / 0.83, places=3)
        k8s_yaml = export_k8s_manifests(claim)
        self.assertIn("kind: Topology", k8s_yaml)
        self.assertIn("count: 72", k8s_yaml)

    def test_meta_llama3_tectonic_checkpoint_per_gpu_math(self):
        # Tectonic sustained 2 TB/s across 16,384 GPUs = 0.122 GB/s/GPU (> 0.1 GB/s floor)
        tectonic = next(r for r in self.rows if r["id"] == "meta-llama3-tectonic-checkpoint-bw")
        bw_gbps_per_gpu = (tectonic["measured_value"] * 1000.0) / tectonic["gpu_count"]
        self.assertGreater(bw_gbps_per_gpu, 0.1)


if __name__ == "__main__":
    unittest.main()
