#!/usr/bin/env python3
"""End-to-end tests for dimaggi-cluster-qual MCP server and qualification dashboard."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "measurement-kit"))

from collector import run_dry_run
from dashboard_builder import build_dashboard
from mcp_server import handle_rpc


class ClusterQualProductTests(unittest.TestCase):
    def test_mcp_initialize_and_tools_list(self):
        r1 = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(r1["result"]["serverInfo"]["name"], "dimaggi-cluster-qual")
        r2 = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in r2["result"]["tools"]]
        self.assertEqual(names, ["qualify_fabric", "price_coherent_cluster", "export_k8s_topology"])

    def test_mcp_qualify_price_and_export_flow(self):
        with tempfile.TemporaryDirectory() as td:
            good = run_dry_run("coherent-ib-h100-pass", td, as_of="2026-12-08")
            bad = run_dry_run("unqualified-multi-site", td, as_of="2026-12-08")

            q = handle_rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "qualify_fabric", "arguments": {"claim": good}}})
            self.assertFalse(q["result"]["isError"])
            self.assertEqual(json.loads(q["result"]["content"][0]["text"])["status"], "QUALIFIED")

            p = handle_rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "price_coherent_cluster", "arguments": {"claim": good, "target_currency": "EUR"}}})
            self.assertFalse(p["result"]["isError"])
            self.assertEqual(json.loads(p["result"]["content"][0]["text"])["currency"], "EUR")

            k = handle_rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "export_k8s_topology", "arguments": {"claim": good}}})
            self.assertFalse(k["result"]["isError"])
            self.assertIn("kind: Topology", k["result"]["content"][0]["text"])

            # Negative control: multi-site refused on pricing & export
            p_bad = handle_rpc({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "price_coherent_cluster", "arguments": {"claim": bad}}})
            self.assertTrue(p_bad["result"]["isError"])
            self.assertIn("REFUSED", p_bad["result"]["content"][0]["text"])

    def test_malformed_tool_requests_refuse_then_recover(self):
        self.assertEqual(handle_rpc([])["error"]["code"], -32600)
        for value in (None, False, 0, [], [1, 2], "bad"):
            for params in (value, {"name": "qualify_fabric", "arguments": value}):
                with self.subTest(params=params):
                    response = handle_rpc({"id": 7, "method": "tools/call", "params": params})
                    self.assertEqual(response["id"], 7)
                    self.assertEqual(response["error"]["code"], -32602)
                    self.assertNotIn("result", response)
        self.assertIn("result", handle_rpc({"id": 8, "method": "tools/list"}))

    def test_dashboard_generation_and_brand_compliance(self):
        with tempfile.TemporaryDirectory() as td:
            out = build_dashboard(os.path.join(td, "index.html"))
            html_txt = Path(out).read_text(encoding="utf-8")
            self.assertIn("DIMAGGI AI", html_txt)
            self.assertIn("coherent-ib-h100-pass", html_txt)
            self.assertNotIn("logo.png", html_txt)
            self.assertIn("SIMULATED", html_txt)
            self.assertNotIn('"evidence_class": "measured"', html_txt)
            self.assertNotIn("Calibrated Anchors", html_txt)
            self.assertEqual(html_txt, (Path(__file__).parent / "dashboard/index.html").read_text())


if __name__ == "__main__":
    unittest.main()
