#!/usr/bin/env python3
"""End-to-end integration tests for the Unified Vertically Integrated Stack MCP Server & Dashboard."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_VS_ROOT = _THIS_DIR.parent
for p in (str(_THIS_DIR), str(_VS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from build_vertical_dashboard import build_vertical_dashboard  # noqa: E402
from fabric_qualification import make_reference_fabric_profile  # noqa: E402
from mcp_vertical_server import handle_rpc  # noqa: E402


class VerticalSuiteTests(unittest.TestCase):
    def test_mcp_all_tools_and_missing_fabric_refusal(self) -> None:
        r = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = [t["name"] for t in r["result"]["tools"]]
        self.assertEqual(names, ["size_hotswap_reserve", "run_dispatch_benchmark", "inspect_stack_catalog"])
        # B1: duplicate token-factory tool must not exist
        self.assertNotIn("evaluate_token_factory", names)

        r_res = handle_rpc({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "size_hotswap_reserve", "arguments": {
                "coherent_nodes": 16, "gpus_per_node": 8, "target_availability_nines": 3.5,
                "failure_domains": 4, "single_coherent_fabric": True, "scale_out_fabric": "infiniband_ndr",
                "raw_price_per_gpu_hr": 3.19,
                "fabric_profile": make_reference_fabric_profile("mcp-ndr"),
            }}
        })
        self.assertFalse(r_res["result"]["isError"])

        # B2: missing fabric_profile must be refused fail-closed
        r_missing = handle_rpc({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "size_hotswap_reserve", "arguments": {
                "coherent_nodes": 16, "gpus_per_node": 8, "target_availability_nines": 3.5,
                "failure_domains": 4, "single_coherent_fabric": True, "scale_out_fabric": "infiniband_ndr",
                "raw_price_per_gpu_hr": 3.19,
            }}
        })
        self.assertTrue(r_missing["result"]["isError"])
        self.assertIn("REFUSED", r_missing["result"]["content"][0]["text"])

    def test_vertical_dashboard_builds_without_logo_png_or_duplicate_token_factory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = build_vertical_dashboard(os.path.join(td, "index.html"))
            with open(p, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("DIMAGGI AI", txt)
            self.assertIn("the Token Factory engine (separate, internal)", txt)
            self.assertNotIn("logo.png", txt)


if __name__ == "__main__":
    unittest.main()
