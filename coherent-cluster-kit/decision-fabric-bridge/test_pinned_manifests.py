"""Strict structural tests using the pinned upstream schemas. No API server required."""
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "measurement-kit"))
from collector import run_dry_run
from k8s_dra_kueue_export import export_k8s_manifests


def _read(name, digest):
    data = Path(os.environ[name]).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{name} failed its pinned SHA-256 check")
    return data


def _strict(node):
    # Kubernetes pruning can silently discard unknown fields. Close declared
    # object shapes while preserving explicit maps like metadata.annotations.
    if isinstance(node, dict):
        if "properties" in node and node["properties"]:
            node.setdefault("additionalProperties", False)
        for child in node.values():
            _strict(child)
    elif isinstance(node, list):
        for child in node:
            _strict(child)


class PinnedManifestTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("K8S_DRA_SCHEMA") and os.getenv("KUEUE_TOPOLOGY_CRD"),
                         "set both pinned schema paths for the strict manifest tests")
    def test_parsed_dra_and_topology(self):
        import jsonschema
        import yaml

        dra = json.loads(_read("K8S_DRA_SCHEMA", "27e6082c1615229bb1c5d487c13ac5ec252d238dd42601233de831e102baeea0"))
        crd = yaml.safe_load(_read("KUEUE_TOPOLOGY_CRD", "73cd64fb5a7cb8e2efb9d0d2114e309b09fc79355fe6245c4a716424a05e25e9"))
        _strict(dra["components"])
        version, = [v for v in crd["spec"]["versions"] if v["served"] and v["name"] == "v1beta2"]
        schema = version["schema"]["openAPIV3Schema"]
        _strict(schema)
        with tempfile.TemporaryDirectory() as td:
            q = run_dry_run("coherent-ib-h100-pass", td)
            topology, device, template = yaml.safe_load_all(export_k8s_manifests(q, namespace="on"))
            self.assertEqual(template["metadata"]["namespace"], "on")
        for doc in (topology, device, template):
            self.assertEqual(doc["metadata"]["annotations"]["dimaggi.ai/evidence-class"], "SIMULATED")
        self.assertEqual(topology["apiVersion"], crd["spec"]["group"] + "/" + version["name"])
        self.assertEqual(topology["kind"], crd["spec"]["names"]["kind"])
        jsonschema.Draft4Validator(schema).validate(topology)
        labels = [level["nodeLabel"] for level in topology["spec"]["levels"]]
        self.assertEqual(len(set(labels)), len(labels))
        self.assertEqual(labels[-1], "kubernetes.io/hostname")
        for kind, obj in (("DeviceClass", device), ("ResourceClaimTemplate", template)):
            self.assertEqual(obj["apiVersion"], "resource.k8s.io/v1")
            self.assertEqual(obj["kind"], kind)
            check = jsonschema.Draft4Validator({
                "components": dra["components"], "$ref": "#/components/schemas/io.k8s.api.resource.v1." + kind,
            })
            check.validate(obj)
        devices = template["spec"]["spec"]["devices"]
        self.assertEqual(devices["constraints"][0]["matchAttribute"], "dimaggi.ai/scaleOutLeaf")
        req, = devices["requests"]
        self.assertEqual(set(req), {"name", "exactly"})
        self.assertEqual(req["exactly"], {"allocationMode": "ExactCount", "count": 8,
                                         "deviceClassName": device["metadata"]["name"]})
        q["cluster_identity"]["accelerator_model"] = 'synthetic "device"'
        generic_topology, generic_device, generic_template = yaml.safe_load_all(export_k8s_manifests(q))
        jsonschema.Draft4Validator(schema).validate(generic_topology)
        for obj in (generic_device, generic_template):
            jsonschema.Draft4Validator({
                "components": dra["components"],
                "$ref": "#/components/schemas/io.k8s.api.resource.v1." + obj["kind"],
            }).validate(obj)
        expression = generic_device["spec"]["selectors"][0]["cel"]["expression"]
        self.assertNotIn("gpu.nvidia.com", expression)
        self.assertIn("acceleratorModel == " + json.dumps(q["cluster_identity"]["accelerator_model"]), expression)
        q["cluster_identity"]["accelerator_model"] = 'H100 🚀 "試験" / Rev.2'
        _, unicode_device, _ = yaml.safe_load_all(export_k8s_manifests(q))
        expression = unicode_device["spec"]["selectors"][0]["cel"]["expression"]
        literal = json.dumps(q["cluster_identity"]["accelerator_model"], ensure_ascii=False)
        self.assertIn("acceleratorModel == " + literal, expression)
        req.update(req.pop("exactly"))
        with self.assertRaises(jsonschema.ValidationError):
            check.validate(template)

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "local schema checks need jsonschema")
    def test_fixture_schema_and_refusal_reports(self):
        import jsonschema

        schema_dir = Path(__file__).resolve().parents[1] / "measurement-kit" / "schema"
        schema = json.loads((schema_dir / "fabric-qualification.v1.1.schema.json").read_text())
        validator = jsonschema.Draft202012Validator(schema)
        from collector import DRY_RUN_SCENARIOS
        with tempfile.TemporaryDirectory() as td:
            for scenario in DRY_RUN_SCENARIOS:
                claim = run_dry_run(scenario, Path(td) / scenario)
                validator.validate(claim)
                for update in ({"evidence_class": "MEASURED"}, {"not_measured": [" "]},
                               {"not_measured": []}, {"measurement_level": "live_production_gold"},
                               {"scale_out": dict(claim["scale_out"], rdma_congestion_ratio=5.0)}):
                    with self.subTest(update=update), self.assertRaises(jsonschema.ValidationError):
                        validator.validate(dict(claim, **update))
