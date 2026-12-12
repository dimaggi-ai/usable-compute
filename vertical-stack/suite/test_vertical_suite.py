#!/usr/bin/env python3
"""End-to-end integration tests for the Unified Vertically Integrated Stack MCP Server & Dashboard."""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_VS_ROOT = _THIS_DIR.parent
for p in (
    str(_THIS_DIR),
    str(_VS_ROOT),
    str(_VS_ROOT / "reserve"),
    str(_VS_ROOT / "dispatch"),
    str(_VS_ROOT / "fabricops"),
):
    if p not in sys.path:
        sys.path.insert(0, p)

import fabric_qualification  # noqa: E402
from agentic_net_loop import (  # noqa: E402
    ActuatorResult,
    AgenticNetLoop,
    IncidentType,
    IndependentObservation,
    NetworkIncident,
)
from build_vertical_dashboard import build_vertical_dashboard  # noqa: E402
from dynamic_router import CoherentPod, FabricProfile, FabricStatus, PodRole  # noqa: E402
from fabric_qualification import (  # noqa: E402
    make_reference_fabric_profile,
    require_qualified_fabric,
    validate_claim,
    validate_profile,
)
from hotswap_controller import size_hotswap_pool  # noqa: E402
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

    def test_13_f4_refuses_future_dated_provenance_default_utc_today(self) -> None:
        """Regression 13-F4: provenance as_of in the future (2999-01-01) must be refused."""
        future_prof = make_reference_fabric_profile("future-probe", as_of="2999-01-01")

        errors = validate_profile(future_prof)
        self.assertTrue(errors, "validate_profile must refuse future-dated provenance")
        self.assertTrue(any("reference date" in e for e in errors), f"unexpected errors: {errors}")

        with self.assertRaises(ValueError):
            require_qualified_fabric(future_prof, accelerators=128)

        # Downstream product gates must also refuse future-dated provenance.
        with self.assertRaises(ValueError):
            size_hotswap_pool(
                coherent_nodes=16,
                gpus_per_node=8,
                target_availability_nines=3.5,
                failure_domains=4,
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                raw_price_per_gpu_hr=3.19,
                fabric_profile=future_prof,
            )

        future_pod = CoherentPod(
            pod_id="pod-future",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=FabricProfile(
                profile_doc=future_prof,
                is_single_coherent_site=True,
                sites=1,
            ),
        )
        self.assertEqual(future_pod.effective_fabric_status(), FabricStatus.REFUSED)

        loop = AgenticNetLoop(
            actuator=lambda act: ActuatorResult(ok=True, detail="ok"),
            rollback_actuator=lambda act: ActuatorResult(ok=True, detail="rb"),
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.90,
                post_p99_latency_us=15.0,
                packet_drop_rate=0.0,
            ),
        )
        with self.assertRaises(ValueError):
            loop.handle_incident(
                NetworkIncident(
                    incident_id="inc-future-date",
                    incident_type=IncidentType.ROCE_PFC_STORM.value,
                    cluster_id="coherent-roce-pod-01",
                    single_coherent_fabric=True,
                    scale_out_fabric="roce_v2_dcqcn",
                    telemetry_quality="HEALTHY",
                    baseline_goodput_ratio=0.90,
                    observed_goodput_ratio=0.60,
                    baseline_p99_latency_us=15.0,
                    observed_p99_latency_us=100.0,
                    fabric_profile=future_prof,
                    sites=1,
                )
            )

    def test_13_f4_reference_date_boundary_and_strict_iso(self) -> None:
        """Regression 13-F4: reference_date boundary, MODULE override, and strict YYYY-MM-DD."""
        on_day = make_reference_fabric_profile("boundary-on-day", as_of="2026-12-10")
        next_day = make_reference_fabric_profile("boundary-next-day", as_of="2026-12-11")

        # Exact boundary accepted; +1 day refused (both str and date reference_date).
        self.assertEqual(validate_profile(on_day, reference_date="2026-12-10"), [])
        self.assertEqual(validate_profile(on_day, reference_date=dt.date(2026, 12, 10)), [])
        require_qualified_fabric(on_day, accelerators=64, reference_date="2026-12-10")

        self.assertTrue(validate_profile(next_day, reference_date="2026-12-10"))
        with self.assertRaises(ValueError):
            require_qualified_fabric(next_day, accelerators=64, reference_date=dt.date(2026, 12, 10))

        # Inline claim with future-dated profile refused.
        claim_doc = {
            "schema": "fabric-qualification/v1",
            "kind": "claim",
            "accelerators": 64,
            "useful_capacity": {"value": 64.0, "unit": "accelerators"},
            "fabric": next_day,
            "sites": 1,
            "single_fabric": True,
        }
        self.assertTrue(validate_claim(claim_doc, reference_date="2026-12-10"))

        # Module-level REFERENCE_DATE override (matching usable-compute#11).
        prev_ref = fabric_qualification.REFERENCE_DATE
        try:
            fabric_qualification.REFERENCE_DATE = dt.date(2026, 12, 10)
            self.assertEqual(validate_profile(on_day), [])
            self.assertTrue(validate_profile(next_day))
        finally:
            fabric_qualification.REFERENCE_DATE = prev_ref

        # Non-strict ISO formats (accepted by Python 3.11+ date.fromisoformat) must be refused.
        for bad_date in ("20261210", "2026-W50-1", "2026-12-10T00:00:00"):
            with self.subTest(bad_date=bad_date):
                bad_prof = make_reference_fabric_profile("bad-iso", as_of=bad_date)
                self.assertTrue(validate_profile(bad_prof, reference_date="2026-12-12"))

        # Invalid reference_date fails closed.
        with self.assertRaises(ValueError):
            validate_profile(on_day, reference_date="20261210")


if __name__ == "__main__":
    unittest.main()
