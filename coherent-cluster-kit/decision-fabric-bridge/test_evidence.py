"""Synthetic refusal, recovery and profile-only adapter tests."""
import copy
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / x) for x in ("measurement-kit", "cluster-qual-app")]
from collector import DRY_RUN_SCENARIOS, run_dry_run
from fabric_validator import validate_claim
from k8s_dra_kueue_export import export_k8s_manifests
from mcp_server import handle_rpc
from pricing_engine import price_coherent_cluster

PASS = "coherent-ib-h100-pass"


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.logs = self.root / "raw_logs"
        self.claim = run_dry_run(PASS, td.name)

    def assert_closed(self, claim, **kw):
        self.assertEqual(validate_claim(claim, **kw).status, "REFUSED")
        with self.assertRaises(ValueError):
            price_coherent_cluster(claim, allow_degraded=True, **kw)
        with self.assertRaises(ValueError):
            export_k8s_manifests(claim, **kw)

    def test_dry_run_labels_every_output_and_never_confers_admission(self):
        for name in DRY_RUN_SCENARIOS:
            with self.subTest(name=name):
                root = self.root / name
                c = run_dry_run(name, root)
                self.assertEqual(c["evidence_class"], "SIMULATED")
                self.assertEqual(c["verdict"]["evidence_class"], "SIMULATED")
                self.assertIn("SIMULATED", (root / "QUALIFICATION_REPORT.md").read_text())
                self.assertFalse(validate_claim(c).ok_for_admission)
                if c["verdict"]["status"] == "REFUSED":
                    self.assertIsNone(c["capacity_summary"])
                    self.assertNotIn("Cost per Useful", (root / "QUALIFICATION_REPORT.md").read_text())
                else:
                    q = price_coherent_cluster(c, allow_degraded=True)
                    self.assertEqual(q.evidence_class, "SIMULATED")

    def test_dry_run_cannot_be_promoted_by_labels_hashes_or_receipt_fields(self):
        for ev in ("measured", "MEASURED", "EMULATED-MEASURED"):
            c = dict(self.claim, evidence_class=ev)
            c["measurement_receipt"] = dict(source="synthetic", as_of=c["as_of_date"],
                                             cluster_id=c["cluster_identity"]["cluster_name"], run_id="trial")
            self.assert_closed(c)
            self.assert_closed(c, log_dir=self.logs)
        self.assertEqual(validate_claim(self.claim, log_dir=self.logs).status, "QUALIFIED")

    def test_explicit_log_bundle_checked_by_each_consumer(self):
        self.assert_closed(self.claim, log_dir=self.root / "absent")
        f = self.logs / "02_scale_up_nccl.log"
        raw = f.read_bytes()
        f.write_bytes(raw + b"changed")
        self.assert_closed(self.claim, log_dir=self.logs)
        f.write_bytes(raw)
        self.assertEqual(price_coherent_cluster(self.claim, log_dir=self.logs).verdict_status, "QUALIFIED")
        self.assertIn("SIMULATED", export_k8s_manifests(self.claim, log_dir=self.logs))
        for hashes in ({}, {"../bad": ""}, {"02_scale_up_nccl.log": "123"}):
            c = copy.deepcopy(self.claim)
            c["provenance"]["raw_log_sha256"] = hashes
            self.assert_closed(c, log_dir=self.logs)

    def test_statement_dates_are_canonical_and_no_later_than_utc_today(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        for day in ("2024-02-30", "2024-W01-1", "20240229", "2024-02-29\n", "bad", None,
                    (today + dt.timedelta(days=1)).isoformat()):
            with self.subTest(day=day):
                self.assert_closed(dict(self.claim, as_of_date=day))
        self.assertEqual(validate_claim(dict(self.claim, as_of_date="2024-02-29")).status, "QUALIFIED")
        self.assertEqual(validate_claim(self.claim, reference_date=today - dt.timedelta(days=1)).status, "REFUSED")

    def test_malformed_or_inconsistent_fixture_is_refused_and_cannot_taint_the_next_run(self):
        for part, key, value in (
            ("capacity_summary", "raw_accelerators", 33), ("capacity_summary", "useful_accelerators", 1000),
            ("scale_up", "domain_size_accelerators", True), ("scale_up", "domain_size_accelerators", 33),
            ("scale_up", "interconnect", []), ("scale_out", "fabric_type", {}),
            ("scale_out", "rdma_congestion_ratio", 10 ** 500), ("cluster_identity", "node_inventory", ["a"] * 4),
        ):
            with self.subTest(key=key):
                c = copy.deepcopy(self.claim)
                c[part][key] = value
                self.assert_closed(c)
        self.claim["scale_up"]["rail_affinity_verified"] = False
        fresh = run_dry_run(PASS, self.root)
        self.assertTrue(fresh["scale_up"]["rail_affinity_verified"])

    def test_rpc_labels_and_refuses_promoted_fixtures(self):
        for tool in ("qualify_fabric", "price_coherent_cluster", "export_k8s_topology"):
            for evidence, refused in (("MEASURED", True), ("SIMULATED", False)):
                args = {"claim": dict(self.claim, evidence_class=evidence)}
                res = handle_rpc({"id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
                self.assertIs(res["result"]["isError"], refused)
                if not refused:
                    self.assertIn("SIMULATED", res["result"]["content"][0]["text"])

    def test_canonical_workload_contract_can_be_checked_but_never_becomes_a_quote(self):
        try:
            from fabric import validate_fabric as shared
        except ImportError:
            self.skipTest("put the canonical usable-compute #11 checkout on PYTHONPATH")
        source = Path(shared.__file__).parent / "examples" / "claim-workload-qualified.json"
        doc = json.loads(source.read_text())
        result = validate_claim(doc)
        self.assertEqual(result.status, "CONTRACT_VALID", result)
        self.assertFalse(result.ok_for_admission)
        for consumer in (price_coherent_cluster, export_k8s_manifests):
            with self.assertRaises(ValueError):
                consumer(doc)
        self.assert_closed(dict(doc, evidence_class="MEASURED"))
        self.assert_closed(dict(self.claim, **doc))
        doc["workload_requirements"]["min_checkpoint_gbps_per_accel"] = 10 ** 6
        self.assert_closed(doc)

    def test_canonical_labels_dates_logs_and_inline_profiles(self):
        try:
            from fabric import validate_fabric as shared
        except ImportError:
            self.skipTest("put the canonical validator checkout on PYTHONPATH")
        root = Path(shared.__file__).parent
        doc = json.loads((root / "examples" / "claim-workload-qualified.json").read_text())
        profile = shared.load_profiles(root / "profiles")[doc["fabric"]]
        inline = dict(doc, fabric=profile, evidence_class="SIMULATED")
        multi = dict(doc, single_fabric=False, sites=2, site_claims=[
            {"site": site, "accelerators": 2048, "fabric": profile} for site in ("a", "b")
        ])
        del multi["fabric"]
        for base in (doc, inline, multi):
            for label in ("ASSUMPTION", "scenario", "SIMULATED"):
                with self.subTest(label=label, sites=base["sites"]):
                    result = validate_claim(dict(base, evidence_class=label))
                    self.assertEqual((result.status, result.evidence_class), ("CONTRACT_VALID", label))
                    self.assertFalse(result.ok_for_admission)
            for bad in (dt.date(2000, 1, 1), dt.datetime(2026, 12, 8)):
                with self.subTest(date=bad):
                    self.assertEqual(validate_claim(base, reference_date=bad).status, "REFUSED")
            self.assert_closed(base, log_dir=self.logs)
        for alias, value in (("evidenceClass", "MEASURED"), ("measurementReceipt", {}),
                             ("okForAdmission", True)):
            with self.subTest(alias=alias):
                self.assert_closed(dict(doc, **{alias: value}))
                self.assert_closed(dict(doc, extra=[{alias: value}]))
                altered = copy.deepcopy(multi)
                altered["site_claims"][1]["fabric"][alias] = value
                self.assert_closed(altered)
        for changes in ({"evidence_class": "MEASURED"}, {"measurement_receipt": {}},
                        {"evidence_class": "EMULATED-MEASURED", "measurement_receipt": {"source": "client"}}):
            with self.subTest(changes=changes):
                promoted = dict(profile, **changes)
                self.assert_closed(dict(inline, fabric=promoted))
                altered = copy.deepcopy(multi)
                altered["site_claims"][1]["fabric"] = promoted
                self.assert_closed(altered)
        self.assertEqual(validate_claim(inline).status, "CONTRACT_VALID")

    def test_simulated_limitations_and_nested_promotions(self):
        for update in ({"not_measured": [""]}, {"not_measured": ["  "]}, {"not_measured": [123]},
                       {"measurement_level": "live_production_gold"}, {"measurement_level": []},
                       {"verdict": dict(self.claim["verdict"], evidence_class="MEASURED")},
                       {"verdict": dict(self.claim["verdict"], ok_for_admission=True)},
                       {"provenance": {"nested": [{"measurement_receipt": {}}]}}):
            with self.subTest(update=update):
                self.assert_closed(dict(self.claim, **update))
        self.assertEqual(validate_claim(self.claim).status, "QUALIFIED")

    def test_single_node_and_congestion_boundaries(self):
        scale = self.claim["scale_out"]
        identity = dict(self.claim["cluster_identity"], node_count=1, node_inventory=["node"])
        single = dict(self.claim, cluster_identity=identity)
        for fields in ({"fabric_type": ""}, {"fabric_type": "none"}, {"bw_gbps_per_accel": 0.0},
                       {"rdma_congestion_ratio": 1.01}, {"rdma_congestion_ratio": 5.0}):
            with self.subTest(fields=fields):
                self.assert_closed(dict(single, scale_out=dict(scale, **fields)))
        for ratio, expected in ((0.0, "QUALIFIED"), (0.1, "QUALIFIED"), (1.0, "DEGRADED")):
            case = dict(single, scale_out=dict(scale, rdma_congestion_ratio=ratio))
            self.assertEqual(validate_claim(case).status, expected)
            self.assertEqual(price_coherent_cluster(case, allow_degraded=True).verdict_status, expected)

    def test_preview_does_not_guess_a_driver_or_domain_for_other_devices(self):
        for technology, model in (("tpu_ici_ocs", "TPU"), ("ualink", "other")):
            case = copy.deepcopy(self.claim)
            case["scale_up"]["interconnect"] = technology
            case["cluster_identity"]["accelerator_model"] = model
            with self.subTest(technology=technology):
                self.assertEqual(validate_claim(case).status, "QUALIFIED")
                with self.assertRaisesRegex(ValueError, "preview"):
                    export_k8s_manifests(case)
                res = handle_rpc({"id": 5, "method": "tools/call", "params": {
                    "name": "export_k8s_topology", "arguments": {"claim": case}}})
                self.assertTrue(res["result"]["isError"])
                self.assertNotIn("gpu.nvidia.com", str(res))
        generic = copy.deepcopy(self.claim)
        generic["cluster_identity"]["accelerator_model"] = "generic simulated accelerator"
        preview = export_k8s_manifests(generic)
        self.assertNotIn("gpu.nvidia.com", preview)
        self.assertNotIn("nvlink-domain", preview)
        self.assertIn("dimaggi.ai/scale-up-domain", preview)
        self.assertIn("gpu.nvidia.com", export_k8s_manifests(self.claim))

    def test_nested_controls_counts_and_non_bmp_preview(self):
        for group, key, value in (("cluster_identity", "site_id", "site\n"),
                                  ("provenance", "tool_versions", {"collector": "\x00"}),
                                  ("thermal_and_stragglers", "throttle_events", 10**5000),
                                  ("scale_out", "failure_domains", 10**5000)):
            with self.subTest(group=group):
                altered = copy.deepcopy(self.claim)
                altered[group][key] = value
                self.assert_closed(altered)
        model = 'H100 🚀 "試験" / Rev.2'
        self.claim["cluster_identity"]["accelerator_model"] = model
        preview = export_k8s_manifests(self.claim)
        self.assertIn("acceleratorModel == " + json.dumps(model, ensure_ascii=False), preview)
        self.assertNotIn(r"\ud83d", preview)
        self.assertFalse(validate_claim(self.claim).ok_for_admission)

    def test_export_names_are_safe_kubernetes_names(self):
        for invalid in ("a\nb", "bad_name", "Upper", "-bad", "x" * 64):
            with self.assertRaises(ValueError):
                export_k8s_manifests(self.claim, namespace=invalid)
        with self.assertRaises(ValueError):
            export_k8s_manifests(dict(self.claim, claim_id="x\n---\n"))

    def test_preview_refuses_overlarge_single_claim(self):
        c = self.claim
        c["cluster_identity"]["raw_accelerators"] = 72
        c["scale_up"]["domain_size_accelerators"] = 72
        c["capacity_summary"].update(raw_accelerators=72, useful_accelerators=64.08)
        with self.assertRaisesRegex(ValueError, "32 devices"):
            export_k8s_manifests(c)

    def test_implicit_degraded_pricing_refused(self):
        c = run_dry_run("roce-congestion-collapse", self.root)
        with self.assertRaisesRegex(ValueError, "boolean"):
            price_coherent_cluster(c, allow_degraded="false")
        res = handle_rpc({"id": 1, "method": "tools/call", "params": {"name": "price_coherent_cluster",
                          "arguments": {"claim": c, "allow_degraded": "false"}}})
        self.assertTrue(res["result"]["isError"])
