#!/usr/bin/env python3
"""Unit and adversarial negative-control tests for the Coherent-Cluster Measurement Kit."""

import copy
import importlib.util
import json
import math
import os
import tempfile
import unittest
from pathlib import Path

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


class ScenarioBoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.claim = run_dry_run("coherent-ib-h100-pass", tmp.name, as_of="2026-12-08")
        self.logs = Path(tmp.name) / "raw_logs"

    def aliases(self):
        for path in ((), ("cluster_identity",), ("scale_up",), ("scale_out",),
                     ("checkpoint_storage",), ("thermal_and_stragglers",),
                     ("capacity_summary",), ("verdict",), ("provenance",),
                     ("provenance", "tool_versions"), ("provenance", "raw_log_sha256")):
            for key, value in (("evidenceClass", "MEASURED"), ("measurementReceipt", {"x": 123}),
                               ("okForAdmission", True), ("extra", {"evidence_class": "SIMULATED"})):
                edited = copy.deepcopy(self.claim)
                obj = edited
                for part in path:
                    obj = obj[part]
                obj[key] = value
                yield ".".join((*path, key)), edited
        for key, value in (("warnings", [{"measurementReceipt": {}}]),
                           ("reasons", [{"evidenceClass": "MEASURED"}])):
            yield key, dict(self.claim, verdict=dict(self.claim["verdict"], **{key: value}))
        edited = copy.deepcopy(self.claim)
        edited["provenance"]["tool_versions"]["collector"] = {"evidenceClass": "MEASURED"}
        yield "collector", edited

    def models(self):
        for label in ('foo"\nbar', "device\n", "\t", "A\x00B", "A\x1bB", "A\x7f",
                      "A\x85B", "A\u2028B", "A\u2029", "A\u202eB", "A\u200b", "  "):
            yield label, False
        for label in ("generic simulated accelerator", "NVIDIA H100 (SXM5) / 80GB",
                      "MI300X+ / Rev.2_0", 'synthetic "device"', "TPU v5e – prototype"):
            yield label, True

    def test_only_declared_fields_at_every_level_then_recovery(self):
        for name, edited in self.aliases():
            with self.subTest(field=name):
                result = validate_claim(edited, log_dir=self.logs)
                self.assertEqual(result.status, "REFUSED")
                self.assertFalse(result.ok_for_admission)
        self.assertEqual(validate_claim(self.claim, log_dir=self.logs).status, "QUALIFIED")

    def test_printable_model_labels(self):
        for label, valid in self.models():
            with self.subTest(model=label):
                identity = dict(self.claim["cluster_identity"], accelerator_model=label)
                result = validate_claim(dict(self.claim, cluster_identity=identity), log_dir=self.logs)
                self.assertEqual(result.status, "QUALIFIED" if valid else "REFUSED")
                self.assertFalse(result.ok_for_admission)

    def test_inline_preview_can_omit_optional_metadata(self):
        inline = copy.deepcopy(self.claim)
        for name in ("verdict", "provenance", "measurement_level", "thermal_and_stragglers"):
            del inline[name]
        del inline["cluster_identity"]["node_inventory"]
        self.assertEqual(validate_claim(inline).status, "QUALIFIED")
        self.assertEqual(validate_claim(dict(inline, provenance={"origin": "scenario"})).status, "QUALIFIED")

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "schema checks need jsonschema")
    def test_export_schema_is_closed_and_agrees_on_printable_models(self):
        import jsonschema
        path = Path(__file__).parent / "schema" / "fabric-qualification.v1.1.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        validator.validate(self.claim)
        for name, edited in self.aliases():
            with self.subTest(field=name):
                self.assertFalse(validator.is_valid(edited))
        for label, valid in self.models():
            with self.subTest(model=label):
                identity = dict(self.claim["cluster_identity"], accelerator_model=label)
                self.assertEqual(validator.is_valid(dict(self.claim, cluster_identity=identity)), valid)
        validator.validate(self.claim)


if __name__ == "__main__":
    unittest.main()
