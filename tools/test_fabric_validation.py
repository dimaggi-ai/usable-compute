"""Tests for fabric/validate_fabric.py (tracker #143). Run: python -m unittest discover -s tools -p 'test_*.py'"""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fabric"))
import validate_fabric as vf  # noqa: E402

PROFILES = sorted((ROOT / "fabric" / "profiles").glob("*.json"))


def profile(name="gb300-nvl72-800g"):
    return json.loads((ROOT / "fabric" / "profiles" / f"{name}.json").read_text())


def claim(**kw):
    doc = json.loads((ROOT / "fabric" / "examples" / "claim-qualified.json").read_text())
    doc.update(kw)
    return doc


class Profiles(unittest.TestCase):
    def test_shipped_profiles_validate(self):
        self.assertEqual(len(PROFILES), 3)
        for p in PROFILES:
            with self.subTest(p=p.name):
                self.assertEqual(vf.validate_profile(json.loads(p.read_text())), [])

    def test_required_field_mutations_are_rejected(self):
        base = profile()
        for path in base["provenance"]:
            section, field = path.split(".")
            for mut in ("drop", "nan", "neg", "bool", "nosource", "nodate"):
                doc = copy.deepcopy(base)
                if mut == "drop": del doc[section][field]
                elif mut == "nan": doc[section][field] = float("nan")
                elif mut == "neg": doc[section][field] = -8
                elif mut == "bool": doc[section][field] = True
                elif mut == "nosource": doc["provenance"][path]["source"] = ""
                else: doc["provenance"][path]["as_of"] = "soon"
                with self.subTest(path=path, mut=mut):
                    self.assertTrue(vf.validate_profile(doc))

    def test_null_storage_needs_a_note_and_failure_domains_are_required(self):
        doc = profile(); doc["storage"].pop("note")
        self.assertTrue(vf.validate_profile(doc))
        doc = profile(); doc["failure_domains"] = []
        self.assertTrue(vf.validate_profile(doc))

    def test_stated_checkpoint_bandwidth_needs_dated_provenance(self):
        path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
        base = profile("hgx-h100-8gpu-400g-roce")
        self.assertEqual(vf.validate_profile(base), [])
        self.assertAlmostEqual(base["storage"]["checkpoint_bandwidth_gbps_per_accelerator"],
                               2e12 * 8 / 1e9 / 16384, places=3)
        for mut in ("drop", "nosource", "nodate", "nan"):
            doc = copy.deepcopy(base)
            if mut == "drop": del doc["provenance"][path]
            elif mut == "nosource": doc["provenance"][path]["source"] = " "
            elif mut == "nodate": doc["provenance"][path]["as_of"] = "2024"
            else: doc["storage"]["checkpoint_bandwidth_gbps_per_accelerator"] = float("nan")
            with self.subTest(mut=mut):
                self.assertTrue(vf.validate_profile(doc))


class Claims(unittest.TestCase):
    def setUp(self):
        self.profiles = vf.load_profiles(ROOT / "fabric" / "profiles")

    def test_qualified_claim_passes(self):
        self.assertEqual(vf.validate_claim(claim(), self.profiles), [])

    def test_claim_without_fabric_is_rejected(self):
        doc = json.loads((ROOT / "fabric" / "examples" / "claim-unqualified.json").read_text())
        errs = vf.validate_claim(doc, self.profiles)
        self.assertTrue(any("without a fabric" in e for e in errs))

    def test_fleet_larger_than_one_fabric_is_rejected_then_split_recovers(self):
        self.assertTrue(vf.validate_claim(claim(accelerators=18433), self.profiles))
        self.assertEqual(vf.validate_claim(claim(accelerators=18432), self.profiles), [])

    def test_multi_site_claim_cannot_be_one_fabric(self):
        self.assertTrue(vf.validate_claim(claim(sites=3), self.profiles))
        self.assertEqual(vf.validate_claim(claim(sites=3, single_fabric=False), self.profiles), [])

    def test_unknown_profile_and_bad_inline_profile_are_rejected(self):
        self.assertTrue(vf.validate_claim(claim(fabric="no-such-fabric"), self.profiles))
        bad = profile(); bad["scale_out"]["oversubscription"] = 0.5
        self.assertTrue(vf.validate_claim(claim(fabric=bad), self.profiles))
        self.assertEqual(vf.validate_claim(claim(fabric=profile()), self.profiles), [])

    def test_capacity_needs_a_known_measure(self):
        # Regression for an external review probe: any unit and any value used to pass.
        errs = vf.validate_claim(claim(useful_capacity={"value": 1e30, "unit": "bananas"}), self.profiles)
        self.assertTrue(any("measure" in e for e in errs))

    def test_useful_capacity_is_bounded_by_accelerators(self):
        cap = {"value": 4097, "unit": "GPUs", "measure": "useful_accelerator_equivalents"}
        self.assertTrue(vf.validate_claim(claim(useful_capacity=cap), self.profiles))
        cap = {"value": 4096 * 720 + 1, "unit": "GPU-h", "measure": "useful_accelerator_hours", "horizon_hours": 720}
        self.assertTrue(any("exceeds" in e for e in vf.validate_claim(claim(useful_capacity=cap), self.profiles)))
        cap = {"value": 10, "unit": "GPU-h", "measure": "useful_accelerator_hours"}
        self.assertTrue(any("horizon_hours" in e for e in vf.validate_claim(claim(useful_capacity=cap), self.profiles)))

    def test_evidence_class_cannot_be_self_promoted(self):
        errs = vf.validate_claim(claim(evidence_class="PRODUCTION_QUALIFIED"), self.profiles)
        self.assertTrue(any("cannot be granted" in e for e in errs))
        self.assertTrue(any("receipt" in e for e in vf.validate_claim(claim(evidence_class="MEASURED"), self.profiles)))
        receipt = {"source": "run log", "as_of": "2026-12-11", "cluster_id": "c1", "run_id": "r1"}
        self.assertEqual(vf.validate_claim(claim(evidence_class="MEASURED", measurement_receipt=receipt), self.profiles), [])
        self.assertTrue(vf.validate_claim(claim(evidence_class="MEASURED", measurement_receipt=dict(receipt, as_of="soon")), self.profiles))

    def test_future_dated_provenance_and_receipts_are_rejected(self):
        p = profile()
        for entry in p["provenance"].values():
            entry["as_of"] = "2999-01-01"
        errs = vf.validate_profile(p)
        self.assertTrue(errs and all("not after the reference date" in e for e in errs), errs)
        receipt = {"source": "run log", "as_of": "2999-01-01", "cluster_id": "c1", "run_id": "r1"}
        errs = vf.validate_claim(claim(evidence_class="MEASURED", measurement_receipt=receipt), self.profiles)
        self.assertTrue(any("not after the reference date" in e for e in errs), errs)

    def test_reference_date_can_be_pinned(self):
        p = profile()
        dates = sorted(e["as_of"] for e in p["provenance"].values())
        before = vf.dt.date.fromisoformat(dates[-1]) - vf.dt.timedelta(days=1)
        try:
            vf.REFERENCE_DATE = before
            self.assertTrue(vf.validate_profile(p))
            vf.REFERENCE_DATE = vf.dt.date.fromisoformat(dates[-1])
            self.assertEqual(vf.validate_profile(p), [])
        finally:
            vf.REFERENCE_DATE = None
        cli = [sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), "--as-of", before.isoformat(), str(PROFILES[0])]
        newest = max(json.loads(PROFILES[0].read_text())["provenance"].values(), key=lambda e: e["as_of"])["as_of"]
        r = subprocess.run(cli, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1 if newest > before.isoformat() else 0, r.stdout)

    def test_non_finite_capacity_is_rejected(self):
        self.assertTrue(vf.validate_claim(claim(useful_capacity={"value": float("nan"), "unit": "GPU-h"}), self.profiles))

    def test_cli_exit_codes(self):
        ex = ROOT / "fabric" / "examples"
        ok = subprocess.run([sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), str(ex / "claim-qualified.json"), *map(str, PROFILES)],
                            capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout)
        bad = subprocess.run([sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), str(ex / "claim-unqualified.json")],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        self.assertFalse(json.loads(bad.stdout)["passed"])


if __name__ == "__main__":
    unittest.main()
