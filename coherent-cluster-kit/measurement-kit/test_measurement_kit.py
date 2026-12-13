#!/usr/bin/env python3
"""Unit and adversarial negative-control tests for the Coherent-Cluster Measurement Kit."""

import copy
import importlib.util
import json
import math
import os
import tempfile
import unicodedata
import unittest
from pathlib import Path

from collector import run_dry_run
from fabric_validator import validate_claim


def _nonprintable_pattern():
    """Generate the one Unicode range table in the v1.1 schema (CPython 3.12)."""
    if unicodedata.unidata_version != "15.0.0":
        raise RuntimeError("regenerate with Unicode 15.0.0")
    ranges = []
    start = None
    for point in range(0x110000):
        if chr(point).isprintable():
            if start is None:
                start = point
        elif start is not None:
            ranges.append(chr(start) if start == point - 1 else chr(start) + "-" + chr(point - 1))
            start = None
    # The first range is space through tilde. Its interior contains all
    # ASCII regex metacharacters, so none occurs as a literal endpoint.
    return "[^" + "".join(ranges) + "]"


class MeasurementKitTests(unittest.TestCase):
    def test_shadow_evidence_keys_are_refused_before_v1_delegation(self):
        base = {"schema": "fabric-qualification/v1", "kind": "claim"}
        for key, value in (
            ("evidence class", "MEASURED"), ("evidence.class", "MEASURED"),
            ("evidence_class ", "MEASURED"), ("ｅvidenceClass", "MEASURED"),
            ("evidence\u200bclass", "MEASURED"), ("measurement\r\nreceipt", {}),
            ("Measurement\u00a0Receipt", {}), ("measurement／receipt", {}),
            ("ok\u2066for\u2069admission", True), ("ＯＫ　ＦＯＲ　ＡＤＭＩＳＳＩＯＮ", True),
            ("ok.for\x00admission", True),
        ):
            for extra in ({key: value}, {"metadata": [{key: value}]}):
                with self.subTest(extra=extra):
                    result = validate_claim({**base, **extra})
                    self.assertEqual(result.status, "REFUSED")
                    self.assertIn("ambiguous evidence", result.reasons[0])
                    self.assertFalse(result.ok_for_admission)

    def test_v1_metadata_preserved_after_shadow_key_refusal(self):
        try:
            from fabric import validate_fabric as shared
        except ImportError:
            self.skipTest("put the canonical v1 validator checkout on PYTHONPATH")
        source = Path(shared.__file__).parent / "examples" / "claim-qualified.json"
        valid = dict(json.loads(source.read_text()), ok_for_admission=False, metadata=[{
            "evidence_class_note": "evidence class", "measurement receipt count": 0,
            "ok_for_admission_notes": "未承認", "run.id": "lab/1",
        }])
        original = copy.deepcopy(valid)
        self.assertEqual(validate_claim(dict(valid, **{"evidence.class": "MEASURED"})).status, "REFUSED")
        result = validate_claim(valid)
        self.assertEqual((result.status, result.evidence_class), ("CONTRACT_VALID", "scenario"))
        self.assertFalse(result.ok_for_admission)
        self.assertEqual(valid, original)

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
                      "A\x85B", "A\u2028B", "A\u2029", "A\u202eB", "A\u200b", "  ",
                      "A\ufff9", "A\U000e0041", "A\ud800", "A\ue000", "A\u0378"):
            yield label, False
        for label in ("generic simulated accelerator", "NVIDIA H100 (SXM5) / 80GB",
                      "MI300X+ / Rev.2_0", 'synthetic "device"', "TPU v5e – prototype",
                      'H100 🚀 "preview"', "計算 / GPU 𐐀"):
            yield label, True

    def bad_labels(self):
        for path in (("cluster_identity", "site_id"), ("cluster_identity", "cluster_name"),
                     ("cluster_identity", "node_inventory", 0), ("scale_out", "topology"),
                     ("scale_out", "congestion_control"), ("checkpoint_storage", "storage_tier"),
                     ("not_measured", 0), ("provenance", "tool_versions", "collector"),
                     ("verdict", "warnings", 0), ("verdict", "reasons", 0)):
            for label in ("X\n", "X\x00Y", "X\x1b", "X\ufff9", "X\U000e0041", " ", False):
                edited = copy.deepcopy(self.claim)
                field = edited
                for key in path[:-1]:
                    field = field[key]
                field[path[-1]] = label
                yield (path, label), edited

    @unittest.skipUnless(unicodedata.unidata_version == "15.0.0", "generator needs Unicode 15")
    def test_schema_printable_ranges_reproduce(self):
        source = Path(__file__).parent / "schema" / "fabric-qualification.v1.1.schema.json"
        label = json.loads(source.read_text(encoding="utf-8"))["$defs"]["label"]
        self.assertEqual(label["not"]["pattern"], _nonprintable_pattern())

    def test_nested_labels_and_counts_are_checked_before_display(self):
        for name, edited in self.bad_labels():
            with self.subTest(case=name):
                self.assertEqual(validate_claim(edited).status, "REFUSED")
        for section, name, boundary in (("thermal_and_stragglers", "throttle_events", "DEGRADED"),
                                        ("scale_out", "failure_domains", "QUALIFIED")):
            for bad in (True, False, -1, 1.25, 10**15 + 1, 10**5000):
                edited = copy.deepcopy(self.claim)
                edited[section][name] = bad
                with self.subTest(field=name, value_type=type(bad).__name__):
                    self.assertEqual(validate_claim(edited).status, "REFUSED")
            edited[section][name] = 10**15
            self.assertEqual(validate_claim(edited).status, boundary)
        self.assertEqual(validate_claim(self.claim, log_dir=self.logs).status, "QUALIFIED")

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
        for section, field in (("thermal_and_stragglers", "throttle_events"),
                               ("scale_out", "failure_domains")):
            for value in (True, False, 10**15 + 1, 10**15):
                edited = copy.deepcopy(self.claim)
                edited[section][field] = value
                with self.subTest(field=field, value=value):
                    self.assertEqual(validator.is_valid(edited), value == 10**15)
        for name, edited in self.bad_labels():
            with self.subTest(case=name):
                self.assertFalse(validator.is_valid(edited))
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
