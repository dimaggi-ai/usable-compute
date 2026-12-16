"""Tests for fabric/validate_fabric.py (tracker #143). Run: python -m unittest discover -s tools -p 'test_*.py'"""
import ast
import copy
import hashlib
import json
import subprocess
import sys
import tempfile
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
    def test_claim_site_fields_are_reserved_by_presence_only(self):
        doc = profile()
        doc["metadata"] = {"sites": 2}
        doc["scale_out"]["sites_note"] = "separate sites"
        doc["provenance"]["sites"] = {"source": "scenario", "as_of": "2024-07-31"}
        self.assertEqual(vf.validate_profile(doc), [])
        cases = {
            "sites": (2, 1, None, 10**5000),
            "single_fabric": (False, True, None),
            "site_claims": ([], [{"site": "a"}], None),
        }
        for section in (None, "scale_up", "scale_out", "storage"):
            block = doc if section is None else doc[section]
            for key, values in cases.items():
                path = f"{section}.{key}" if section else key
                for i, value in enumerate(values):
                    with self.subTest(path=path, case=i):
                        block[key] = value
                        errors = vf.validate_profile(doc)
                        self.assertEqual(errors, [f"{path}: belongs on a claim because a profile describes one fabric"])
                del block[key]
                self.assertEqual(vf.validate_profile(doc), [])

    def test_note_and_domain_names_require_text(self):
        for value in ("", "  ", True, 123, ["x"]):
            doc = profile()
            doc["storage"]["note"] = value
            with self.subTest(note=value):
                self.assertTrue(any("needs a note" in e for e in vf.validate_profile(doc)))
            doc["storage"]["note"] = "No published rate."
            doc["failure_domains"].append(value)
            with self.subTest(domain=value):
                self.assertTrue(any("failure_domains" in e for e in vf.validate_profile(doc)))
            doc["failure_domains"] = ["rack"]
            self.assertEqual(vf.validate_profile(doc), [])

    def test_optional_dated_entries_cannot_cite_missing_or_future_sources(self):
        doc = profile()
        for key in ("extra", "storage.checkpoint_bandwidth_gbps_per_accelerator"):
            entry = {"source": " ", "as_of": "2024-02-29"}
            doc["provenance"][key] = entry
            with self.subTest(key=key):
                self.assertTrue(any(key + "].source" in e for e in vf.validate_profile(doc)))
                entry.update(source="scenario", as_of="2999-01-01")
                self.assertTrue(any(key + "].as_of" in e for e in vf.validate_profile(doc)))
                entry["as_of"] = "2024-02-29"
                self.assertEqual(vf.validate_profile(doc), [])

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
                    negative = "must be > 0"
                    if field in {"domain_size", "max_accelerators_per_fabric"}:
                        negative = "must be a positive integer (an integer, not -8)"
                    elif field == "oversubscription":
                        negative = "must be >= 1 (1:N)"
                    expected = {
                        "drop": f"{path}: missing",
                        "nan": f"{path}: must be finite",
                        "neg": f"{path}: {negative}",
                        "bool": f"{path}: must be a number",
                        "nosource": f"provenance[{path}].source: must be non-empty",
                        "nodate": f"provenance[{path}].as_of: must be an ISO date, not after the reference date",
                    }
                    self.assertEqual(vf.validate_profile(doc), [expected[mut]])

    def test_null_storage_needs_a_note_and_failure_domains_are_required(self):
        doc = profile(); doc["storage"].pop("note")
        self.assertEqual(vf.validate_profile(doc), ["storage: a null checkpoint bandwidth needs a note saying why"])
        doc = profile(); doc["failure_domains"] = []
        self.assertEqual(vf.validate_profile(doc), ["failure_domains: must be a non-empty list"])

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
                expected = {
                    "drop": f"provenance[{path}]: missing (a stated checkpoint bandwidth needs a dated source)",
                    "nosource": f"provenance[{path}].source: must be non-empty",
                    "nodate": f"provenance[{path}].as_of: must be an ISO date, not after the reference date",
                    "nan": f"{path}: must be finite",
                }
                self.assertEqual(vf.validate_profile(doc), [expected[mut]])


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
        self.assertEqual(vf.validate_claim(claim(accelerators=18433), self.profiles),
                         ["accelerators 18433 exceed max_accelerators_per_fabric 18432: not one coherent cluster"])
        self.assertEqual(vf.validate_claim(claim(accelerators=18432), self.profiles), [])

    def test_multi_site_claim_cannot_be_one_fabric(self):
        errs = vf.validate_claim(claim(sites=3), self.profiles)
        self.assertTrue(any(e.startswith("sites > 1") for e in errs), errs)
        self.assertEqual(vf.validate_claim(multi_site(), self.profiles), [])

    def test_unknown_profile_and_bad_inline_profile_are_rejected(self):
        self.assertEqual(vf.validate_claim(claim(fabric="no-such-fabric"), self.profiles),
                         ["fabric: profile 'no-such-fabric' not found"])
        bad = profile(); bad["scale_out"]["oversubscription"] = 0.5
        self.assertEqual(vf.validate_claim(claim(fabric=bad), self.profiles),
                         ["fabric (inline): scale_out.oversubscription: must be >= 1 (1:N)"])
        self.assertEqual(vf.validate_claim(claim(fabric=profile()), self.profiles), [])

    def test_capacity_needs_a_known_measure(self):
        # Regression for an external review probe: any unit and any value used to pass.
        errs = vf.validate_claim(claim(useful_capacity={"value": 1e30, "unit": "bananas"}), self.profiles)
        self.assertTrue(any("measure" in e for e in errs))

    def test_useful_capacity_is_bounded_by_accelerators(self):
        cap = {"value": 4097, "unit": "GPUs", "measure": "useful_accelerator_equivalents"}
        self.assertEqual(vf.validate_claim(claim(useful_capacity=cap), self.profiles),
                         ["useful_capacity: 4097 useful accelerator-equivalents exceeds the 4096 accelerators claimed"])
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
        invalid = claim(evidence_class="MEASURED", measurement_receipt=dict(receipt, as_of="soon"))
        self.assertEqual(vf.validate_claim(invalid, self.profiles),
                         ["measurement_receipt.as_of: must be an ISO date, not after the reference date"])

    def test_future_dated_provenance_and_receipts_are_rejected(self):
        p = profile()
        for entry in p["provenance"].values():
            entry["as_of"] = "2999-01-01"
        errs = vf.validate_profile(p)
        self.assertTrue(errs and all("not after the reference date" in e for e in errs), errs)
        receipt = {"source": "run log", "as_of": "2999-01-01", "cluster_id": "c1", "run_id": "r1"}
        errs = vf.validate_claim(claim(evidence_class="MEASURED", measurement_receipt=receipt), self.profiles)
        self.assertTrue(any("not after the reference date" in e for e in errs), errs)

    def test_reference_date_cannot_admit_future_provenance(self):
        today = vf.dt.datetime.now(vf.dt.timezone.utc).date()
        future = today + vf.dt.timedelta(days=1)
        doc = profile()
        for entry in doc["provenance"].values():
            entry["as_of"] = future.isoformat()
        try:
            vf.REFERENCE_DATE = future
            with self.subTest(path="library"):
                expected = [f"provenance[{path}].as_of: must be an ISO date, not after the reference date"
                            for path in doc["provenance"]]
                self.assertCountEqual(vf.validate_profile(doc), expected)
        finally:
            vf.REFERENCE_DATE = None
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_text(json.dumps(doc))
            cli = [sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), "--as-of"]
            for value in (today.strftime("%Y%m%d"), "2024-W01-1", "2099-01-01", future.isoformat()):
                with self.subTest(value=value):
                    run = subprocess.run([*cli, value, str(path)], text=True, capture_output=True)
                    self.assertEqual(run.returncode, 2, run.stdout)
                    self.assertIn("--as-of", run.stderr)
            for entry in doc["provenance"].values():
                entry["as_of"] = today.isoformat()
            path.write_text(json.dumps(doc))
            run = subprocess.run([*cli, today.isoformat(), str(path)], text=True, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_reference_date_can_be_pinned(self):
        p = profile()
        dates = sorted(e["as_of"] for e in p["provenance"].values())
        before = vf.dt.date.fromisoformat(dates[-1]) - vf.dt.timedelta(days=1)
        try:
            vf.REFERENCE_DATE = before
            expected = [f"provenance[{path}].as_of: must be an ISO date, not after the reference date"
                        for path, source in p["provenance"].items() if source["as_of"] > before.isoformat()]
            self.assertCountEqual(vf.validate_profile(p), expected)
            vf.REFERENCE_DATE = vf.dt.date.fromisoformat(dates[-1])
            self.assertEqual(vf.validate_profile(p), [])
        finally:
            vf.REFERENCE_DATE = None
        target = ROOT / "fabric" / "profiles" / "gb300-nvl72-800g.json"
        cli = [sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), "--as-of", before.isoformat(), str(target)]
        r = subprocess.run(cli, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertCountEqual(json.loads(r.stdout)["errors"][str(target)], expected)

    def test_non_finite_capacity_is_rejected(self):
        cap = dict(claim()["useful_capacity"], value=float("nan"))
        self.assertEqual(vf.validate_claim(claim(useful_capacity=cap), self.profiles),
                         ["useful_capacity.value: must be a finite number >= 0 (magnitude <= 1e15)"])

    def test_cli_exit_codes(self):
        ex = ROOT / "fabric" / "examples"
        ok = subprocess.run([sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), str(ex / "claim-qualified.json"), *map(str, PROFILES)],
                            capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout)
        bad = subprocess.run([sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), str(ex / "claim-unqualified.json")],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        report = json.loads(bad.stdout)
        self.assertFalse(report["passed"])
        errors = report["errors"][str(ex / "claim-unqualified.json")]
        self.assertTrue(any(e.startswith("fabric: missing") for e in errors), errors)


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
        self.assertEqual(vf.validate_claim(claim(fabric=bad, accelerators=155410), self.profiles),
                         ["fabric (inline): scale_out.max_accelerators_per_fabric: "
                          "must be a positive integer (an integer, not 18432.0)"])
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
        for hours in (720, 720.0):
            with self.subTest(horizon_type=type(hours)):
                doc = claim(accelerators=10 ** 400)
                doc["useful_capacity"]["horizon_hours"] = hours
                self.assertEqual(vf.validate_claim(doc, self.profiles),
                                 ["accelerators: must be a positive integer"])
        cap = {"value": 10 ** 400, "unit": "GPU-h", "measure": "useful_accelerator_hours", "horizon_hours": 720}
        self.assertTrue(any("useful_capacity.value" in e for e in vf.validate_claim(claim(useful_capacity=cap), self.profiles)))
        cap = {"value": 1, "unit": "GPU-h", "measure": "useful_accelerator_hours", "horizon_hours": 10 ** 400}
        self.assertTrue(any("horizon_hours" in e for e in vf.validate_claim(claim(useful_capacity=cap), self.profiles)))

    def test_f12_oversized_evidence_is_refused_without_formatting_it(self):
        huge = 10 ** 5000
        for value in (huge, [huge], {"nested": huge}, None, "x" * 5000):
            with self.subTest(value_type=type(value)):
                errors = vf.validate_claim(claim(evidence_class=value), self.profiles)
                self.assertEqual(len(errors), 1)
                self.assertTrue(errors[0].startswith("evidence_class: must be a string in "), errors)
                self.assertLess(len(errors[0]), 256)
        self.assertEqual(vf.validate_claim(claim(evidence_class="SIMULATED"), self.profiles), [])

    def test_f12_cli_turns_huge_numbers_into_a_refusal(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = profile(); p["scale_up"]["domain_size"] = 10 ** 400
            f = Path(d) / "huge.json"; f.write_text(json.dumps(p))
            r = subprocess.run([sys.executable, str(ROOT / "fabric" / "validate_fabric.py"), str(f)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)
        report = json.loads(r.stdout)
        self.assertFalse(report["passed"])
        self.assertEqual(report["errors"][str(f)], ["scale_up.domain_size: magnitude must not exceed 1e15"])

    def test_f12_cli_refuses_unrepresentable_counts_and_continues_batch(self):
        import tempfile
        doc = claim()
        doc["useful_capacity"]["horizon_hours"] = 720.0
        valid = json.dumps(doc)
        with tempfile.TemporaryDirectory() as d:
            for digits, reason in ((401, "accelerators: must be a positive integer"), (5001, "unreadable:")):
                with self.subTest(digits=digits):
                    bad = Path(d) / "bad.json"
                    good = Path(d) / "good.json"
                    good.write_text(valid)
                    # Keep Python's integer conversion guard active without converting the fixture here.
                    bad.write_text(valid.replace('"accelerators": 4096', '"accelerators": 1' + '0' * (digits - 1)))
                    cli = [sys.executable, "-X", "int_max_str_digits=4300",
                           str(ROOT / "fabric" / "validate_fabric.py"), str(bad), str(good)]
                    r = subprocess.run(cli, capture_output=True, text=True)
                    self.assertEqual(r.returncode, 1, r.stderr)
                    self.assertEqual(r.stderr, "")
                    result = json.loads(r.stdout)
                    self.assertFalse(result["passed"])
                    self.assertEqual(list(result["errors"]), [str(bad)])
                    self.assertTrue(result["errors"][str(bad)][0].startswith(reason), result)


class FileReads(unittest.TestCase):
    def run_cli(self, directory, *documents, passed=False):
        cli = [sys.executable, "-X", "int_max_str_digits=4300", str(ROOT / "fabric" / "validate_fabric.py"),
               "--profiles", str(directory), *map(str, documents)]
        run = subprocess.run(cli, capture_output=True, text=True, timeout=15)
        self.assertEqual(run.stderr, "")
        self.assertEqual(run.returncode, 0 if passed else 1, run.stdout)
        report = json.loads(run.stdout)
        self.assertEqual(report["schema"], vf.SCHEMA)
        self.assertIs(report["passed"], passed)
        return report["errors"]

    def test_cli_diagnoses_site_fields_in_standalone_inline_and_referenced_profiles(self):
        doc = json.loads((ROOT / "fabric" / "examples" / "claim-workload-qualified.json").read_text())
        p = profile(doc["fabric"])
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "profiles"
            directory.mkdir()
            source = directory / "fabric.json"
            inline, named = Path(tmp) / "inline.json", Path(tmp) / "named.json"
            named.write_text(json.dumps(doc), encoding="utf-8")
            for section in (None, "scale_out"):
                with self.subTest(section=section):
                    block = p if section is None else p[section]
                    block.update(sites=2, single_fabric=False)
                    source.write_text(json.dumps(p), encoding="utf-8")
                    inline.write_text(json.dumps(dict(doc, fabric=p)), encoding="utf-8")
                    self.assertEqual(vf.load_profiles(directory), {})
                    # Unselected profiles in the registry do not invalidate unrelated documents.
                    self.assertEqual(self.run_cli(directory, PROFILES[0], passed=True), {})
                    errors = self.run_cli(directory, source, inline, named)
                    self.assertEqual(set(errors), set(map(str, (source, inline, named))))
                    for path in (source, inline, named):
                        reasons = errors[str(path)]
                        if path != source:
                            self.assertTrue(reasons[0].startswith("fabric_invalid:"), reasons)
                        for key in ("sites", "single_fabric"):
                            field = f"{section}.{key}" if section else key
                            self.assertTrue(any(f"{field}: belongs on a claim" in e for e in reasons), reasons)
                    del block["sites"], block["single_fabric"]
                    source.write_text(json.dumps(p), encoding="utf-8")
                    inline.write_text(json.dumps(dict(doc, fabric=p)), encoding="utf-8")
                    self.assertEqual(vf.load_profiles(directory), {p["id"]: p})
                    self.assertEqual(self.run_cli(directory, source, inline, named, passed=True), {})

    def test_cli_reports_each_unreadable_file_and_checks_the_rest(self):
        # Deep enough to reach the JSON decoder's recursion limit on CPython 3.11–3.14.
        depth = 250_000
        cases = {"broken": b"{", "encoding": b"\xff", "number": b"1" + b"0" * 5000,
                 "nested": b"[" * depth + b"]" * depth, "directory": None}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles = root / "profiles"
            profiles.mkdir()
            unreadable = []
            documents = []
            for directory in (profiles, root):
                for name, data in cases.items():
                    path = directory / (name + ".json")
                    if data is None:
                        path.mkdir()
                    else:
                        path.write_bytes(data)
                    unreadable.append(str(path))
                    if directory == root:
                        documents.append(path)
            (profiles / "valid.json").write_text(json.dumps(profile()), encoding="utf-8")
            good, bad = root / "good.json", root / "bad.json"
            good.write_text(json.dumps(claim()), encoding="utf-8")
            bad.write_text(json.dumps(claim(fabric="unknown")), encoding="utf-8")
            errors = self.run_cli(profiles, *documents, profiles / "broken.json", good, bad)
            self.assertEqual(errors.pop(str(bad)), ["fabric: profile 'unknown' not found"])
            self.assertCountEqual(errors, unreadable)
            for path in unreadable:
                with self.subTest(path=path):
                    self.assertEqual(len(errors[path]), 1)
                    self.assertTrue(errors[path][0].startswith("unreadable: "), errors[path])
                    self.assertLess(len(errors[path][0]), 256)

    def test_profile_read_error_is_reported_even_if_unused_then_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            good = directory / "valid.json"
            good.write_text(json.dumps(profile()), encoding="utf-8")
            path = directory / "second.json"
            path.write_bytes(b"{")
            with self.assertRaises(json.JSONDecodeError):
                vf.load_profiles(directory)
            errors = self.run_cli(directory, good)
            self.assertEqual(list(errors), [str(path)])
            self.assertTrue(errors[str(path)][0].startswith("unreadable: "), errors)
            other = profile("hgx-h100-8gpu-400g-roce")
            path.write_text(json.dumps(other), encoding="utf-8")
            self.assertEqual(vf.load_profiles(directory)[other["id"]], other)
            self.assertEqual(self.run_cli(directory, good, path, passed=True), {})

    def test_unreadable_profile_directory_is_reported_by_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent"
            self.assertEqual(vf.load_profiles(missing), {})
            errors = self.run_cli(missing, PROFILES[0])
            self.assertEqual(list(errors), [str(missing)])
            self.assertTrue(errors[str(missing)][0].startswith("unreadable: "), errors)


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
                    self.assertTrue(errs[0].startswith("fabric_invalid:"), errs)
                    self.assertTrue(any(e.startswith("fabric (inline):") for e in errs), errs)
                else:
                    self.assertEqual(len(errs), 1, errs)
                    self.assertTrue(errs[0].startswith(code + ":"), errs)

    def test_requirement_errors_precede_fabric_resolution(self):
        req = self.vectors["base"]["requirements"]
        invalid = profile()
        del invalid["scale_out"]["oversubscription"]
        for fabric, detail in ((None, "fabric: missing"), ("nope", "fabric: profile 'nope' not found"),
                               (invalid, "fabric (inline): scale_out.oversubscription: missing")):
            for requirements, expected in ((None, "empty_requirements"), ({}, "empty_requirements"),
                                           (False, "bad_value"), (dict(req, extra=1), "unknown_key"),
                                           ({"min_scale_up_domain": 1}, "missing_key"), (req, "fabric_invalid")):
                with self.subTest(fabric=detail, reason=expected):
                    doc = claim(workload_requirements=requirements)
                    if fabric is None:
                        del doc["fabric"]
                    else:
                        doc["fabric"] = fabric
                    errors = vf.validate_claim(doc, self.profiles)
                    self.assertTrue(errors[0].startswith(expected + ":"), errors)
                    self.assertTrue(any(e.startswith(detail) for e in errors), errors)

    def test_named_profile_is_checked_even_if_caller_supplied_the_mapping(self):
        req = dict(self.vectors["base"]["requirements"], min_scale_out_gbps_per_accel=50)
        p = profile("hgx-h100-8gpu-400g-roce")
        doc = claim(fabric=p["id"], workload_requirements=req)
        invalid = copy.deepcopy(p)
        del invalid["scale_out"]["max_accelerators_per_fabric"]
        for requirements, reason in ((req, "fabric_invalid"), (None, "empty_requirements")):
            with self.subTest(reason=reason):
                errs = vf.validate_claim(dict(doc, workload_requirements=requirements), {p["id"]: invalid})
                self.assertTrue(errs[0].startswith(reason + ":"), errs)
                self.assertIn("scale_out.max_accelerators_per_fabric: missing", errs[1])
        self.assertEqual(vf.validate_claim(doc, {p["id"]: p}), [])

    def test_claim_site_fields_cannot_be_hidden_in_a_selected_profile(self):
        req = dict(self.vectors["base"]["requirements"], min_scale_out_gbps_per_accel=50)
        p = profile("hgx-h100-8gpu-400g-roce")
        named = claim(fabric=p["id"], workload_requirements=req)
        split = multi_site(workload_requirements=req)
        split["site_claims"][1]["fabric"] = p
        p["storage"]["site_claims"] = []
        self.assertEqual(vf.check_workload_requirements(vf.fabric_view(p), req), (False, "fabric_invalid"))
        for doc, registry in ((named, {p["id"]: p}), (split, self.profiles), (claim(fabric=p), {})):
            errors = vf.validate_claim(doc, registry)
            self.assertTrue(errors)
            if "workload_requirements" in doc:
                self.assertTrue(errors[0].startswith("fabric_invalid:"), errors)
            self.assertIn("storage.site_claims:", errors[-1])
        del p["storage"]["site_claims"]
        self.assertEqual(vf.check_workload_requirements(vf.fabric_view(p), req), (True, None))
        self.assertEqual(vf.validate_claim(named, {p["id"]: p}), [])
        self.assertEqual(vf.validate_claim(split, self.profiles), [])
        self.assertEqual(vf.validate_claim(claim(fabric=p), {}), [])

    def test_no_selected_fabric_gets_only_claim_errors_for_valid_requirements(self):
        req = self.vectors["base"]["requirements"]
        multi = multi_site()
        del multi["site_claims"]
        for doc, prefix in ((claim(single_fabric=0), "single_fabric: required"),
                            (multi, "site_claims: a multi-site claim")):
            for requirements in (None, {}, req):
                with self.subTest(claim=prefix, requirements=requirements):
                    errors = vf.validate_claim(dict(doc, workload_requirements=requirements), self.profiles)
                    if requirements != req:
                        self.assertTrue(errors[0].startswith("empty_requirements:"), errors)
                        errors = errors[1:]
                    self.assertEqual(len(errors), 1, errors)
                    self.assertTrue(errors[0].startswith(prefix), errors)

    def test_non_object_stays_in_site_order(self):
        req = dict(self.vectors["base"]["requirements"], min_scale_out_gbps_per_accel=50)
        for later in ("gb300-nvl72-800g", "hgx-h100-8gpu-400g-roce"):
            doc = multi_site(workload_requirements=req)
            doc["site_claims"][0] = "not-a-dict"
            doc["site_claims"][1]["fabric"] = later
            with self.subTest(later=later):
                errs = vf.validate_claim(doc, self.profiles)
                self.assertTrue(errs[0].startswith("fabric_invalid: workload_requirements: site 'site_claims[0]':"), errs)
                self.assertEqual(errs[1:], ["site_claims[0]: must be an object"])
                doc["workload_requirements"] = None
                self.assertTrue(vf.validate_claim(doc, self.profiles)[0].startswith("empty_requirements:"))

    def test_profile_mapping_must_match_the_requested_id(self):
        p = profile("hgx-h100-8gpu-400g-roce")
        wrong_name = "gb300-nvl72-800g"
        req = dict(self.vectors["base"]["requirements"], min_scale_out_gbps_per_accel=50)
        doc = claim(fabric=wrong_name, workload_requirements=req)
        errs = vf.validate_claim(doc, {wrong_name: p})
        self.assertTrue(errs and errs[0].startswith("fabric_invalid:"), errs)
        self.assertIn("id", errs[1])
        doc["fabric"] = p["id"]
        self.assertEqual(vf.validate_claim(doc, {p["id"]: p}), [])

    def test_unknown_keys_of_mixed_types_do_not_raise(self):
        fabric = self.vectors["base"]["fabric"]
        for key in (1, 10**5000, None):
            req = {key: 1, "foo": 1}
            with self.subTest(key_type=type(key)):
                self.assertEqual(vf.check_workload_requirements(fabric, req), (False, "unknown_key"))
                doc = multi_site()
                doc["site_claims"][0].update(req)
                self.assertTrue(vf.validate_claim(doc, self.profiles)[0].startswith("site_claims[0]: unknown keys"))

    def test_unresolved_site_is_not_dropped_from_workload_order(self):
        req = dict(self.vectors["base"]["requirements"], min_scale_out_gbps_per_accel=50)
        for next_profile in ("hgx-h100-8gpu-400g-roce", "gb300-nvl72-800g"):
            doc = multi_site(workload_requirements=req)
            a, b = doc["site_claims"][:2]
            a["fabric"] = "nope"
            b["fabric"] = next_profile
            with self.subTest(next_profile=next_profile):
                errs = vf.validate_claim(doc, self.profiles)
                self.assertTrue(errs[0].startswith("fabric_invalid: workload_requirements: site 'site-a':"), errs)
                self.assertEqual(errs[1:], ["site_claims[0].fabric: profile 'nope' not found"])
                a["fabric"] = "hgx-h100-8gpu-400g-roce"
                if next_profile == "gb300-nvl72-800g":
                    errs = vf.validate_claim(doc, self.profiles)
                    self.assertTrue(errs[0].startswith("checkpoint_null: workload_requirements: site 'site-b':"), errs)
                    b["fabric"] = a["fabric"]
                self.assertEqual(vf.validate_claim(doc, self.profiles), [])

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
        """Contract: no placement path may call validate_claim without workload_requirements.

        An AST inventory of every non-test module must equal the reviewed caller set exactly. It
        fails closed on new or hidden callers, aliases, mirrors and dynamic lookups, and checks the
        two vertical-stack placement guards structurally (see CallerInventory below)."""
        self.assertEqual(caller_inventory_violations(ROOT), [])

# ---------------------------------------------------------------------------
# Caller inventory for validate_claim (JOIN-1). Test-only helper: it reads source and never imports it.
#
# validate_claim treats a claim without the workload_requirements key as a pure capacity claim, so a
# placement path that calls it without that key silently skips the workload check. Every reference to
# the canonical validator, to the kit's own validate_claim and to anything named validate_claim is
# inventoried per (file, enclosing function, kind, detail). The inventory must match the reviewed set
# exactly, with each reviewed site occurring once. No file or directory is exempt.
#
# This is a bounded source inventory, not a Python sandbox. Dynamic code, global namespaces, frame
# access and passing around loader or reflection primitives require review at their source. Direct
# loaders of unrelated static targets and data lookups are permitted. The sole module-registration
# exception is the existing reliability loader. Comments and ordinary message strings are ignored.
#
# Reviewed sites (each is expected only when its component is present, so #11 standalone has none):
# - coherent-cluster-kit: the kit defines its own validate_claim (fabric_validator.py), a capacity-only
#   v1.1 check whose ok_for_admission is always False. Five reviewed files call it from exact functions.
#   _canonical_v1 passes a v1 document to the canonical validator and returns CONTRACT_VALID, never
#   admission.
# - vertical-stack: both complete module ASTs must match the reviewed sources. A change anywhere in
#   either module needs review, including later bindings, decorators and helper functions. The
#   caller inventory and structural checks below run independently for actionable diagnostics.
#   Exactly two placement guards, require_qualified_fabric (fabric_qualification.py)
#   and FabricProfile.validation_errors (dispatch/dynamic_router.py). Each must take mandatory
#   accelerators and workload_requirements parameters without defaults and pass the actual claim to
#   validate_claim(claim, {}) unconditionally. Only Dispatch may first tighten oversubscription, via
#   the exact reviewed helper below. The wrapper must raise on errors. Dispatch may return them
#   directly or immediately under 'if errors:'. No vertical-stack module may reach any other canonical
#   function (no local mirror, no production profile validation).
# - fabric_qualification.py may reach the canonical validator either by import or through the
#   reviewed file-relative loader: CANONICAL_VALIDATOR_PATH ending in fabric/validate_fabric.py,
#   load_canonical_validator() called once at module level with no arguments, and
#   validate_claim = <loaded>.validate_claim re-exported for the router. Only the router may import
#   that re-export, and nothing outside the module may reach its loader internals.
# Test modules (test_*.py) are not product paths and are not inventoried. A product module that
# imports a test module is a violation.
# ---------------------------------------------------------------------------

CANONICAL_FILE = "fabric/validate_fabric.py"
KIT_ROOT = "coherent-cluster-kit"
KIT_FILE = KIT_ROOT + "/measurement-kit/fabric_validator.py"
VS_ROOT = "vertical-stack"
QUAL = VS_ROOT + "/fabric_qualification.py"
ROUTER = VS_ROOT + "/dispatch/dynamic_router.py"
VS_GUARDS = {QUAL: "require_qualified_fabric", ROUTER: "FabricProfile.validation_errors"}
# To add a revision, review the complete source and compute _module_ast_sha256(ast.parse(source))
# from that revision. Never derive the expected values from the checkout under test.
_REVIEWED_MODULES = {
    QUAL: {"f05d666a82e94823565dea209e705370bdc9cdca3872c4c069d81766e46c4034"},
    ROUTER: {"1e300fddfbd6c63bad7325bca6e09182e1cb21cba372d9bfa4e04689150c9115"},
}
GUARD_PARAMS = ("accelerators", "workload_requirements")
REEXPORT_MODULE = "fabric_qualification"
# The canonical validator's public functions. vertical-stack may define, import or reach none of them
# except validate_claim, and that only from the two guards.
CANONICAL_API = frozenset({"validate_claim", "validate_profile", "validate_document", "load_profiles",
                           "check_workload_requirements", "fabric_view", "validate_files"})
VS_FORBIDDEN_API = CANONICAL_API - {"validate_claim"}
LOADER_FN = "load_canonical_validator"
CAP_FN = "_cap_dispatch_workload_requirements"
GUARD_NAMES = frozenset({"require_qualified_fabric", "FabricProfile", "validation_errors", CAP_FN,
                         "ValidationResult", "ok_for_admission", "DISPATCH_MAX_OVERSUBSCRIPTION",
                         "_is_valid_finite_requirement_number", "_ALLOWED_WORKLOAD_KEYS",
                         "_REQUIRED_WORKLOAD_KEYS", "_MAX_MAGNITUDE"})
WRAPPER_PRIVATE = frozenset({LOADER_FN, "_CANONICAL_VALIDATOR", "CANONICAL_VALIDATOR_PATH"})
WRAPPER_EXPORTS = ("validate_claim", "SCHEMA", "WORKLOAD_CONTRACT_VERSION", "REQUIRED_REQUIREMENTS",
                   "OPTIONAL_REQUIREMENTS", "REASON_CODES")
WRAPPER_CONTRACT_LOOKUPS = ("validate_claim", "check_workload_requirements", "fabric_view")
WATCHED_STRINGS = ("validate_claim", "validate_fabric", "fabric_validator", REEXPORT_MODULE) + tuple(
    sorted(WRAPPER_PRIVATE | GUARD_NAMES))
# Loader -> (positional index, keyword) of its target argument.
SOURCE_LOADERS = {"import_module": (0, "name"), "__import__": (0, "name"), "find_spec": (0, "name"),
                  "spec_from_loader": (0, "name"), "spec_from_file_location": (1, "location"),
                  "SourceFileLoader": (1, "path"), "load_source": (1, "pathname"),
                  "run_path": (0, "path_name"), "run_module": (0, "mod_name"), "reload": (0, "module")}
# Lookup -> positional index of the attribute name.
NAME_LOOKUPS = {"getattr": 1, "hasattr": 1, "setattr": 1, "delattr": 1, "attrgetter": 0,
                "methodcaller": 0, "__getattribute__": 0, "__setattr__": 0, "__delattr__": 0}
ATTRIBUTE_WRITES = frozenset({"setattr", "delattr", "__setattr__", "__delattr__"})
CODE_EXEC = frozenset({"eval", "exec", "compile"})
NAMESPACES = frozenset({"globals", "vars", "locals"})
BUILTIN_OPS = CODE_EXEC | NAMESPACES | {"__import__", "getattr", "hasattr", "setattr", "delattr"}
FRAME_ACCESS = frozenset({"currentframe", "_getframe", "f_back", "f_locals", "f_globals",
                          "__globals__", "__builtins__", "__closure__", "__code__"})
SENSITIVE_OPS = BUILTIN_OPS | SOURCE_LOADERS.keys() | NAME_LOOKUPS.keys() | FRAME_ACCESS
PROTECTED_ATTRIBUTES = (GUARD_NAMES | WRAPPER_PRIVATE | SENSITIVE_OPS |
                        {"dataclass", "property", "isfinite", "module_from_spec", "exec_module", "__new__"})
MODULE_KINDS = (("canonical-module",), ("kit-module",), ("fabric-package",), ("reexport-module",))


def _kit_allowed():
    sites = {
        (KIT_FILE, "<module>", "def", "validate_claim"),
        (KIT_FILE, "main", "call", "local"),
        (KIT_FILE, "_canonical_v1", "import", "canonical-module"),
        (KIT_FILE, "_canonical_v1", "call", "canonical"),
        (KIT_FILE, "_canonical_v1", "module-attr", "load_profiles"),
        (KIT_FILE, "_canonical_v1", "module-attr", "__file__"),
    }
    for path, function in (("measurement-kit/collector.py", "run_dry_run"),
                           ("cluster-qual-app/mcp_server.py", "handle_rpc"),
                           ("decision-fabric-bridge/k8s_dra_kueue_export.py", "export_k8s_manifests"),
                           ("decision-fabric-bridge/pricing_engine.py", "price_coherent_cluster")):
        sites.add((f"{KIT_ROOT}/{path}", "<module>", "import", "kit:validate_claim"))
        sites.add((f"{KIT_ROOT}/{path}", function, "call", "kit"))
    return sites


def _wrapper_allowed():
    """The reviewed loader shape in fabric_qualification.py: allowed when present, each site once."""
    sites = {(QUAL, "<module>", "loader-fn-call", "no-args"),
             (QUAL, LOADER_FN, "loader", "canonical"),
             (QUAL, "<module>", "bind", "canonical")}
    sites |= {(QUAL, LOADER_FN, "lookup", name) for name in WRAPPER_CONTRACT_LOOKUPS}
    sites |= {(QUAL, "<module>", "module-attr", name) for name in WRAPPER_EXPORTS}
    return sites


def _is_test_module(rel):
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("test_") and name.endswith(".py")


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _scope_nodes(root, *, include_headers=False):
    """Nodes that belong to this scope, without descending into nested functions or classes."""
    stack = list(ast.iter_child_nodes(root))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))
        elif include_headers:
            # A walrus in a decorator, base, keyword or default executes in the enclosing
            # scope. Nested parameters and bodies themselves do not bind names there.
            if not isinstance(node, ast.Lambda):
                stack.extend(node.decorator_list)
            if isinstance(node, ast.ClassDef):
                stack.extend(node.bases)
                stack.extend(node.keywords)
            else:
                stack.extend(node.args.defaults)
                stack.extend(d for d in node.args.kw_defaults if d is not None)


def _bindings(scope):
    """All possible bindings within one scope, including deletes and conditional overrides."""
    bindings = {}
    for n in _scope_nodes(scope, include_headers=True):
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            name = n.id
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler,
                            ast.MatchAs, ast.MatchStar)):
            name = n.name
        elif isinstance(n, ast.MatchMapping):
            name = n.rest
        elif isinstance(n, ast.arg):
            name = n.arg
        elif isinstance(n, ast.alias):
            name = n.asname or n.name.split(".")[0]
        else:
            continue
        if name:
            bindings.setdefault(name, []).append(n)
    if isinstance(scope, ast.Module):
        for n in ast.walk(scope):
            if isinstance(n, ast.Global):
                for name in n.names:
                    bindings.setdefault(name, []).append(n)
    return bindings


def _dotted(node):
    """'a.b.c' for a pure Name/Attribute chain, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([node.id] + parts[::-1])
    return None


class _FileInventory(ast.NodeVisitor):
    """Collect (scope, kind, detail, node) sites for one module. Name binding is file-wide on purpose:
    shadowing cannot hide a reference, it can only add one."""

    def __init__(self, rel, tree, reexport_vetted=False):
        self.rel, self.tree, self.sites, self.scope, self.funcs = rel, tree, [], [], []
        self.in_vs = rel.startswith(VS_ROOT + "/")
        self.reexport_vetted = reexport_vetted
        self.aliases = {}  # name -> ("canonical-module",) | ("kit-module",) | ("fabric-package",) |
        #                    ("reexport-module",) | (origin, attr)
        self.operations = {name: name for name in BUILTIN_OPS}
        self.builtins = {"builtins"}
        self.sys_names = {"sys"}
        self.scopes = {}
        self.local_watched = {n.name for n in tree.body
                              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "validate_claim"}
        self.call_funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        self.attr_values = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        # A literal membership test, as in the dashboard template, cannot expose the mapping.
        self.membership_reads = {id(n.comparators[0]) for n in ast.walk(tree)
                                 if isinstance(n, ast.Compare) and isinstance(n.left, ast.Constant)
                                 and len(n.ops) == 1 and isinstance(n.ops[0], (ast.In, ast.NotIn))}
        self.imported = {n.asname or n.name.split(".")[0] for n in _scope_nodes(tree) if isinstance(n, ast.alias)}
        for node in ast.walk(tree):  # bind aliases before visiting so order cannot hide a use
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self._bind(node)
        for _ in range(3):  # assignment aliases, to a fixed point for short chains
            for node in ast.walk(tree):
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if len(targets) == 1 and isinstance(targets[0], ast.Name):
                        kind = self._value_alias(node.value)
                        if kind and targets[0].id not in self.aliases:
                            self.aliases[targets[0].id] = kind
                        op = self._operation(node.value)
                        if op:
                            self.operations.setdefault(targets[0].id, op)

    def _operation(self, node):
        if isinstance(node, ast.Name):
            return self.operations.get(node.id)
        if isinstance(node, ast.Attribute):
            if node.attr in SOURCE_LOADERS or node.attr in NAME_LOOKUPS:
                return node.attr
            if _dotted(node.value) in self.builtins and node.attr in BUILTIN_OPS:
                return node.attr
        return None

    # -- binding ---------------------------------------------------------------------------------
    @staticmethod
    def _module_kind(dotted):
        tail = dotted.rsplit(".", 1)[-1]
        if tail == "validate_fabric":
            return ("canonical-module",)
        if tail == "fabric_validator":
            return ("kit-module",)
        if dotted == "fabric":
            return ("fabric-package",)
        if tail == REEXPORT_MODULE:
            return ("reexport-module",)
        return None

    def _bind(self, node):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "builtins":
                    self.builtins.add(alias.asname or alias.name)
                if alias.name == "sys":
                    self.sys_names.add(alias.asname or alias.name)
                if alias.asname:
                    kind = self._module_kind(alias.name)
                    if kind:
                        self.aliases[alias.asname] = kind
                else:
                    head = alias.name.split(".")[0]
                    kind = self._module_kind(alias.name) if "." not in alias.name else (
                        ("fabric-package",) if head == "fabric" else self._module_kind(head))
                    if kind:
                        self.aliases[head] = kind
            return
        module = node.module or ""
        base = self._module_kind(module) if module else None
        for alias in node.names:
            bound = alias.asname or alias.name
            if ((module.split(".")[0] in ("importlib", "runpy") and alias.name in SOURCE_LOADERS)
                    or (module == "operator" and alias.name in NAME_LOOKUPS)
                    or (module == "builtins" and alias.name in BUILTIN_OPS)):
                self.operations[bound] = alias.name
            elif self._module_kind(alias.name) in (("canonical-module",), ("kit-module",), ("reexport-module",)):
                self.aliases[bound] = self._module_kind(alias.name)
            elif base in (("canonical-module",), ("kit-module",)):
                self.aliases[bound] = ("canonical" if base == ("canonical-module",) else "kit", alias.name)
            elif base == ("reexport-module",) and not node.level and alias.name == "validate_claim":
                self.aliases[bound] = ("canonical" if self.reexport_vetted else "other:" + REEXPORT_MODULE,
                                       "validate_claim")
            elif alias.name == "validate_claim":
                self.aliases[bound] = ("other:" + ("." * node.level) + module, "validate_claim")

    def _value_alias(self, value):
        if self._is_namespace(value):
            return ("namespace",)
        if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == LOADER_FN
                and not value.args and not value.keywords):
            return ("canonical-module",)
        if isinstance(value, (ast.Name, ast.Attribute)):
            return self.resolve(value)
        return None

    def resolve(self, node):
        if isinstance(node, ast.Name):
            if node.id in self.aliases:
                return self.aliases[node.id]
            if node.id in self.local_watched:
                return ("local", node.id)
            return None
        if isinstance(node, ast.Attribute):
            base = self.resolve(node.value)
            if base == ("fabric-package",) and node.attr == "validate_fabric":
                return ("canonical-module",)
            if base == ("canonical-module",):
                return ("canonical", node.attr)
            if base == ("kit-module",):
                return ("kit", node.attr)
            if base == ("reexport-module",) and node.attr == "validate_claim":
                return ("canonical" if self.reexport_vetted else "other:" + REEXPORT_MODULE, "validate_claim")
        return None

    # -- static string resolution ----------------------------------------------------------------
    def _scope_info(self, fn):
        key = id(fn) if fn is not None else None
        if key not in self.scopes:
            root = fn if fn is not None else self.tree
            assigns, stores = {}, {}
            for node in _scope_nodes(root):
                if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                    stores[node.id] = stores.get(node.id, 0) + 1
                elif (isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                      and isinstance(node.iter, (ast.Tuple, ast.List))):
                    # The calibration kit reads ledger fields from a literal list.
                    assigns.setdefault(node.target.id, []).append(node.iter)
                elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if len(targets) == 1 and isinstance(targets[0], ast.Name):
                        assigns.setdefault(targets[0].id, []).append(node.value)
            params = set()
            if fn is not None and not isinstance(fn, ast.ClassDef):
                a = fn.args
                params = {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs}
                params |= {p.arg for p in (a.vararg, a.kwarg) if p is not None}
            self.scopes[key] = (assigns, stores, params)
        return self.scopes[key]

    def _leaves(self, node, depth=0):
        """Statically resolvable pieces of an expression: ("str", s), ("file", ""), ("param", name)
        or ("unresolved", what). Local names are followed through a single assignment."""
        if depth > 16:
            return [("unresolved", "depth")]
        nxt = depth + 1
        if isinstance(node, ast.Constant):
            return [("str", node.value)] if isinstance(node.value, str) else [("unresolved", "non-string")]
        if isinstance(node, ast.JoinedStr):
            return [leaf for v in node.values
                    for leaf in self._leaves(v.value if isinstance(v, ast.FormattedValue) else v, nxt)]
        if isinstance(node, ast.BinOp):
            if not isinstance(node.op, (ast.Add, ast.Div)):
                return [("unresolved", "operator")]
            return self._leaves(node.left, nxt) + self._leaves(node.right, nxt)
        if isinstance(node, ast.IfExp):
            return self._leaves(node.body, nxt) + self._leaves(node.orelse, nxt)
        if isinstance(node, (ast.Tuple, ast.List)):
            return [leaf for e in node.elts for leaf in self._leaves(e, nxt)]
        if isinstance(node, ast.Subscript):
            if (isinstance(node.value, ast.Attribute) and node.value.attr == "parents"
                    and isinstance(node.slice, ast.Constant) and type(node.slice.value) is int):
                return self._leaves(node.value, nxt)
            return [("unresolved", "subscript")]
        if isinstance(node, ast.Attribute):
            return self._leaves(node.value, nxt)
        if isinstance(node, ast.Call):
            func = node.func
            # Only ordinary path construction preserves the literal pieces of a loader target.
            # Arbitrary transforms (replace, format, decode, chr, etc.) are not constant folding.
            path_op = (_dotted(func) in ("Path", "pathlib.Path", "os.path.join")
                       or isinstance(func, ast.Attribute) and func.attr == "resolve")
            out = [] if path_op else [("unresolved", "call")]
            if isinstance(func, ast.Attribute):
                root = func.value
                while isinstance(root, ast.Attribute):
                    root = root.value
                # Path(...).resolve() or a local path variable: follow it; os.path.join: a callable.
                if not isinstance(root, ast.Name) or self._name_is_local(root.id):
                    out += self._leaves(func.value, nxt)
            for arg in node.args:
                out += self._leaves(arg.value if isinstance(arg, ast.Starred) else arg, nxt)
            for kw in node.keywords:
                out += self._leaves(kw.value, nxt)
            return out
        if isinstance(node, ast.Name):
            if node.id == "__file__":
                return [("file", "")]
            for fn in list(reversed(self.funcs)) + [None]:
                assigns, stores, params = self._scope_info(fn)
                if node.id in params:
                    return [("param", node.id)]
                if node.id in stores:
                    values = assigns.get(node.id, [])
                    if stores[node.id] == 1 and len(values) == 1:
                        return self._leaves(values[0], nxt)
                    return [("unresolved", node.id)]
            return [("unresolved", node.id)]
        return [("unresolved", type(node).__name__)]

    def _name_is_local(self, name):
        for fn in self.funcs + [None]:
            _, stores, params = self._scope_info(fn)
            if name in stores or name in params:
                return name not in self.aliases
        return False

    @staticmethod
    def _joined(leaves):
        return "".join(v for kind, v in leaves if kind == "str")

    def _watched(self, leaves):
        joined = self._joined(leaves)
        return (any(word in joined for word in WATCHED_STRINGS)
                or self.in_vs and any(word in joined for word in VS_FORBIDDEN_API))

    def _key_detail(self, exprs):
        """For eval/exec, sys.modules, globals() and __dict__ keys: None when the key is static and
        names no validator."""
        leaves = [leaf for e in exprs for leaf in self._leaves(e)]
        if self._watched(leaves) or self._joined(leaves) in PROTECTED_ATTRIBUTES:
            return "validator-like"
        if not leaves or any(kind != "str" for kind, _ in leaves):
            return "unresolved"
        return None

    def _loader_detail(self, call, name):
        index, keyword = SOURCE_LOADERS[name]
        target = call.args[index] if len(call.args) > index else next(
            (kw.value for kw in call.keywords if kw.arg == keyword), None)
        every = [leaf for a in call.args for leaf in self._leaves(a.value if isinstance(a, ast.Starred) else a)]
        every += [leaf for kw in call.keywords for leaf in self._leaves(kw.value)]
        if name == "spec_from_file_location" and target is not None:
            t = self._leaves(target)
            parts = [p for kind, v in t if kind == "str" for p in v.split("/") if p]
            if (parts[-2:] == ["fabric", "validate_fabric.py"] and ("file", "") in t
                    and all(kind in ("str", "file", "param") for kind, _ in t)):
                return "canonical"
        if self._watched(every) or any(part.startswith("test_") for part in
                                      self._joined(every).replace("/", ".").split(".")):
            return "validator-like"
        if target is None or not every or any(kind not in ("str", "file") for kind, _ in every):
            return "unresolved"
        return None

    def _lookup_detail(self, call, name):
        index = NAME_LOOKUPS[name]
        if name.startswith("__") and isinstance(call.func, ast.Attribute):
            obj = call.func.value
            if _dotted(obj) in ("object", "type"):
                index = 1
        elif name in ("attrgetter", "methodcaller"):
            obj = None
        else:
            obj = call.args[0] if call.args else None
        module = self.resolve(obj)
        if module in MODULE_KINDS and module != ("reexport-module",):
            return "validator module"
        if len(call.args) <= index:
            return "unresolved"
        leaves = self._leaves(call.args[index])
        joined = self._joined(leaves)
        if all(kind == "str" for kind, _ in leaves) and (
                joined == "validate_claim" or joined in WRAPPER_PRIVATE or (self.in_vs and joined in CANONICAL_API)):
            return joined
        if joined in PROTECTED_ATTRIBUTES or joined in {"modules", "__dict__"}:
            return "protected attribute"
        if self._watched(leaves):
            return "validator-like"
        if module == ("reexport-module",):
            return "validator module"
        # Ordinary getattr(ledger, field) is a data read. Computed targets of writes,
        # indirect calls and unresolved string transforms require review.
        if (not leaves or any(kind == "unresolved" for kind, _ in leaves)
                or (any(kind != "str" for kind, _ in leaves)
                    and (name not in ("getattr", "hasattr") or id(call) in self.call_funcs))):
            return "unresolved"
        return None

    # -- sites -----------------------------------------------------------------------------------
    def add(self, kind, detail, node):
        self.sites.append((".".join(self.scope) or "<module>", kind, detail, node))

    def _scoped(self, node, name, fn=None):
        self.scope.append(name)
        if fn is not None:
            self.funcs.append(fn)
        self.generic_visit(node)
        if fn is not None:
            self.funcs.pop()
        self.scope.pop()

    def _def(self, node):
        if node.name == "validate_claim" or (self.in_vs and node.name in CANONICAL_API):
            self.add("def", node.name, node)

    def visit_ClassDef(self, node):
        self._def(node)
        self._scoped(node, node.name)

    def visit_FunctionDef(self, node):
        self._def(node)
        self._scoped(node, node.name, node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        self._scoped(node, "<lambda>", node)

    def visit_Import(self, node):
        for alias in node.names:
            if self.in_vs and (alias.name.split(".")[-1] in VS_FORBIDDEN_API or alias.asname in VS_FORBIDDEN_API):
                self.add("import", f"api:{alias.name}", node)
            if alias.name.rsplit(".", 1)[-1].startswith("test_"):
                self.add("test-import", alias.name, node)
            kind = self._module_kind(alias.name) or (
                ("fabric-package",) if alias.name.split(".")[0] == "fabric" and "." in alias.name else None)
            if kind in (("canonical-module",), ("kit-module",)):
                self.add("import", kind[0], node)
            elif kind == ("fabric-package",):
                self.add("import", "fabric-package", node)
            elif kind == ("reexport-module",) and "." in alias.name:
                self.add("import", "indirect reexport-module", node)
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        module = node.module or ""
        if module.rsplit(".", 1)[-1].startswith("test_") or any(a.name.startswith("test_") for a in node.names):
            self.add("test-import", module, node)
        base = self._module_kind(module) if module else None
        for alias in node.names:
            if alias.name in FRAME_ACCESS or (module == "sys" and alias.name == "modules"):
                self.add("dynamic", f"{module}.{alias.name}", node)
            if self.in_vs and alias.asname in VS_FORBIDDEN_API:
                self.add("import", f"api:{module}.{alias.name} as {alias.asname}", node)
            own = self._module_kind(alias.name)
            if alias.name == "*" and (base or module.split(".")[0] == "fabric"):
                self.add("dynamic", "star-import:" + module, node)
            elif own == ("canonical-module",) and module == "fabric" and not node.level:
                self.add("import", "canonical-module", node)
            elif own in (("canonical-module",), ("kit-module",)):
                self.add("import", f"{own[0]}:from {'.' * node.level}{module}", node)
            elif base == ("canonical-module",):
                self.add("import", "canonical:" + alias.name, node)
            elif base == ("kit-module",) and (alias.name == "validate_claim" or alias.asname == "validate_claim"):
                self.add("import", "kit:" + alias.name + (f" as {alias.asname}" if alias.asname else ""), node)
            elif base == ("reexport-module",) and not node.level and alias.name == "validate_claim":
                self.add("import", ("reexport:" if self.reexport_vetted else "other:" + REEXPORT_MODULE + ".")
                         + alias.name + (f" as {alias.asname}" if alias.asname else ""), node)
            elif base == ("reexport-module",) and alias.name in WRAPPER_PRIVATE:
                self.add("reexport-private", alias.name, node)
            elif alias.name == "validate_claim" or alias.asname == "validate_claim":
                self.add("import", f"other:{'.' * node.level}{module}.{alias.name}", node)
            elif (self.in_vs or module.split(".")[0] == "fabric") and alias.name in CANONICAL_API:
                self.add("import", f"api:{'.' * node.level}{module}.{alias.name}", node)
        self.generic_visit(node)

    def visit_Call(self, node):
        func = node.func
        target = self.resolve(func)
        if target and target[-1] == "validate_claim":
            self.add("call", target[0], node)
        elif isinstance(func, ast.Name) and func.id == "validate_claim":
            self.add("call", "unresolved", node)
        elif isinstance(func, ast.Attribute) and func.attr == "validate_claim":
            self.add("call", "unresolved-attribute", node)
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == LOADER_FN:
            self.add("loader-fn-call", "no-args" if not node.args and not node.keywords else "args", node)
        op = self._operation(func)
        if op in SOURCE_LOADERS:
            detail = self._loader_detail(node, op)
            if detail:
                self.add("loader", detail, node)
        if op in NAME_LOOKUPS:
            detail = self._lookup_detail(node, op)
            if detail:
                self.add("attribute-write" if op in ATTRIBUTE_WRITES else "lookup", detail, node)
        if op in CODE_EXEC:
            detail = self._key_detail(node.args[:1]) or "code"
            self.add("dynamic", f"{op}:{detail}", node)
        if op in ("locals", "vars") and not node.args and not self.funcs and id(node) not in self.membership_reads:
            self.add("dynamic", "module or class namespace", node)
        if isinstance(func, ast.Attribute) and self._is_namespace(func.value):
            keys = node.args[:1]
            if name == "update":
                keys = [ast.Constant(kw.arg) for kw in node.keywords]
                for arg in node.args:
                    keys.extend(arg.keys if isinstance(arg, ast.Dict) else [arg])
            detail = self._key_detail(keys)
            if detail:
                self.add("dynamic", f"namespace-{name}:{detail}", node)
        self.generic_visit(node)

    def _is_namespace(self, node):
        if isinstance(node, ast.Name) and self.resolve(node) == ("namespace",):
            return True
        if _dotted(node) == "sys.modules" or (isinstance(node, ast.Attribute) and node.attr == "__dict__"):
            return True
        return isinstance(node, ast.Call) and self._operation(node.func) in NAMESPACES

    def visit_Subscript(self, node):
        if self._is_namespace(node.value):
            detail = self._key_detail([node.slice])
            if detail:
                self.add("dynamic", f"namespace:{detail}", node)
        self.generic_visit(node)

    def visit_Assign(self, node):
        # Only this exact registration is exempt. Every other module-cache reference is
        # inventoried even if its key is unresolved or looks unrelated to validation.
        if (self.rel == "integration/usable_capacity.py" and self.scope == ["reliability_module"]
                and len(node.targets) == 1 and isinstance(node.targets[0], ast.Subscript)
                and _dotted(node.targets[0].value) == "sys.modules"
                and _dotted(node.targets[0].slice) == "spec.name" and _dotted(node.value) == "module"):
            return
        self.generic_visit(node)

    def _check_operation(self, node):
        # Inspect the primitive where it is referenced. A reference passed through an alias,
        # container or callback has no auditable target here, so it cannot be allowlisted.
        op = self._operation(node)
        if (op == "globals" or (op and op not in ("locals", "vars") and id(node) not in self.call_funcs)):
            self.add("dynamic", f"unreviewed reference to {op}", node)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load):
            self._check_operation(node)
            if node.id in FRAME_ACCESS:
                self.add("dynamic", node.id, node)
        if self.in_vs and node.id in VS_FORBIDDEN_API:
            self.add("api-reference", node.id, node)
        target = self.resolve(node)
        if id(node) in self.call_funcs or (id(node) in self.attr_values and target in MODULE_KINDS):
            return
        if target in MODULE_KINDS:
            if isinstance(node.ctx, ast.Load):
                self.add("module-escape", target[0], node)
        elif (target and target[-1] == "validate_claim") or node.id == "validate_claim":
            kind = "bind" if isinstance(node.ctx, (ast.Store, ast.Del)) else "ref"
            self.add(kind, target[0] if target else "unresolved", node)

    def visit_Attribute(self, node):
        self._check_operation(node)
        if node.attr in FRAME_ACCESS or (node.attr == "modules" and _dotted(node.value) in self.sys_names):
            self.add("dynamic", node.attr, node)
        root = (_dotted(node.value) or "").split(".")[0]
        if not isinstance(node.ctx, ast.Load) and (node.attr in PROTECTED_ATTRIBUTES or root in self.imported):
            self.add("guard-override", node.attr, node)
        base = self.resolve(node.value)
        target = self.resolve(node)
        if base in (("canonical-module",), ("kit-module",)):
            if not (node.attr == "validate_claim" and id(node) in self.call_funcs):
                self.add("module-attr", node.attr, node)
        elif node.attr in WRAPPER_PRIVATE:
            self.add("reexport-private", node.attr, node)
        elif base == ("reexport-module",) and node.attr in VS_FORBIDDEN_API:
            self.add("import", f"api:{REEXPORT_MODULE}.{node.attr}", node)
        elif self.in_vs and node.attr in VS_FORBIDDEN_API:
            self.add("api-reference", node.attr, node)
        elif target and target[-1] == "validate_claim" and id(node) not in self.call_funcs:
            self.add("ref", target[0], node)
        elif node.attr == "validate_claim" and id(node) not in self.call_funcs and not target:
            self.add("ref", "unresolved-attribute", node)
        self.generic_visit(node)


def _direct_import(tree, name, module=None):
    """One direct standard-library import, with no replacement or competing definition."""
    bindings = _bindings(tree).get(name.split(".")[0], [])
    if len(bindings) != 1 or not isinstance(bindings[0], ast.alias) or bindings[0].name != name:
        return False
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)) and bindings[0] in stmt.names:
            if isinstance(stmt, ast.Import):
                return module is None
            return not stmt.level and stmt.module == module
    return False


def _function_by_qualname(tree, qualname):
    """Require the actual exported guard, with no later replacement or decorator."""
    scope = tree
    parts = qualname.split(".")
    is_property = qualname == "ValidationResult.ok_for_admission"
    for part in parts:
        bindings = _bindings(scope)
        candidates = bindings.get(part, [])
        if "*" in bindings or len(candidates) != 1 or candidates[0] not in scope.body:
            return None
        scope = candidates[0]
        if part == parts[-1]:
            if not isinstance(scope, ast.FunctionDef):
                return None
            if is_property:
                if ("property" in bindings or "property" in _bindings(tree)
                        or len(scope.decorator_list) != 1 or not _matches(scope.decorator_list[0], "property")):
                    return None
            elif scope.decorator_list:
                return None
            return scope
        if not isinstance(scope, ast.ClassDef) or scope.bases or scope.keywords:
            return None
        if _bindings(scope).keys() & {"__new__", "__getattribute__", "__getattr__"}:
            return None
        decorator = "dataclass" if is_property else "dataclass(frozen=True)"
        if scope.decorator_list and not (len(scope.decorator_list) == 1
                                         and _matches(scope.decorator_list[0], decorator)
                                         and _direct_import(tree, "dataclass", "dataclasses")):
            return None
    return None


def _matches(expr, source):
    return ast.dump(expr) == ast.dump(ast.parse(source, mode="eval").body)


def _guard_callee_vetted(tree, func, call, rel):
    """A file-wide alias match alone is insufficient if a parameter or assignment shadows it."""
    dotted = _dotted(call.func)
    if not dotted:
        return False
    name, *attrs = dotted.split(".")
    module, local = _bindings(tree), _bindings(func)
    bindings = module.get(name, []) + local.get(name, [])
    if len(bindings) != 1:
        return False
    binding = bindings[0]
    if isinstance(binding, ast.Name):
        return rel == QUAL and dotted == "validate_claim" and _reexport_vetted(tree)
    for stmt in tree.body + func.body:
        if not isinstance(stmt, (ast.Import, ast.ImportFrom)) or binding not in stmt.names:
            continue
        if isinstance(stmt, ast.Import):
            path = binding.name if binding.asname else name
            return (".".join([path] + attrs) in ("validate_fabric.validate_claim",
                                                  "fabric.validate_fabric.validate_claim")
                    and binding.name in ("validate_fabric", "fabric.validate_fabric", "fabric"))
        if stmt.level:
            return False
        if stmt.module == "fabric" and binding.name == "validate_fabric":
            return attrs == ["validate_claim"]
        if attrs or binding.name != "validate_claim":
            return False
        return (stmt.module in ("validate_fabric", "fabric.validate_fabric")
                or rel == ROUTER and stmt.module == REEXPORT_MODULE)
    return False


# The only approved parameter transform is a tightening operation. Keep this source as data for
# both the AST comparison and the synthetic success case. Parse it with the running interpreter,
# so line numbers, formatting, comments, docstrings and Python AST version differences do not matter.
_DISPATCH_CAP = '''import math
DISPATCH_MAX_OVERSUBSCRIPTION = 4
_MAX_MAGNITUDE = 10**15
_REQUIRED_WORKLOAD_KEYS = ("min_scale_up_domain", "min_scale_out_gbps_per_accel", "min_checkpoint_gbps_per_accel")
_ALLOWED_WORKLOAD_KEYS = frozenset(_REQUIRED_WORKLOAD_KEYS + ("max_oversubscription",))


def _is_valid_finite_requirement_number(value: Any, *, minimum: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if abs(value) > _MAX_MAGNITUDE:
        return False
    return math.isfinite(value) and value >= minimum


def _cap_dispatch_workload_requirements(workload_requirements: Any) -> Any:
    if not isinstance(workload_requirements, dict):
        return workload_requirements
    workload_requirements = dict(dict.items(workload_requirements))
    if not workload_requirements:
        return workload_requirements
    if any(not isinstance(k, str) or k not in _ALLOWED_WORKLOAD_KEYS for k in workload_requirements):
        return workload_requirements
    if any(k not in workload_requirements for k in _REQUIRED_WORKLOAD_KEYS):
        return workload_requirements
    domain = workload_requirements["min_scale_up_domain"]
    if isinstance(domain, bool) or not isinstance(domain, int) or abs(domain) > _MAX_MAGNITUDE or domain < 1:
        return workload_requirements
    if not _is_valid_finite_requirement_number(workload_requirements["min_scale_out_gbps_per_accel"], minimum=0):
        return workload_requirements
    if not _is_valid_finite_requirement_number(workload_requirements["min_checkpoint_gbps_per_accel"], minimum=0):
        return workload_requirements
    if "max_oversubscription" in workload_requirements:
        raw_max = workload_requirements["max_oversubscription"]
        if not _is_valid_finite_requirement_number(raw_max, minimum=1):
            return workload_requirements
        if raw_max <= DISPATCH_MAX_OVERSUBSCRIPTION:
            return workload_requirements
    workload_requirements["max_oversubscription"] = DISPATCH_MAX_OVERSUBSCRIPTION
    return workload_requirements
'''


def _dispatch_cap_vetted(tree):
    """Check the helper and every dependency defining its limits without executing product code."""
    actual = _bindings(tree)
    if actual.keys() & {"abs", "any", "bool", "dict", "float", "frozenset", "int", "isinstance", "str"}:
        return False
    for expected in ast.parse(_DISPATCH_CAP).body:
        if isinstance(expected, ast.Import):
            name, expected = "math", expected.names[0]
        elif isinstance(expected, ast.Assign):
            name = expected.targets[0].id
        else:
            name = expected.name
        bindings = actual.get(name, [])
        if len(bindings) != 1:
            return False
        node = bindings[0]
        if isinstance(expected, ast.Assign):
            node = next((s for s in tree.body if isinstance(s, ast.Assign) and s.targets == [node]), None)
        elif isinstance(expected, ast.alias):
            if not any(isinstance(s, ast.Import) and node in s.names for s in tree.body):
                return False
        elif isinstance(node, ast.FunctionDef) and node in tree.body:
            if ast.get_docstring(node) is not None:
                node = copy.copy(node)
                node.body = node.body[1:]
        else:
            return False
        if node is None or ast.dump(node) != ast.dump(expected):
            return False
    return True


def _guard_uses_frame(tree, func):
    """Check direct frame access and simple aliases visible to this placement guard only."""
    attrs = {"locals", "vars", "globals", "_getframe", "f_locals", "f_globals"}
    names, aliases = set(attrs), {}
    for scope in (tree, func):
        for node in _scope_nodes(scope, include_headers=True):
            if isinstance(node, ast.ImportFrom) and node.module in ("builtins", "sys"):
                names.update(a.asname for a in node.names if a.name in attrs and a.asname)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                value = node.value
                if isinstance(value, ast.Name):
                    source = value.id
                elif isinstance(value, ast.Attribute) and value.attr in attrs:
                    source = value.attr
                else:
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                aliases.setdefault(source, set()).update(t.id for t in targets if isinstance(t, ast.Name))
    pending = list(names)
    while pending:
        for alias in aliases.get(pending.pop(), ()):
            if alias not in names:
                names.add(alias)
                pending.append(alias)
    return any((isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in names)
               or (isinstance(n, ast.Attribute) and n.attr in attrs) for n in ast.walk(func))


def _guard_errors(rel, tree, func, call):
    """Structural rules for a vertical-stack placement guard. Returns a list of problems."""
    where, errs = f"{rel}::{func.name}", []
    if not _guard_callee_vetted(tree, func, call, rel):
        errs.append(f"{where}: validate_claim must resolve to one unshadowed canonical binding")
    if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(func)):
        errs.append(f"{where}: guard must not be a generator")
    # The claim and its inputs must be traceable within this one function. A closure can
    # rebind them via nonlocal, and a frame mapping can mutate them without a Name load.
    if any(n is not func and isinstance(n, _SCOPES + (ast.Nonlocal,)) for n in ast.walk(func)):
        errs.append(f"{where}: nested definitions and nonlocal bindings are forbidden in placement guards")
    if any(isinstance(n, ast.Global) for n in ast.walk(func)):
        errs.append(f"{where}: global declarations are forbidden in placement guards")
    if _guard_uses_frame(tree, func):
        errs.append(f"{where}: placement guards must not access locals or vars, globals or frame mappings")
    a = func.args
    positional = a.posonlyargs + a.args
    defaults = dict(zip([p.arg for p in positional][len(positional) - len(a.defaults):], a.defaults))
    defaults.update({p.arg: d for p, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None})
    names = [p.arg for p in positional + a.kwonlyargs]
    bindings, loads = _bindings(func), {}
    for node in ast.walk(func):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loads.setdefault(node.id, []).append(node)
    # Require the cap even when all of its declarations and references have been removed.
    cap = None
    if rel == ROUTER:
        refs = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == CAP_FN]
        first = func.body[1 if ast.get_docstring(func) is not None else 0]
        if (isinstance(first, ast.Assign) and len(first.targets) == 1
                and isinstance(first.targets[0], ast.Name) and first.targets[0].id == "workload_requirements"
                and _matches(first.value, f"{CAP_FN}(workload_requirements)")
                and refs == [first.value.func] and CAP_FN not in bindings and _dispatch_cap_vetted(tree)):
            cap = first.targets[0]
        else:
            errs.append(f"{where}: expected one unmodified Dispatch cap before claim construction")
    for param in GUARD_PARAMS:
        if param not in names:
            errs.append(f"{where}: {param} must be an explicit parameter")
        elif param in defaults:
            errs.append(f"{where}: {param} must not have a default")
        if any(not isinstance(n, ast.arg) and n is not cap for n in bindings.get(param, [])):
            errs.append(f"{where}: {param} must not be reassigned")
    if len(loads.get("workload_requirements", [])) != 1 + int(cap is not None):
        errs.append(f"{where}: workload_requirements must be used exactly once outside the cap, as the claim value "
                    "(no truthiness test, fallback or default)")
    if call.keywords or len(call.args) != 2 or any(isinstance(x, ast.Starred) for x in call.args):
        return errs + [f"{where}: call must be validate_claim(claim, {{}}) with two positional arguments"]
    claim_arg, profiles_arg = call.args
    if not (isinstance(profiles_arg, ast.Dict) and not profiles_arg.keys):
        errs.append(f"{where}: second argument must be an empty dict literal {{}}")

    claim_dict = claim_arg
    if isinstance(claim_arg, ast.Name):
        var = claim_arg.id
        assigns = [s for s in func.body if isinstance(s, ast.Assign) and len(s.targets) == 1
                   and isinstance(s.targets[0], ast.Name) and s.targets[0].id == var]
        if len(bindings.get(var, [])) != 1 or len(assigns) != 1:
            errs.append(f"{where}: claim '{var}' must be bound exactly once, at function level")
            claim_dict = None
        else:
            claim_dict = assigns[0].value
            if [n for n in loads.get(var, []) if n is not claim_arg]:
                errs.append(f"{where}: claim '{var}' must not be used or mutated before validation")
            if (assigns[0].lineno, assigns[0].col_offset) > (call.lineno, call.col_offset):
                errs.append(f"{where}: claim '{var}' must be built before the call")
    if not isinstance(claim_dict, ast.Dict):
        errs.append(f"{where}: claim must be a dict literal built in the guard")
    else:
        keys = claim_dict.keys
        if any(k is None for k in keys):
            errs.append(f"{where}: claim literal must not use ** unpacking")
        elif not all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in keys):
            errs.append(f"{where}: claim keys must be string literals")
        else:
            values = [k.value for k in keys]
            if len(set(values)) != len(values):
                errs.append(f"{where}: claim literal repeats a key")
            for param in GUARD_PARAMS:
                if param not in values:
                    errs.append(f"{where}: claim must contain the {param} key")
                else:
                    value = claim_dict.values[values.index(param)]
                    if not (isinstance(value, ast.Name) and value.id == param):
                        errs.append(f"{where}: claim['{param}'] must be the parameter, unchanged")

    # The call must run unconditionally: its statement is a direct child of the function body and no
    # short-circuit or deferred expression sits between the statement and the call.
    parents = {id(c): p for p in ast.walk(func) for c in ast.iter_child_nodes(p)}
    statement, node = None, call
    while id(node) in parents:
        parent = parents[id(node)]
        if statement is None and isinstance(parent, (ast.BoolOp, ast.IfExp, ast.Lambda, ast.comprehension,
                                                     ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Await)):
            errs.append(f"{where}: validate_claim must not sit inside a conditional or deferred expression")
        if statement is None and isinstance(parent, ast.stmt):
            statement = parent
        node = parent
    if statement is None or statement not in func.body:
        return errs + [f"{where}: validate_claim must be called unconditionally at function level"]
    index = func.body.index(statement)
    for earlier in func.body[:index]:
        for node in ast.walk(earlier):
            if isinstance(node, ast.Return) and not (
                    rel == ROUTER and isinstance(node.value, ast.List) and node.value.elts
                    and all(isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value.strip()
                            for e in node.value.elts)):
                errs.append(f"{where}: an earlier return may only return a non-empty error list literal")
    # The wrapper raises. Dispatch may instead return the exact error list immediately.
    if rel == ROUTER and isinstance(statement, ast.Return) and statement.value is call:
        return errs
    if (isinstance(statement, ast.Assign) and statement.value is call and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name) and index + 1 < len(func.body)):
        var, nxt = statement.targets[0].id, func.body[index + 1]
        if (isinstance(nxt, ast.If) and isinstance(nxt.test, ast.Name) and nxt.test.id == var
                and len(nxt.body) == 1 and not nxt.orelse):
            action = nxt.body[0]
            if isinstance(action, ast.Raise) and action.exc is not None:
                return errs
            if (rel == ROUTER and isinstance(action, ast.Return)
                    and isinstance(action.value, ast.Name) and action.value.id == var):
                return errs
    return errs + [f"{where}: return the errors, or bind them and raise in the next 'if <errors>:' "
                   "whose body is only that raise"]


def _ok_for_admission_errors(tree):
    prop = _function_by_qualname(tree, "ValidationResult.ok_for_admission")
    body = [s for s in (prop.body if prop else []) if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    if not (len(body) == 1 and isinstance(body[0], ast.Return) and isinstance(body[0].value, ast.Constant)
            and body[0].value.value is False):
        return [f"{KIT_FILE}: ValidationResult.ok_for_admission must return the constant False"]
    return []


def _reviewed_assignments(scope, expressions):
    """Return the ordered statements only if the reviewed data flow has unique direct bindings."""
    bindings = _bindings(scope)
    ordered = []
    for name, expr in expressions:
        targets = bindings.get(name, [])
        if len(targets) != 1:
            return []
        stmt = next((s for s in scope.body if isinstance(s, ast.Assign) and s.targets == targets), None)
        if stmt is None or not _matches(stmt.value, expr) or ordered and stmt.lineno < ordered[-1].lineno:
            return []
        ordered.append(stmt)
    return ordered


def _reexport_vetted(tree):
    """fabric_qualification re-exports the canonical validate_claim: one module-level
    'validate_claim = <name>.validate_claim' where <name> = load_canonical_validator(), and no other
    binding or definition of validate_claim. The loader sites themselves are checked by the inventory."""
    loader = _function_by_qualname(tree, LOADER_FN)
    if loader is None or not _direct_import(tree, "Path", "pathlib") or not _direct_import(tree, "importlib.util"):
        return False
    # A loader may only bind local names, never redirect an existing spec or mutate its module.
    for n in ast.walk(loader):
        if n is not loader and isinstance(n, _SCOPES + (ast.Nonlocal, ast.Global, ast.Yield, ast.YieldFrom)):
            return False
        if isinstance(n, (ast.Attribute, ast.Subscript)) and not isinstance(n.ctx, ast.Load):
            return False
    if "__file__" in _bindings(tree) or _bindings(loader).keys() & {"Path", "importlib", "CANONICAL_VALIDATOR_PATH"}:
        return False
    a = loader.args
    if (a.posonlyargs or a.kwonlyargs or a.vararg or a.kwarg or [p.arg for p in a.args] != ["validator_path"]
            or len(a.defaults) != 1 or not _matches(a.defaults[0], "None")
            or len(_bindings(loader).get("validator_path", [])) != 1):
        return False
    if not _reviewed_assignments(tree, (
        ("CANONICAL_VALIDATOR_PATH", 'Path(__file__).resolve().parent.parent / "fabric" / "validate_fabric.py"'),
        ("_CANONICAL_VALIDATOR", "load_canonical_validator()"),
        ("validate_claim", "_CANONICAL_VALIDATOR.validate_claim"),
    )):
        return False
    stages = _reviewed_assignments(loader, (
        ("path", "Path(validator_path) if validator_path is not None else CANONICAL_VALIDATOR_PATH"),
        ("spec", 'importlib.util.spec_from_file_location("_dimaggi_canonical_validate_fabric", path)'),
        ("module", "importlib.util.module_from_spec(spec)"),
    ))
    if not stages or stages[-1] is loader.body[-1]:
        return False
    prefix = loader.body[int(ast.get_docstring(loader) is not None):loader.body.index(stages[-1]) + 1]
    if len(prefix) != 5 or prefix[::2] != stages:
        return False
    for condition, expected in zip(prefix[1::2], ("not path.is_file()", "spec is None or spec.loader is None")):
        if (not isinstance(condition, ast.If) or not _matches(condition.test, expected)
                or condition.orelse or len(condition.body) != 1 or not isinstance(condition.body[0], ast.Raise)):
            return False
    # The real wrapper translates import failures to RuntimeError. The minimal fixture lets
    # them propagate. Neither may continue with a module that was not executed.
    execution = loader.body[loader.body.index(stages[-1]) + 1]
    if isinstance(execution, ast.Try):
        if (len(execution.body) != 1 or execution.orelse or execution.finalbody or not execution.handlers
                or any(len(h.body) != 1 or not isinstance(h.body[0], ast.Raise) for h in execution.handlers)):
            return False
        execution = execution.body[0]
    if not isinstance(execution, ast.Expr) or not _matches(execution.value, "spec.loader.exec_module(module)"):
        return False
    returns = [n for n in ast.walk(loader) if isinstance(n, ast.Return)]
    return (len(returns) == 1 and returns[0] is loader.body[-1]
            and isinstance(returns[0].value, ast.Name) and returns[0].value.id == "module"
            and sum(isinstance(n, ast.Call) and _dotted(n.func) == LOADER_FN for n in ast.walk(tree)) == 1)


def _module_ast_sha256(tree):
    """Hash every AST field, omitting locations and the empty type_params added in Python 3.12."""
    def normalize(node):
        if isinstance(node, ast.AST):
            return [type(node).__name__, {key: normalize(value) for key, value in ast.iter_fields(node)
                                         if key != "type_params" or value}]
        if isinstance(node, list):
            return [normalize(item) for item in node]
        return repr(node)

    payload = json.dumps(normalize(tree), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def caller_inventory_violations(root):
    """Check the product tree against only the reviewed full modules."""
    return _caller_inventory_violations(root, _REVIEWED_MODULES)


def _caller_inventory_violations(root, reviewed):
    """Every unexpected, duplicate or missing validate_claim site, plus guard-structure problems."""
    root = Path(root)
    problems, found, nodes, trees = [], {}, {}, {}
    paths = []
    for path in sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts):
        rel = path.relative_to(root).as_posix()
        if rel == CANONICAL_FILE or _is_test_module(rel):
            continue
        if path.name in ("validate_fabric.py", "fabric_validator.py") and rel != KIT_FILE:
            problems.append(f"{rel}: unexpected copy of a validator module")
        try:
            trees[rel] = ast.parse(path.read_bytes(), filename=rel)
        except (SyntaxError, ValueError) as exc:
            problems.append(f"{rel}: cannot be parsed, so cannot be inventoried ({type(exc).__name__})")
            continue
        paths.append(rel)
    vetted = QUAL in trees and _reexport_vetted(trees[QUAL])
    for rel in paths:
        visitor = _FileInventory(rel, trees[rel], reexport_vetted=vetted)
        visitor.visit(trees[rel])
        for scope, kind, detail, node in visitor.sites:
            key = (rel, scope, kind, detail)
            found[key] = found.get(key, 0) + 1
            nodes.setdefault(key, []).append(node)

    allowed, required = set(), set()
    if (root / KIT_ROOT).exists():
        allowed |= _kit_allowed()
        required |= {s for s in _kit_allowed() if s[2] in ("call", "def")}
        if KIT_FILE in trees:
            problems += _ok_for_admission_errors(trees[KIT_FILE])
    if (root / VS_ROOT).exists():
        for rel, qualname in VS_GUARDS.items():
            if rel in trees and _module_ast_sha256(trees[rel]) not in reviewed[rel]:
                problems.append(f"{rel}: unreviewed module AST, review the complete module before updating its pin")
            call = (rel, qualname, "call", "canonical")
            allowed.add(call)
            required.add(call)
            for scope in ("<module>", qualname):
                allowed |= {(rel, scope, "import", "canonical-module"), (rel, scope, "import", "canonical:validate_claim"),
                            (rel, scope, "import", "fabric-package")}
        allowed.add((ROUTER, "<module>", "import", "reexport:validate_claim"))
        if vetted:
            allowed |= _wrapper_allowed()
            required |= {s for s in _wrapper_allowed() if s[2] != "module-attr" or s[3] == "validate_claim"}
    for key, count in sorted(found.items()):
        line = getattr(nodes[key][0], "lineno", "?")
        if key not in allowed:
            problems.append(f"{key[0]}:{line}: unexpected {key[2]} {key[3]!r} in {key[1]}")
        elif count > 1:
            problems.append(f"{key[0]}:{line}: {count} {key[2]} sites {key[3]!r} in {key[1]}, expected one")
    for key in sorted(required - set(found)):
        problems.append(f"{key[0]}: missing reviewed {key[2]} {key[3]!r} in {key[1]}")
    for rel, qualname in VS_GUARDS.items():
        key = (rel, qualname, "call", "canonical")
        if found.get(key) == 1:
            func = _function_by_qualname(trees[rel], qualname)
            if func is None:
                problems.append(f"{rel}: {qualname} must be a unique, unshadowed plain function or method")
            else:
                problems += _guard_errors(rel, trees[rel], func, nodes[key][0])
    return problems

# Synthetic sources for the mutation tests. None of this is product code.
_VS_GOOD_QUAL = '''"""Synthetic guard. The docstring may mention fabric/validate_fabric.py."""
from fabric import validate_fabric


def require_qualified_fabric(fabric_profile, accelerators, workload_requirements, *, sites=1):
    if not isinstance(fabric_profile, dict):
        raise ValueError("Refused: profile required")
    claim = {"schema": "fabric-qualification/v1", "kind": "claim", "accelerators": accelerators,
             "useful_capacity": {"value": accelerators, "unit": "accelerators"},
             "fabric": dict(fabric_profile), "sites": sites, "single_fabric": True,
             "workload_requirements": workload_requirements}
    errors = validate_fabric.validate_claim(claim, {})
    if errors:
        raise ValueError("Refused: " + "; ".join(errors))
    return fabric_profile
'''
# Same shape as the reviewed file-relative loader wrapper (JOIN-1 / 13-F3), reduced to its sites.
_VS_WRAPPER_QUAL = '''"""Synthetic wrapper. Loads ../fabric/validate_fabric.py directly."""
import importlib.util
import inspect
from pathlib import Path

CANONICAL_VALIDATOR_PATH = (
    Path(__file__).resolve().parent.parent / "fabric" / "validate_fabric.py"
)


def load_canonical_validator(validator_path=None):
    path = Path(validator_path) if validator_path is not None else CANONICAL_VALIDATOR_PATH
    if not path.is_file():
        raise RuntimeError(f"Canonical fabric validator missing: {path}")
    spec = importlib.util.spec_from_file_location("_dimaggi_canonical_validate_fabric", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to build module spec for canonical fabric validator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if getattr(module, "WORKLOAD_CONTRACT_VERSION", None) != 1:
        raise RuntimeError("contract mismatch")
    claim_validator = getattr(module, "validate_claim", None)
    if not callable(claim_validator):
        raise RuntimeError("Canonical fabric validator contract mismatch: validate_claim missing")
    inspect.signature(claim_validator).bind({}, {})
    if not callable(getattr(module, "check_workload_requirements", None)):
        raise RuntimeError("check_workload_requirements missing")
    if not callable(getattr(module, "fabric_view", None)):
        raise RuntimeError("fabric_view missing")
    return module


_CANONICAL_VALIDATOR = load_canonical_validator()
validate_claim = _CANONICAL_VALIDATOR.validate_claim
SCHEMA: str = _CANONICAL_VALIDATOR.SCHEMA


def require_qualified_fabric(fabric_profile, accelerators, workload_requirements, *, sites=1):
    cap_value = accelerators if isinstance(accelerators, int) else 0
    claim = {"schema": SCHEMA, "kind": "claim", "accelerators": accelerators,
             "useful_capacity": {"value": cap_value, "unit": "accelerators"},
             "fabric": dict(fabric_profile), "sites": sites, "single_fabric": True,
             "workload_requirements": workload_requirements}
    errors = validate_claim(claim, {})
    if errors:
        raise ValueError("Refused (fabric-qualification/v1): " + "; ".join(errors))
    return fabric_profile
'''
_VS_GOOD_ROUTER = '''import validate_fabric as vf


class FabricProfile:
    def validation_errors(self, accelerators, workload_requirements):
        if self.profile_doc is None:
            return ["missing fabric-qualification/v1 profile_doc"]
        return vf.validate_claim({"schema": "fabric-qualification/v1", "kind": "claim",
                                  "accelerators": accelerators, "fabric": dict(self.profile_doc),
                                  "sites": 1, "single_fabric": True,
                                  "workload_requirements": workload_requirements}, {})
'''
_VS_REEXPORT_ROUTER = '''from fabric_qualification import make_reference_fabric_profile, validate_claim


class FabricProfile:
    def validation_errors(self, accelerators, workload_requirements):
        if self.profile_doc is None:
            return ["missing fabric-qualification/v1 profile_doc"]
        claim_doc = {"schema": "fabric-qualification/v1", "kind": "claim", "accelerators": accelerators,
                     "fabric": dict(self.profile_doc), "sites": self.sites, "single_fabric": True,
                     "workload_requirements": workload_requirements}
        return validate_claim(claim_doc, {})
'''
_CAP_ASSIGNMENT = "        workload_requirements = _cap_dispatch_workload_requirements(workload_requirements)\n"
_VS_CAPPED_ROUTER = _DISPATCH_CAP + _VS_REEXPORT_ROUTER.replace(
    "        if self.profile_doc is None:", _CAP_ASSIGNMENT + "        if self.profile_doc is None:"
).replace("        return validate_claim(claim_doc, {})", """        errors = validate_claim(claim_doc, {})
        if errors:
            return errors
        return []""")
_VS_DIRECT_ROUTER = _DISPATCH_CAP + "from dataclasses import dataclass\n" + _VS_GOOD_ROUTER.replace(
    "class FabricProfile:", "@dataclass(frozen=True)\nclass FabricProfile:"
).replace("        if self.profile_doc is None:", _CAP_ASSIGNMENT + "        if self.profile_doc is None:")

# Standalone tests use reduced, fixed source examples. They never enter the product allowlist.
_FIXTURE_MODULES = {
    QUAL: {_module_ast_sha256(ast.parse(s)) for s in (_VS_GOOD_QUAL, _VS_WRAPPER_QUAL)},
    ROUTER: {_module_ast_sha256(ast.parse(s)) for s in (_VS_DIRECT_ROUTER, _VS_CAPPED_ROUTER)},
}

# Legacy Dispatch must stay refused even behind the reviewed wrapper.
_VS_OLD_ROUTER = '''from fabric_qualification import require_qualified_fabric, validate_claim, validate_profile


class FabricProfile:
    def validation_errors(self, accelerators):
        errs = validate_profile(self.profile_doc)
        if errs:
            return errs
        claim_doc = {"schema": "fabric-qualification/v1", "kind": "claim", "accelerators": accelerators,
                     "fabric": dict(self.profile_doc), "sites": self.sites, "single_fabric": True}
        return validate_claim(claim_doc)
'''
# Unrelated statically named loader, as in #11 integration/usable_capacity.py reliability_module().
_UNRELATED_LOADER = '''import importlib.util
import sys
from pathlib import Path

REPOS = Path(__file__).resolve().parents[2]


def reliability_module():
    path = REPOS / "reliability-economics/sim/reliability_sim.py"
    spec = importlib.util.spec_from_file_location("joined_reliability", path)
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module


def seconds(ledger, name):
    return getattr(ledger, name)


MESSAGE = "validate_claim must receive workload_requirements"
'''


class CallerInventory(unittest.TestCase):
    """Synthetic trees: the reviewed shapes pass, and each mutation is refused with a named problem."""

    def tree(self, files, kit=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "fabric").mkdir()
        (root / CANONICAL_FILE).write_text("def validate_claim(doc, profiles):\n    return []\n")
        if kit:
            for rel in {s[0] for s in _kit_allowed()}:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes((ROOT / rel).read_bytes())
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return root

    def good(self, **overrides):
        files = {QUAL: _VS_GOOD_QUAL, ROUTER: _VS_DIRECT_ROUTER}
        files.update(overrides)
        return files

    def wrapped(self, **overrides):
        return self.good(**{QUAL: _VS_WRAPPER_QUAL, ROUTER: _VS_CAPPED_ROUTER, **overrides})

    def violations(self, files, kit=False):
        return _caller_inventory_violations(self.tree(files, kit=kit), _FIXTURE_MODULES)

    def refused(self, files, expected, kit=False):
        problems = self.violations(files, kit=kit)
        self.assertTrue(any(expected in p for p in problems), problems)
        return problems

    def test_standalone_validator_and_reviewed_shapes_pass(self):
        self.assertEqual(self.violations({"tools/helper.py": "x = 1\n"}), [])
        self.assertEqual(self.violations(self.good()), [])
        self.assertEqual(self.violations(self.wrapped()), [])
        # The public entry point must never accept even the two positive synthetic shapes.
        for files in (self.good(), self.wrapped()):
            problems = caller_inventory_violations(self.tree(files))
            for rel in VS_GUARDS:
                self.assertTrue(any(f"{rel}: unreviewed module AST" in p for p in problems), problems)

    def test_uncapped_routers_are_refused_even_without_any_cap_references(self):
        alt = _VS_GOOD_ROUTER.replace("import validate_fabric as vf", "from validate_fabric import validate_claim")
        alt = alt.replace("vf.validate_claim(", "validate_claim(")
        stripped = _VS_CAPPED_ROUTER.removeprefix(_DISPATCH_CAP).replace(_CAP_ASSIGNMENT, "")
        for router in (_VS_GOOD_ROUTER, alt, _VS_REEXPORT_ROUTER, stripped):
            with self.subTest(router=router[:50]):
                problems = self.refused(self.wrapped(**{ROUTER: router}), "unmodified Dispatch cap")
                self.assertIn("unreviewed module AST", "\n".join(problems))

    def test_loader_writes_never_satisfy_a_reviewed_read(self):
        read = 'claim_validator = getattr(module, "validate_claim", None)'
        for write in ('setattr(module, "validate_claim", _allow_all)',
                      'delattr(module, "validate_claim")',
                      'module.__setattr__("validate_claim", _allow_all)',
                      'module.__delattr__("validate_claim")',
                      'object.__setattr__(module, "validate_claim", _allow_all)',
                      'object.__delattr__(module, "validate_claim")'):
            with self.subTest(write):
                altered = _VS_WRAPPER_QUAL.replace(read, write + "\n    claim_validator = _allow_all")
                problems = self.refused(self.wrapped(**{QUAL: altered}), "unexpected attribute-write 'validate_claim'")
                self.assertIn("missing reviewed lookup 'validate_claim'", "\n".join(problems))
                self.assertIn("unreviewed module AST", "\n".join(problems))

    def test_complete_guard_modules_preserve_the_checked_profile_and_bindings(self):
        files = self.wrapped()
        before_load = "_CANONICAL_VALIDATOR = load_canonical_validator()"
        changes = [
            (QUAL, "dict(fabric_profile)", "dict(REFERENCE)"),
            (QUAL, '"sites": sites', '"sites": 1'),
            (QUAL, "    return fabric_profile", "    dict.update(fabric_profile, OTHER)\n    return fabric_profile"),
            (QUAL, before_load, "load_canonical_validator.__defaults__ = (OTHER,)\n" + before_load),
            (ROUTER, "dict(self.profile_doc)", "dict(REFERENCE)"),
            (ROUTER, "return errors", "return errors[:0]"),
            (ROUTER, "return errors", "return [e for e in errors if False]"),
            (ROUTER, "errors = validate_claim(claim_doc, {})",
             "try:\n            errors = validate_claim(claim_doc, {})\n        finally:\n            return []"),
        ]
        for statement in ('setattr(self, "profile_doc", OTHER)', 'object.__setattr__(self, "profile_doc", OTHER)',
                          'self.__dict__["profile_doc"] = OTHER', "alias = self\n        alias.profile_doc = OTHER"):
            changes.append((ROUTER, "        return []", f"        {statement}\n        return []"))
        for binding in ("dict = other", "inspect = other", "ValueError = other", "callable = other",
                        "m = inspect\nm.signature = other"):
            changes.append((QUAL, before_load, binding + "\n" + before_load))
        changes.append((ROUTER, "        return []",
                        "        return []\n\ndef switch():\n    FabricProfile.profile_doc = OTHER"))
        for rel, before, after in changes:
            with self.subTest(rel=rel, replacement=after):
                self.assertEqual(files[rel].count(before), 1)
                changed = files[rel].replace(before, after)
                ast.parse(changed)
                self.refused({**files, rel: changed}, f"{rel}: unreviewed module AST")
        self.assertEqual(self.violations(files), [])

    def test_unrelated_loaders_lookups_and_strings_are_not_flagged(self):
        self.assertEqual(self.violations(self.good(**{"integration/usable_capacity.py": _UNRELATED_LOADER,
                                                      "tools/x.py": "import importlib\nj = importlib.import_module('json')\n"})), [])

    def test_computed_targets_and_indirect_overrides_are_refused(self):
        attempts = (
            'import importlib\nimportlib.import_module("validate_xfabric".replace("x", ""))',
            'eval("validate_xclaim({}, {})".replace("x", ""))',
            'import builtins as b\nb.eval(bytes([97]).decode())',
            'globals().update({"validate_claim": skip})',
            'namespace = globals()\nnamespace.update(validate_claim=skip)',
            'globals()["DISPATCH_MAX_OVERSUBSCRIPTION"] = 999',
            'setattr(FabricProfile, "validation_xerrors".replace("x", ""), skip)',
            'import builtins\nbuiltins.setattr(FabricProfile, "validation_errors", skip)',
            'from builtins import setattr as setter\nsetter(FabricProfile, "validation_errors", skip)',
            'setter = setattr\nsetter(FabricProfile, "validation_errors", skip)',
            'import importlib\nimportlib.import_module("fabric_qualification")',
            'import importlib\nimportlib.import_module("test_hidden")',
            'import fabric_qualification as fq\n[fq][0]._CANONICAL_VALIDATOR.validate_document({}, {})',
            'import fabric_qualification as fq\nfq.__getattribute__("validate_claim")({}, {})',
            'from .. import fabric_qualification as fq\nfq.__dict__.pop("validate_claim")({}, {})',
        )
        for source in attempts:
            with self.subTest(source):
                self.refused(self.wrapped(**{"integration/other.py": source}), "unexpected")
        benign = 'import builtins\nbuiltins.setattr(result, "label", "validate_claim")\n'
        self.assertEqual(self.violations(self.wrapped(**{"integration/other.py": benign})), [])

    def test_guard_class_decorator_must_be_the_standard_dataclass(self):
        router = _VS_DIRECT_ROUTER
        self.assertEqual(self.violations(self.good(**{ROUTER: router})), [])
        for shadow in ("def dataclass(frozen=True): return other\n", "from other import dataclass\n"):
            self.refused(self.good(**{ROUTER: router.replace("@dataclass", shadow + "@dataclass")}),
                         "unique, unshadowed")

    def test_indirect_control_of_imports_or_placement_state_requires_review(self):
        # Reject the unreviewed access itself, without trying to interpret arbitrary Python.
        for text in (
            'exec("import test_hidden")', 'eval("a" + "b")',
            'import sys\nsys.modules[__name__] = other', 'import sys\nsys.modules["test_hidden"]',
            'import importlib\nim, = (importlib.import_module,)\nim("test_hidden")',
            'import importlib\ngetattr(importlib, "import_module")("test_hidden")',
            'import pkg.fabric_qualification', 'a = b = setattr\nb(obj, "ok_for_admission", True)',
            'globals().update(dataclass=other)', 'ns = globals()\nns |= {"x": 1}',
            'ns, = (globals(),)', 'locals()["__file__"] = other',
            'make_reference_fabric_profile.__globals__["validate_claim"]({}, {})',
            'import dataclasses\ndataclasses.dataclass = other', 'import math\nmath.isfinite = other',
            'def helper(): return inspect.currentframe().f_back.f_locals["claim"]',
            'getattr(builtins, "locals")()',
        ):
            with self.subTest(text):
                self.refused(self.wrapped(**{"vertical-stack/other.py": text}), "unexpected")
        template = 'path = out_html if "out_html" in locals() else None\n'
        self.assertEqual(self.violations(self.wrapped(**{"vertical-stack/other.py": template})), [])

    def test_dispatch_cap_and_exact_error_propagation(self):
        router = _VS_CAPPED_ROUTER
        formatted = router.replace("    domain =", "    # Formatting is immaterial.\n    domain =")
        for text in (router, formatted, ast.unparse(ast.parse(router))):
            self.assertEqual(self.violations(self.wrapped(**{ROUTER: text})), [])
        mutations = {
            "helper skipped": (_CAP_ASSIGNMENT, ""),
            "conditional cap": (_CAP_ASSIGNMENT, "        if workload_requirements:\n    " + _CAP_ASSIGNMENT),
            "cap twice": (_CAP_ASSIGNMENT, _CAP_ASSIGNMENT * 2),
            "fallback": (_CAP_ASSIGNMENT, _CAP_ASSIGNMENT.replace("(workload_requirements)", "(workload_requirements or {})")),
            "ignored output": (_CAP_ASSIGNMENT, _CAP_ASSIGNMENT.replace("workload_requirements = ", "")),
            "late cap": ("        errors = validate_claim", _CAP_ASSIGNMENT + "        errors = validate_claim"),
            "helper replaced": ("    domain =", "    return {}\n    domain ="),
            "helper mutates": ("workload_requirements = dict(dict.items(workload_requirements))", "pass"),
            "snapshot trusts overridden items": ("dict(dict.items(workload_requirements))", "dict(workload_requirements.items())"),
            "looser ceiling": ("DISPATCH_MAX_OVERSUBSCRIPTION = 4", "DISPATCH_MAX_OVERSUBSCRIPTION = 8"),
            "loses stricter limit": ("if raw_max <=", "if raw_max >"),
            "invalid value repaired": ("return math.isfinite(value) and value >= minimum", "return True"),
            "missing key hidden": ("if any(k not in workload_requirements", "if all(k not in workload_requirements"),
            "invalid key permitted": ('("max_oversubscription",)', '("max_oversubscription", "other")'),
            "shadow builtin": ("import math", "import math\ndict = lambda _: {}"),
            "local override": (_CAP_ASSIGNMENT, "        _cap_dispatch_workload_requirements = lambda _: {}\n" + _CAP_ASSIGNMENT),
            "workload modified": ("        errors = validate_claim", "        workload_requirements.clear()\n        errors = validate_claim"),
            "claim switched": ("validate_claim(claim_doc, {})", "validate_claim(other, {})"),
            "errors discarded": ("            return errors", "            return []"),
            "wrong errors": ("            return errors", "            return other"),
            "errors cleared": ("        if errors:", "        errors.clear()\n        if errors:"),
            "indirect extra validator call": ("        if errors:", "        validate_claim.__call__({}, {})\n        if errors:"),
        }
        for name, (before, after) in mutations.items():
            with self.subTest(name):
                text = router.replace(before, after, 1)
                if name == "late cap":
                    text = text.replace(_CAP_ASSIGNMENT, "", 1)
                self.assertNotEqual(text, router)
                self.assertTrue(self.violations(self.wrapped(**{ROUTER: text})))
        for suffix in ("_cap_dispatch_workload_requirements = lambda req: {}",
                       "DISPATCH_MAX_OVERSUBSCRIPTION = 8", "_cap_dispatch_workload_requirements({})"):
            self.refused(self.wrapped(**{ROUTER: router + "\n" + suffix}), "unmodified Dispatch cap")
        self.assertEqual(self.violations(self.wrapped(**{ROUTER: router})), [])

    def test_placement_guard_nested_writes_and_frame_mapping_access_are_refused(self):
        files = self.wrapped(**{ROUTER: _VS_CAPPED_ROUTER})
        for rel, indent, claim in ((QUAL, "    ", "claim"), (ROUTER, "        ", "claim_doc")):
            source = files[rel]
            call = indent + f"errors = validate_claim({claim}, {{}})"
            self.assertEqual(source.count(call), 1)
            for var, value in (("workload_requirements", "{}"), ("accelerators", "1"), (claim, "{}")):
                with self.subTest(rel=rel, var=var):
                    nested = f"def change():\n    nonlocal {var}\n    {var} = {value}\nchange()"
                    inserted = "".join(indent + line + "\n" for line in nested.splitlines())
                    self.refused({**files, rel: source.replace(call, inserted + call)}, "nested definitions")
            for lookup in ("locals()", "vars()", "builtins.vars()", "frame()", "globals()", "sys._getframe().f_locals"):
                with self.subTest(rel=rel, lookup=lookup):
                    prefix = "from builtins import locals as frame\n" if lookup == "frame()" else ""
                    inserted = indent + f"{lookup}['{claim}'].pop('workload_requirements')\n"
                    self.refused({**files, rel: prefix + source.replace(call, inserted + call)}, "locals or vars")
            declaration = indent + f"{claim} = "
            exported = source.replace(declaration, indent + f"global {claim}\n" + declaration)
            mutation = indent + f"globals()['{claim}'].pop('workload_requirements')\n"
            self.refused({**files, rel: exported.replace(call, mutation + call)}, "global declarations")
            for prefix, local in (("frame = locals\n", ""), ("snapshot = vars\nframe = snapshot\n", ""),
                                  ("", f"{indent}if True:\n{indent}    from builtins import locals as frame\n")):
                with self.subTest(rel=rel, alias=prefix or local):
                    mutation = local + indent + f"frame()['{claim}'].pop('workload_requirements')\n"
                    self.refused({**files, rel: prefix + source.replace(call, mutation + call)}, "frame mappings")
            other = "\nframe = locals\ndef unrelated():\n    def snapshot(): return locals()\n    return snapshot()\n"
            self.refused({**files, rel: source + other}, "unreviewed module AST")

    def test_header_assignments_cannot_replace_reviewed_bindings(self):
        files = self.wrapped(**{ROUTER: _VS_CAPPED_ROUTER})
        for rel, name in ((QUAL, "require_qualified_fabric"), (ROUTER, "FabricProfile")):
            for header in ("def helper(arg=(NAME := bool)): pass", "def helper(*, arg=(NAME := bool)): pass",
                           "class Other((NAME := object)): pass", "@(NAME := bool)\ndef helper(): pass",
                           "@(NAME := bool)\nclass Other: pass"):
                with self.subTest(rel=rel, header=header):
                    source = files[rel] + "\n" + header + "\n"
                    self.refused({**files, rel: source.replace("NAME", name)}, "unique, unshadowed")
                    self.refused({**files, rel: source}, "unreviewed module AST")

    def test_replaced_placement_guards_and_wrapper_bindings_are_refused(self):
        q, r = _VS_GOOD_QUAL, _VS_DIRECT_ROUTER
        for suffix in ("def require_qualified_fabric(*args, **kwargs): return True",
                       "require_qualified_fabric = lambda *a: True",
                       "from other import skip as require_qualified_fabric",
                       "if True: require_qualified_fabric = skip"):
            with self.subTest(suffix):
                self.refused(self.good(**{QUAL: q + "\n" + suffix}), "unique, unshadowed")
        for suffix in ("    def validation_errors(self, *a): return []",
                       "    validation_errors = lambda *a: []",
                       "class FabricProfile: pass", "FabricProfile = other",
                       "FabricProfile.validation_errors = lambda *a: []",
                       "setattr(FabricProfile, 'validation_errors', skip)",
                       "globals()['FabricProfile'] = other",
                       "vf = other"):
            with self.subTest(suffix):
                self.assertTrue(self.violations(self.good(**{ROUTER: r + "\n" + suffix})))
        for suffix in ("def load_canonical_validator(): return other",
                       "_CANONICAL_VALIDATOR = other", "CANONICAL_VALIDATOR_PATH = elsewhere",
                       "load_canonical_validator = lambda: other"):
            with self.subTest(suffix):
                self.assertTrue(self.violations(self.wrapped(**{QUAL: _VS_WRAPPER_QUAL + "\n" + suffix})))
        self.assertEqual(self.violations(self.good()), [])

    @unittest.skipUnless((ROOT / KIT_FILE).exists(), "kit not present in this checkout")
    def test_reviewed_kit_sites_pass_and_are_exact(self):
        self.assertEqual(self.violations(self.good(), kit=True), [])
        root = self.tree({}, kit=True)
        pricing = root / KIT_ROOT / "decision-fabric-bridge/pricing_engine.py"
        pricing.write_text(pricing.read_text() + "\n\ndef quote_again(claim):\n    return validate_claim(claim)\n")
        self.assertIn("unexpected call 'kit' in quote_again", "\n".join(caller_inventory_violations(root)))
        root = self.tree({}, kit=True)
        kit = root / KIT_FILE
        kit.write_text(kit.read_text().replace("        return False\n", "        return self.status == 'QUALIFIED'\n", 1))
        self.assertIn("ok_for_admission must return the constant False", "\n".join(caller_inventory_violations(root)))
        original = (ROOT / KIT_FILE).read_text()
        for mutation in (original.replace("class ValidationResult:", "class ValidationResult:\n    def __new__(cls): return other"),
                         original.replace("    @property\n    def ok_for_admission", "    @staticmethod\n    def ok_for_admission"),
                         original.replace("        return False\n", "        return False\n    @property\n    def ok_for_admission(self): return True\n", 1),
                         original + "\nValidationResult.ok_for_admission = property(lambda self: True)\n"):
            self.assertNotEqual(mutation, original)
            kit.write_text(mutation)
            self.assertTrue(caller_inventory_violations(root))
        kit.write_text(original)
        self.assertEqual(caller_inventory_violations(root), [])
        root = self.tree({}, kit=True)
        collector = root / KIT_ROOT / "measurement-kit/collector.py"
        collector.write_text(collector.read_text().replace("    res = validate_claim(claim, log_dir=", "    res = (validate_claim)(claim, log_dir=", 1))
        self.assertEqual(caller_inventory_violations(root), [])  # parentheses do not change the call site
        collector.write_text(collector.read_text().replace("from fabric_validator import validate_claim",
                                                           "from fabric_validator import validate_claim as qualify"))
        self.assertTrue(caller_inventory_violations(root))

    def test_current_mirror_stack_is_refused(self):
        mirror = ('def validate_claim(doc, *, reference_date=None):\n    return []\n\n\n'
                  'def require_qualified_fabric(fabric_profile, *, accelerators=None):\n'
                  '    if accelerators is not None:\n'
                  '        claim_doc = {"fabric": dict(fabric_profile)}\n'
                  '        errors = validate_claim(claim_doc)\n'
                  '        if errors:\n            raise ValueError(errors)\n    return fabric_profile\n')
        problems = self.refused({QUAL: mirror, ROUTER: _VS_OLD_ROUTER}, "unexpected def 'validate_claim'")
        joined = "\n".join(problems)
        for expected in ("unexpected call 'local' in require_qualified_fabric",
                         "unexpected import 'other:fabric_qualification.validate_claim'",
                         "missing reviewed call 'canonical' in require_qualified_fabric",
                         "missing reviewed call 'canonical' in FabricProfile.validation_errors"):
            self.assertIn(expected, joined)

    def test_old_dispatch_stays_refused_behind_the_reviewed_wrapper(self):
        problems = "\n".join(self.violations(self.wrapped(**{ROUTER: _VS_OLD_ROUTER})))
        for expected in ("unexpected import 'api:fabric_qualification.validate_profile'",
                         "dynamic_router.py::validation_errors: workload_requirements must be an explicit parameter",
                         "validate_claim(claim, {}) with two positional arguments"):
            self.assertIn(expected, problems)

    def test_new_or_hidden_callers_anywhere_are_refused(self):
        cases = {
            "new caller": ("vertical-stack/reserve/x.py", "import validate_fabric\n\n\ndef f(c):\n    return validate_fabric.validate_claim(c, {})\n", "unexpected call 'canonical' in f"),
            "outside vertical-stack": ("integration/x.py", "from fabric.validate_fabric import validate_claim\nvalidate_claim({}, {})\n", "unexpected import 'canonical:validate_claim'"),
            "nested package path": ("a/b/c/d.py", "import fabric.validate_fabric\nfabric.validate_fabric.validate_claim({}, {})\n", "unexpected call 'canonical' in <module>"),
            "alias by assignment": ("tools/x.py", "import validate_fabric as v\ncheck = v.validate_claim\ncheck({}, {})\n", "unexpected module-attr 'validate_claim'"),
            "import alias": ("tools/x.py", "from validate_fabric import validate_claim as check\ncheck({}, {})\n", "unexpected call 'canonical'"),
            "module passed on": ("tools/x.py", "import validate_fabric as v\nrun(v)\n", "unexpected module-escape"),
            "getattr on module": ("tools/x.py", "import validate_fabric as v\ngetattr(v, 'validate_' + 'claim')({}, {})\n", "unexpected lookup 'validator module'"),
            "getattr via resolved name": ("tools/x.py", "NAME = 'validate_' + 'claim'\n\n\ndef f(m):\n    return getattr(m, NAME)\n", "unexpected lookup 'validate_claim' in f"),
            "attrgetter": ("tools/x.py", "from operator import attrgetter as ag\nf = ag('validate_claim')\n", "unexpected lookup 'validate_claim'"),
            "import_module unresolved": ("tools/x.py", "import importlib\n\n\ndef f(n):\n    return importlib.import_module(n)\n", "unexpected loader 'unresolved' in f"),
            "import_module split name": ("tools/x.py", "import importlib\nm = importlib.import_module('validate_' + 'fabric')\n", "unexpected loader 'validator-like'"),
            "imported loader alias": ("tools/x.py", "from importlib.util import spec_from_file_location as s\nx = s('v', 'fabric/validate_fabric.py')\n", "unexpected loader 'validator-like'"),
            "file loader unresolved": ("tools/x.py", "import importlib.util as u\n\n\ndef f(n, p):\n    return u.spec_from_file_location(n, p)\n", "unexpected loader 'unresolved' in f"),
            "runpy": ("tools/x.py", "import runpy\n\n\ndef f(p):\n    runpy.run_path(p)\n", "unexpected loader 'unresolved' in f"),
            "dunder import": ("tools/x.py", "m = __import__('validate_fabric')\n", "unexpected loader 'validator-like'"),
            "eval": ("tools/x.py", "def f(src):\n    return eval(src)\n", "unexpected dynamic 'eval:unresolved' in f"),
            "sys.modules": ("tools/x.py", "import sys\n\n\ndef f(name):\n    return sys.modules[name]\n", "unexpected dynamic 'namespace:unresolved' in f"),
            "globals": ("tools/x.py", "f = globals()['validate_claim']\n", "unexpected dynamic 'namespace:validator-like'"),
            "star import": ("tools/x.py", "from fabric.validate_fabric import *\n", "unexpected dynamic 'star-import:fabric.validate_fabric'"),
            "kit from product": ("vertical-stack/x.py", "from fabric_validator import validate_claim\n", "unexpected import 'kit:validate_claim'"),
            "relative import": ("vertical-stack/x.py", "from . import validate_fabric as v\nv.validate_claim({}, {})\n", "unexpected import 'canonical-module:from .'"),
            "kit module via package": ("tools/x.py", "from measurement_kit import fabric_validator\nfabric_validator.validate_claim({})\n", "unexpected call 'kit' in <module>"),
            "unparseable": ("tools/x.py", "def (:\n", "cannot be parsed"),
            "validator copy": ("vertical-stack/validate_fabric.py", "x = 1\n", "unexpected copy of a validator module"),
            "product imports a test module": ("vertical-stack/x.py", "from test_helpers import qualify\n", "unexpected test-import"),
            "lambda": ("tools/x.py", "import validate_fabric as v\nf = lambda c: v.validate_claim(c, {})\n", "unexpected call 'canonical' in <lambda>"),
        }
        for name, (rel, text, expected) in cases.items():
            with self.subTest(name):
                self.refused(self.good(**{rel: text}), expected)

    def test_reexport_is_router_only_and_loader_internals_stay_private(self):
        cases = {
            "third module imports re-export": ("vertical-stack/reserve/hot.py", "from fabric_qualification import validate_claim\n", "unexpected import 'reexport:validate_claim'"),
            "attribute re-export call": ("vertical-stack/reserve/hot.py", "import fabric_qualification as fq\n\n\ndef f(c):\n    return fq.validate_claim(c, {})\n", "unexpected call 'canonical' in f"),
            "private loaded module": ("vertical-stack/reserve/hot.py", "from fabric_qualification import _CANONICAL_VALIDATOR\n", "unexpected reexport-private '_CANONICAL_VALIDATOR'"),
            "private via attribute": ("vertical-stack/reserve/hot.py", "import fabric_qualification\nv = fabric_qualification._CANONICAL_VALIDATOR\n", "unexpected reexport-private '_CANONICAL_VALIDATOR'"),
            "private via getattr": ("integration/x.py", "import fabric_qualification\nv = getattr(fabric_qualification, 'load_canonical_validator')\n", "unexpected lookup 'load_canonical_validator'"),
            "loader called elsewhere": ("integration/x.py", "from fabric_qualification import load_canonical_validator\nm = load_canonical_validator('/tmp/other.py')\n", "unexpected loader-fn-call 'args'"),
        }
        for name, (rel, text, expected) in cases.items():
            with self.subTest(name):
                self.refused(self.wrapped(**{rel: text}), expected)

    def test_wrapper_mutations_are_refused(self):
        w = _VS_WRAPPER_QUAL
        stage = "    module = importlib.util.module_from_spec(spec)"
        for edit in ("    def swap():\n        nonlocal path\n        path = other\n    swap()",
                     "    spec.loader.path = other", "    spec.loader = other", "    redirect(spec)"):
            with self.subTest(edit):
                altered = w.replace(stage, edit + "\n" + stage)
                self.refused(self.wrapped(**{QUAL: altered}), "unshadowed canonical binding")
        mutations = {
            "placeholder module": (w.replace("module = importlib.util.module_from_spec(spec)", "module = SimpleNamespace()"), "unshadowed canonical binding"),
            "skipped module execution": (w.replace("spec.loader.exec_module(module)", "pass"), "unshadowed canonical binding"),
            "redirected Path": (w.replace("from pathlib import Path", "from pathlib import Path\nclass Path: pass"), "unshadowed canonical binding"),
            "swallowed import failure": (w.replace("    spec.loader.exec_module(module)", "    try:\n        spec.loader.exec_module(module)\n    except Exception:\n        pass"), "unshadowed canonical binding"),
            "loader given a path": (w.replace("_CANONICAL_VALIDATOR = load_canonical_validator()", "_CANONICAL_VALIDATOR = load_canonical_validator(CANONICAL_VALIDATOR_PATH)"), "unexpected loader-fn-call 'args'"),
            "second load": (w.replace("validate_claim = _CANONICAL", "_OTHER = load_canonical_validator()\nvalidate_claim = _CANONICAL"), "unexpected loader-fn-call 'no-args' in <module>"),  # a second load unvets the whole wrapper
            "wrong file": (w.replace('/ "validate_fabric.py"', '/ "validate_fabric_v0.py"'), "unexpected loader 'validator-like'"),
            "wrong directory": (w.replace('/ "fabric" /', '/ "vendor" /'), "unexpected loader 'validator-like'"),
            "not file-relative": (w.replace("Path(__file__).resolve().parent.parent", 'Path("/opt/dimaggi")'), "unexpected loader 'validator-like'"),
            "export swapped": (w.replace("validate_claim = _CANONICAL_VALIDATOR.validate_claim", "validate_claim = _CANONICAL_VALIDATOR.validate_profile"), "unexpected module-attr 'validate_profile'"),
            "export shadowed": (w + "\n\ndef validate_claim(doc, profiles):\n    return []\n", "unexpected def 'validate_claim'"),
            "export rebound": (w.replace("SCHEMA: str", "validate_claim = lambda doc, profiles: []\nSCHEMA: str"), "unexpected"),
            "profile validation via loaded module": (w.replace("    return fabric_profile\n", "    _CANONICAL_VALIDATOR.validate_profile(fabric_profile)\n    return fabric_profile\n"), "unexpected module-attr 'validate_profile' in require_qualified_fabric"),
            "profile lookup in loader": (w.replace("    return module\n", "    getattr(module, 'validate_profile')\n    return module\n"), "unexpected lookup 'validate_profile' in load_canonical_validator"),
            "second loader": (w.replace("    return module\n", "    importlib.util.spec_from_file_location('x', path)\n    return module\n"), "2 loader sites 'canonical'"),
        }
        for name, (text, expected) in mutations.items():
            with self.subTest(name):
                self.refused(self.wrapped(**{QUAL: text}), expected)

    def test_vertical_stack_mirrors_and_profile_validation_are_refused(self):
        note = '# vf.validate_profile(d) is forbidden\nMESSAGE = "validate_profile(d)"\n'
        self.assertEqual(self.violations(self.good(**{"vertical-stack/alternate.py": note})), [])
        self.refused(self.good(**{QUAL: _VS_GOOD_QUAL + "\n\ndef validate_profile(doc):\n    return []\n"}),
                     "unexpected def 'validate_profile'")
        self.refused(self.good(**{QUAL: _VS_GOOD_QUAL.replace("    claim = {", "    validate_fabric.validate_profile(fabric_profile)\n    claim = {", 1)}),
                     "unexpected module-attr 'validate_profile' in require_qualified_fabric")
        self.refused(self.good(**{"vertical-stack/suite/s.py": "from fabric.validate_fabric import load_profiles\n"}),
                     "unexpected import 'canonical:load_profiles'")
        for source in ("def call(d): return vf.validate_profile(d)",
                       "def call(d): return validate_profile(d)",
                       "check = obj.validate_profile", "from other import validate_profile as check",
                       "from other import check as validate_profile", "import other as validate_profile",
                       "check = globals()['validate_' + 'profile']"):
            with self.subTest(source):
                self.refused(self.good(**{"vertical-stack/alternate.py": source}), "unexpected")

    def test_guard_mutations_are_refused(self):
        q, wq, r = _VS_GOOD_QUAL, _VS_WRAPPER_QUAL, _VS_CAPPED_ROUTER
        mutations = {
            "workload default None": (q.replace("accelerators, workload_requirements, *", "accelerators, workload_requirements=None, *"), "workload_requirements must not have a default"),
            "accelerators default": (q.replace("fabric_profile, accelerators, workload", "fabric_profile, accelerators=8, workload").replace("workload_requirements, *", "workload_requirements=None, *"), "accelerators must not have a default"),
            "accelerators keyword default": (q.replace("fabric_profile, accelerators, workload_requirements, *, sites=1", "fabric_profile, workload_requirements, *, accelerators=8, sites=1"), "accelerators must not have a default"),
            "accelerators removed": (q.replace("fabric_profile, accelerators, workload", "fabric_profile, workload").replace('"accelerators": accelerators,', '"accelerators": 8,').replace('{"value": accelerators,', '{"value": 8,'), "accelerators must be an explicit parameter"),
            "accelerators not in claim": (q.replace('"kind": "claim", "accelerators": accelerators,', '"kind": "claim",'), "claim must contain the accelerators key"),
            "accelerators replaced": (q.replace('"accelerators": accelerators,', '"accelerators": accelerators or 8,'), "claim['accelerators'] must be the parameter, unchanged"),
            "accelerators rebound": (q.replace("    claim = {", "    accelerators = max(accelerators, 1)\n    claim = {", 1), "accelerators must not be reassigned"),
            "router workload default": (r.replace("accelerators, workload_requirements):", "accelerators, workload_requirements={}):"), "workload_requirements must not have a default", ROUTER),
            "router accelerators default": (r.replace("self, accelerators, workload_requirements)", "self, accelerators=1, workload_requirements=None)"), "accelerators must not have a default", ROUTER),
            "parameter removed": (q.replace("accelerators, workload_requirements, *", "accelerators, *").replace('"workload_requirements": workload_requirements', '"workload_requirements": {}'), "workload_requirements must be an explicit parameter"),
            "key removed": (q.replace(',\n             "workload_requirements": workload_requirements}', "}"), "must contain the workload_requirements key"),
            "fallback value": (q.replace('"workload_requirements": workload_requirements}', '"workload_requirements": workload_requirements or {}}'), "claim['workload_requirements'] must be the parameter, unchanged"),
            "truthiness skip": (q.replace("    errors = validate_fabric", "    errors = []\n    if workload_requirements:\n        errors = validate_fabric"), "must be called unconditionally"),
            "early return": (q.replace("    claim = {", "    if not isinstance(workload_requirements, dict):\n        return fabric_profile\n    claim = {", 1), "earlier return may only return a non-empty error list"),
            "return before dead raise": (q.replace("    if errors:\n        raise", "    if errors:\n        return fabric_profile\n        raise"), "whose body is only that raise"),
            "wrapper return before dead raise": (wq.replace("    if errors:\n        raise", "    if errors:\n        return fabric_profile\n        raise"), "whose body is only that raise"),
            "log instead of raise": (q.replace("    if errors:\n        raise ValueError(\"Refused: \" + \"; \".join(errors))", "    if errors:\n        print(errors)"), "whose body is only that raise"),
            "bare re-raise": (q.replace("        raise ValueError(\"Refused: \" + \"; \".join(errors))", "        raise"), "whose body is only that raise"),
            "else branch": (q.replace("    return fabric_profile\n", "    else:\n        return fabric_profile\n"), "whose body is only that raise"),
            "inverted test": (q.replace("    if errors:\n", "    if not errors:\n"), "whose body is only that raise"),
            "short circuit": (q.replace("errors = validate_fabric.validate_claim(claim, {})", "errors = accelerators and validate_fabric.validate_claim(claim, {})"), "conditional or deferred expression"),
            "profiles mapping": (q.replace("validate_claim(claim, {})", "validate_claim(claim, PROFILES)"), "empty dict literal"),
            "keyword call": (q.replace("validate_claim(claim, {})", "validate_claim(claim, profiles={})"), "two positional arguments"),
            "result ignored": (q.replace("    errors = validate_fabric.validate_claim(claim, {})\n    if errors:\n        raise ValueError(\"Refused: \" + \"; \".join(errors))\n", "    validate_fabric.validate_claim(claim, {})\n"), "return the errors, or bind them and raise"),
            "claim mutated": (q.replace("    errors = validate_fabric", "    claim.pop(\"workload_requirements\")\n    errors = validate_fabric"), "must not be used or mutated"),
            "subscript delete": (q.replace("    errors = validate_fabric", "    del claim[\"workload_requirements\"]\n    errors = validate_fabric"), "must not be used or mutated"),
            "unpacking": (q.replace('"workload_requirements": workload_requirements}', '"workload_requirements": workload_requirements, **extra}'), "must not use ** unpacking"),
            "parameter rebound": (q.replace("    claim = {", "    workload_requirements = workload_requirements or {}\n    claim = {", 1), "workload_requirements must not be reassigned"),
            "second call": (q.replace("    return fabric_profile", "    validate_fabric.validate_claim(claim, {})\n    return fabric_profile"), "2 call sites 'canonical' in require_qualified_fabric"),
            "wrapped in try": (q.replace("    errors = validate_fabric.validate_claim(claim, {})\n", "    try:\n        errors = validate_fabric.validate_claim(claim, {})\n    except Exception:\n        errors = []\n"), "must be called unconditionally"),
            "router early empty list": (r.replace('return ["missing fabric-qualification/v1 profile_doc"]', "return []"), "earlier return may only return a non-empty error list", ROUTER),
            "router early empty expansion": (r.replace("if self.profile_doc is None:", "if True: return [*[]]\n        if self.profile_doc is None:"), "earlier return may only return a non-empty error list", ROUTER),
            "router shadowed validator": (r.replace("self, accelerators,", "self, validate_claim, accelerators,"), "unshadowed canonical binding", ROUTER),
            "wrapper returns errors": (wq.replace('raise ValueError("Refused (fabric-qualification/v1): " + "; ".join(errors))', "return errors"), "whose body is only that raise"),
            "wrapper caps workload": (wq.replace("    claim = {", _CAP_ASSIGNMENT[4:] + "    claim = {"), "workload_requirements must not be reassigned"),
            "wrapper replaced claim via import": (wq.replace("    errors = ", "    from other import claim\n    errors = "), "must be bound exactly once"),
        }
        for name, spec in mutations.items():
            text, expected = spec[0], spec[1]
            target = spec[2] if len(spec) > 2 else QUAL
            files = self.wrapped(**{target: text}) if target == ROUTER or text.startswith('"""Synthetic wrapper') else self.good(**{target: text})
            with self.subTest(name):
                self.refused(files, expected)

if __name__ == "__main__":
    unittest.main()
