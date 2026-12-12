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


def multi_site(**kw):
    """A 3-site claim: one sub-claim per site, no top-level fabric (task 143 finding 3)."""
    doc = claim(sites=3, single_fabric=False, accelerators=3 * 4096)
    del doc["fabric"]
    doc["site_claims"] = [{"site": s, "fabric": "hgx-h100-8gpu-400g-roce", "accelerators": 4096}
                          for s in ("site-a", "site-b", "site-c")]
    doc["useful_capacity"] = dict(doc["useful_capacity"], value=3 * 2111570)
    doc.update(kw)
    return doc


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
        errs = vf.validate_claim(claim(sites=3), self.profiles)
        self.assertTrue(any(e.startswith("sites > 1") for e in errs), errs)
        self.assertEqual(vf.validate_claim(multi_site(), self.profiles), [])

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


class Task143Findings(unittest.TestCase):
    """Regressions for dimaggi-cto's task 143 review (findings 3, 4, 5, 11, 12), each asserting the reason."""

    def setUp(self):
        self.profiles = vf.load_profiles(ROOT / "fabric" / "profiles")

    def test_f3_single_fabric_must_be_a_boolean_and_sites_required(self):
        big = claim(accelerators=155410)
        for value in (False, 0, None, "false"):
            doc = dict(big, single_fabric=value)
            errs = vf.validate_claim(doc, self.profiles)
            with self.subTest(single_fabric=value):
                self.assertTrue(errs, "a 155,410-accelerator claim must never pass")
                if value is not False:
                    self.assertTrue(any(e.startswith("single_fabric: required, a boolean") for e in errs), errs)
                else:
                    self.assertTrue(any(e.startswith("site_claims:") for e in errs), errs)
        doc = claim(); del doc["single_fabric"]
        self.assertTrue(any(e.startswith("single_fabric: required") for e in vf.validate_claim(doc, self.profiles)))
        doc = claim(); del doc["sites"]
        self.assertTrue(any(e.startswith("sites: required") for e in vf.validate_claim(doc, self.profiles)))

    def test_f3_each_site_is_checked_as_its_own_fabric(self):
        self.assertEqual(vf.validate_claim(multi_site(), self.profiles), [])
        doc = multi_site(); doc["site_claims"][1]["accelerators"] = 24577
        doc["accelerators"] = 4096 * 2 + 24577
        errs = vf.validate_claim(doc, self.profiles)
        self.assertTrue(any("site 'site-b'" in e and "exceed max_accelerators_per_fabric" in e for e in errs), errs)
        doc = multi_site(accelerators=4096 * 3 + 1)
        self.assertTrue(any("sum to" in e for e in vf.validate_claim(doc, self.profiles)))
        doc = multi_site(); doc["site_claims"].pop()
        self.assertTrue(any("2 sub-claims for sites 3" in e for e in vf.validate_claim(doc, self.profiles)))
        doc = multi_site(fabric="gb300-nvl72-800g")
        self.assertTrue(any(e.startswith("fabric: a multi-site claim") for e in vf.validate_claim(doc, self.profiles)))
        doc = multi_site(); doc["site_claims"][2]["site"] = "site-a"
        self.assertTrue(any("duplicate site" in e for e in vf.validate_claim(doc, self.profiles)))

    def test_f4_integer_fields_refuse_floats_so_the_size_check_cannot_be_skipped(self):
        bad = profile(); bad["scale_out"]["max_accelerators_per_fabric"] = 18432.0
        errs = vf.validate_profile(bad)
        self.assertTrue(any("max_accelerators_per_fabric: must be a positive integer" in e for e in errs), errs)
        self.assertTrue(vf.validate_claim(claim(fabric=bad, accelerators=155410), self.profiles))
        bad = profile(); bad["scale_up"]["domain_size"] = 72.0
        self.assertTrue(any("domain_size: must be a positive integer" in e for e in vf.validate_profile(bad)))

    def test_f5_dates_must_be_strict_yyyy_mm_dd(self):
        for value in ("20240731", "2024-W01", "2024-07-31T00:00:00", " 2024-07-31", 20240731, "2099-01-01"):
            p = profile(); p["provenance"]["scale_up.domain_size"]["as_of"] = value
            with self.subTest(as_of=value):
                self.assertTrue(any("as_of: must be an ISO date" in e for e in vf.validate_profile(p)))

    def test_f12_huge_numbers_are_refused_not_raised(self):
        for section, field in vf.REQUIRED:
            p = profile(); p[section][field] = 10 ** 400
            with self.subTest(field=field):
                self.assertTrue(any("magnitude" in e for e in vf.validate_profile(p)))
        p = profile("hgx-h100-8gpu-400g-roce"); p["storage"]["checkpoint_bandwidth_gbps_per_accelerator"] = 10 ** 400
        self.assertTrue(any("magnitude" in e for e in vf.validate_profile(p)))
        self.assertTrue(vf.validate_claim(claim(accelerators=10 ** 400), self.profiles))
        cap = {"value": 10 ** 400, "unit": "GPU-h", "measure": "useful_accelerator_hours", "horizon_hours": 720}
        self.assertTrue(any("useful_capacity.value" in e for e in vf.validate_claim(claim(useful_capacity=cap), self.profiles)))
        cap = {"value": 1, "unit": "GPU-h", "measure": "useful_accelerator_hours", "horizon_hours": 10 ** 400}
        self.assertTrue(any("horizon_hours" in e for e in vf.validate_claim(claim(useful_capacity=cap), self.profiles)))

    def test_f12_cli_turns_huge_numbers_into_a_refusal(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = profile(); p["scale_up"]["domain_size"] = 10 ** 400
            f = Path(d) / "huge.json"; f.write_text(json.dumps(p))
            r = subprocess.run([sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), str(f)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(json.loads(r.stdout)["passed"])


# fabric-qualification/v1 workload contract, version 1 (dimaggi-cto decision on internal tracker #150).
VECTORS = ROOT / "fabric" / "conformance" / "workload_requirements.json"


def _decode(value):
    """Vectors encode NaN as the string "NaN"."""
    if value == "NaN":
        return float("nan")
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    return value


class WorkloadContractV1(unittest.TestCase):
    """Contract version 1. Every row of the case table must pass."""

    def setUp(self):
        self.profiles = vf.load_profiles(ROOT / "fabric" / "profiles")
        self.vectors = json.loads(VECTORS.read_text())

    def test_contract_version(self):
        self.assertEqual(vf.WORKLOAD_CONTRACT_VERSION, 1)
        self.assertEqual(self.vectors["version"], 1)
        self.assertEqual(len(self.vectors["cases"]), 22)

    def test_case_table(self):
        for case in self.vectors["cases"]:
            fabric, req = _decode(case["fabric"]), _decode(case["requirements"])
            want = (case["expected"]["qualifies"], case["expected"]["reason_code"])
            with self.subTest(case=case["id"]):
                self.assertEqual(vf.check_workload_requirements(fabric, req), want)

    def test_case_table_through_validate_claim(self):
        """The same rows, as claims with an inline profile: the error starts with the reason code."""
        base = profile("hgx-h100-8gpu-400g-roce")
        paths = {"scale_up_domain": ("scale_up", "domain_size"),
                 "scale_out_gbps_per_accel": ("scale_out", "bandwidth_gbps_per_accelerator"),
                 "oversubscription": ("scale_out", "oversubscription"),
                 "checkpoint_gbps_per_accel": ("storage", "checkpoint_bandwidth_gbps_per_accelerator")}
        for case in self.vectors["cases"]:
            fabric, req = _decode(case["fabric"]), _decode(case["requirements"])
            p = copy.deepcopy(base)
            for key, (section, field) in paths.items():
                if key in fabric:
                    p[section][field] = fabric[key]
                else:
                    del p[section][field]
            errs = vf.validate_claim(claim(fabric=p, accelerators=8, workload_requirements=req,
                                           useful_capacity={"value": 8, "unit": "GPUs", "measure": "useful_accelerator_equivalents"}),
                                     self.profiles)
            code = case["expected"]["reason_code"]
            with self.subTest(case=case["id"]):
                if code is None:
                    self.assertEqual(errs, [])
                elif code == "fabric_invalid":
                    # A claim's inline profile is validated first: the profile refusal names the bad field.
                    self.assertTrue(errs and all(e.startswith("fabric (inline):") for e in errs), errs)
                else:
                    self.assertEqual(len(errs), 1, errs)
                    self.assertTrue(errs[0].startswith(code + ":"), errs)

    def test_never_raises_on_odd_inputs(self):
        ok = _decode(self.vectors["base"]["fabric"])
        req = self.vectors["base"]["requirements"]
        for fabric in (None, [], "x", {}, dict(ok, extra=1), dict(ok, scale_up_domain=float("inf")),
                       dict(ok, scale_out_gbps_per_accel=True), dict(ok, checkpoint_gbps_per_accel=0)):
            with self.subTest(fabric=fabric):
                self.assertEqual(vf.check_workload_requirements(fabric, req), (False, "fabric_invalid"))
        for r in ([], "x", 1, dict(req, min_checkpoint_gbps_per_accel=float("nan")),
                  dict(req, min_scale_out_gbps_per_accel=-1), dict(req, max_oversubscription=float("inf"))):
            with self.subTest(requirements=r):
                self.assertEqual(vf.check_workload_requirements(ok, r), (False, "bad_value"))

    def test_shipped_profiles(self):
        req = {"min_scale_up_domain": 8, "min_scale_out_gbps_per_accel": 50, "min_checkpoint_gbps_per_accel": 0.5}
        self.assertEqual(vf.check_workload_requirements(vf.fabric_view(self.profiles["hgx-h100-8gpu-400g-roce"]), req), (True, None))
        for pid in ("gb300-nvl72-800g", "vera-rubin-nvl72-1600g"):
            with self.subTest(profile=pid):
                self.assertEqual(vf.check_workload_requirements(vf.fabric_view(self.profiles[pid]), dict(req, min_checkpoint_gbps_per_accel=0)),
                                 (False, "checkpoint_null"))
        # 400 Gbps / oversubscription 7 = 57.1 per accelerator: a job needing 100 is refused even though it fits by count.
        self.assertEqual(vf.check_workload_requirements(vf.fabric_view(self.profiles["hgx-h100-8gpu-400g-roce"]),
                                                        dict(req, min_scale_out_gbps_per_accel=100)), (False, "scale_out"))

    def test_claim_without_the_key_stays_a_capacity_claim(self):
        self.assertEqual(vf.validate_claim(claim(), self.profiles), [])
        errs = vf.validate_claim(claim(workload_requirements=None), self.profiles)
        self.assertEqual(errs, ["empty_requirements: workload_requirements: a workload must state its requirements"])

    def test_example_workload_claim(self):
        doc = json.loads((ROOT / "fabric" / "examples" / "claim-workload-qualified.json").read_text())
        self.assertEqual(vf.validate_claim(doc, self.profiles), [])
        errs = vf.validate_claim(dict(doc, fabric="gb300-nvl72-800g"), self.profiles)
        self.assertTrue(errs and errs[0].startswith("checkpoint_null:"), errs)

    def test_multi_site_requirements_are_checked_per_site(self):
        req = {"min_scale_up_domain": 8, "min_scale_out_gbps_per_accel": 50, "min_checkpoint_gbps_per_accel": 0.5}
        for top in (req, None, "absent"):
            doc = multi_site()
            if top != "absent":
                doc["workload_requirements"] = top
            doc["site_claims"][1]["workload_requirements"] = req
            errs = vf.validate_claim(doc, self.profiles)
            with self.subTest(top_level=top):
                self.assertEqual(len(errs), 1, errs)
                self.assertTrue(errs[0].startswith("unknown_key: site_claims[1]"), errs)
        self.assertEqual(vf.validate_claim(multi_site(workload_requirements=req), self.profiles), [])
        # One site fails: the error names the first failing site, in claim order, and starts with its reason code.
        doc = multi_site(workload_requirements=req, accelerators=4096 * 3)
        doc["site_claims"][1]["fabric"] = "gb300-nvl72-800g"
        doc["site_claims"][2]["fabric"] = "vera-rubin-nvl72-1600g"
        errs = vf.validate_claim(doc, self.profiles)
        self.assertEqual(len(errs), 1, errs)
        self.assertTrue(errs[0].startswith("checkpoint_null: workload_requirements: site 'site-b':"), errs)
        doc = multi_site(workload_requirements=dict(req, min_scale_out_gbps_per_accel=100))
        self.assertTrue(vf.validate_claim(doc, self.profiles)[0].startswith("scale_out: workload_requirements: site 'site-a':"))

    def test_no_product_path_calls_validate_claim(self):
        """Contract: no placement path may call validate_claim without workload_requirements. In this
        repository only the validator itself and its tests call it; a new caller must be reviewed."""
        callers = []
        for path in ROOT.rglob("*.py"):
            if path.name.startswith("test_") or path == ROOT / "fabric" / "validate_fabric.py":
                continue
            if "validate_claim(" in path.read_text(errors="ignore"):
                callers.append(str(path.relative_to(ROOT)))
        self.assertEqual(callers, [])


if __name__ == "__main__":
    unittest.main()
