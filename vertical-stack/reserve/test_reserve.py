"""Unit tests for DIMAGGI Reserve (Hot-Swap & Redundancy Controller)."""

from __future__ import annotations

import json
import math
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

_THIS_DIR = Path(__file__).resolve().parent
_VS_ROOT = _THIS_DIR.parent
for p in (str(_THIS_DIR), str(_VS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from fabric_qualification import make_reference_fabric_profile  # noqa: E402
from hotswap_controller import (  # noqa: E402
    FABRIC_ASSUMPTIONS_DATE,
    HotSwapState,
    HotSwapStateMachine,
    _reserve_costs,
    size_hotswap_pool,
    verify_receipt_chain,
)


def _ndr_profile() -> dict:
    return make_reference_fabric_profile("reserve-ndr-400g", scale_out_technology="infiniband_ndr", scale_out_bw_gbps=400.0)


def _xdr_profile() -> dict:
    return make_reference_fabric_profile("reserve-xdr-800g", scale_out_technology="infiniband_xdr", scale_out_bw_gbps=800.0)


def _roce_profile() -> dict:
    return make_reference_fabric_profile("reserve-roce-400g", scale_out_technology="roce_v2_dcqcn", scale_out_bw_gbps=400.0)


class TestDimaggiReserve(unittest.TestCase):
    def test_costs_are_monotone_across_display_precision_boundaries(self) -> None:
        # One active node, one spare. Overhead equals the base unit cost.
        for pivot in (1e-6, 2e-6, 1.0):
            prices = (math.nextafter(pivot, 0.0), pivot, math.nextafter(pivot, math.inf))
            costs = [_reserve_costs(price, 0.75, 1, 1) for price in prices]
            with self.subTest(pivot=pivot):
                for component in zip(*costs):
                    self.assertEqual(list(component), sorted(component))
                for price, result in zip(prices, costs):
                    unit = price / 0.75
                    self.assertEqual(result, (price, unit, 2 * unit, unit))

    def test_cost_range_refusal_and_recovery(self) -> None:
        inputs = dict(
            coherent_nodes=8, gpus_per_node=8, target_availability_nines=4,
            failure_domains=4, single_coherent_fabric=True,
            scale_out_fabric="infiniband_ndr", fabric_profile=_ndr_profile(),
        )
        # Eight nodes with three spares. Prices are per useful GPU-hour.
        for price in (sys.float_info.max, 1.5e308, math.ulp(0.0)):
            with self.subTest(price=price), self.assertRaisesRegex(ValueError, "raw_price_per_gpu_hr"):
                size_hotswap_pool(**inputs, raw_price_per_gpu_hr=price)
        # Here the overhead is the smallest component. It crosses one
        # microdollar at a different raw price from the one-spare example.
        boundary = 1e-6 * 0.94 * 8 / 3
        for price in (1e308, 1.2e308, 1e-310, 1e-8, 3.5,
                      math.nextafter(boundary, 0.0), boundary, math.nextafter(boundary, math.inf)):
            with self.subTest(price=price):
                plan = size_hotswap_pool(**inputs, raw_price_per_gpu_hr=price)
                self.assertEqual(plan["total_raw_gpus"], 88)
                self.assertEqual(plan["qualification_status"], "SIMULATED")
                self.assertEqual(plan["raw_price_per_gpu_hr"], price)
                json.dumps(plan, allow_nan=False)
                for key, factor in (("effective_cost_per_useful_gpu_hr_without_reserve", 1),
                                    ("effective_cost_per_useful_gpu_hr_with_reserve", 11/8),
                                    ("reserve_overhead_per_useful_gpu_hr", 3/8)):
                    expected = price / 0.94 * factor
                    self.assertGreater(plan[key], 0)
                    self.assertTrue(math.isclose(plan[key], expected, rel_tol=1e-12))

    def test_normal_hotswap_cutover_reaches_complete(self) -> None:
        sm = HotSwapStateMachine(cluster_id="cluster-ib-01")
        result = sm.execute_cutover(
            faulty_node_id="gpu-node-07",
            spare_node_id="spare-node-01",
            single_coherent_fabric=True,
            scale_out_fabric="infiniband_ndr",
            spare_fabric_healthy=True,
            spare_rail_link_gbps=400.0,
            checkpoint_drain_ok=True,
            post_cutover_goodput_ratio=0.93,
            min_goodput_threshold=0.88,
            fabric_profile=_ndr_profile(),
        )

        self.assertTrue(result.succeeded)
        self.assertFalse(result.rolled_back)
        self.assertIsNone(result.rollback_reason)
        self.assertEqual(result.final_state, HotSwapState.COMPLETE)
        self.assertEqual(result.qualification_status, "SIMULATED")
        self.assertEqual(result.fabric_assumptions_date, FABRIC_ASSUMPTIONS_DATE)
        self.assertTrue(result.chain_valid)

        visited = [r.to_state for r in result.receipts]
        self.assertEqual(
            visited,
            [
                "DETECT",
                "VERIFY_SPARE_FABRIC",
                "CORDON_FAULTY",
                "CHECKPOINT_DRAIN",
                "PROMOTE_SPARE",
                "VERIFY_GOODPUT",
                "COMPLETE",
            ],
        )

    def test_automatic_rollback_on_degraded_spare_fabric(self) -> None:
        sm = HotSwapStateMachine(cluster_id="cluster-ib-02")
        result = sm.execute_cutover(
            faulty_node_id="gpu-node-03",
            spare_node_id="spare-node-02",
            single_coherent_fabric=True,
            scale_out_fabric="infiniband_ndr",
            spare_fabric_healthy=False,
            spare_rail_link_gbps=200.0,
            checkpoint_drain_ok=True,
            post_cutover_goodput_ratio=0.94,
            min_goodput_threshold=0.85,
            fabric_profile=_ndr_profile(),
        )

        self.assertFalse(result.succeeded)
        self.assertTrue(result.rolled_back)
        self.assertEqual(result.final_state, HotSwapState.ROLLBACK)
        self.assertIn("failed fabric/rail verification", result.rollback_reason or "")
        self.assertTrue(result.chain_valid)

        visited = [r.to_state for r in result.receipts]
        self.assertEqual(visited, ["DETECT", "VERIFY_SPARE_FABRIC", "ROLLBACK"])
        self.assertNotIn("CORDON_FAULTY", visited)
        self.assertNotIn("PROMOTE_SPARE", visited)

    def test_automatic_rollback_on_low_post_cutover_goodput(self) -> None:
        sm = HotSwapStateMachine(cluster_id="cluster-roce-01")
        result = sm.execute_cutover(
            faulty_node_id="gpu-node-11",
            spare_node_id="spare-node-04",
            single_coherent_fabric=True,
            scale_out_fabric="roce_v2_dcqcn",
            spare_fabric_healthy=True,
            spare_rail_link_gbps=400.0,
            checkpoint_drain_ok=True,
            post_cutover_goodput_ratio=0.71,
            min_goodput_threshold=0.85,
            fabric_profile=_roce_profile(),
        )

        self.assertFalse(result.succeeded)
        self.assertTrue(result.rolled_back)
        self.assertEqual(result.final_state, HotSwapState.ROLLBACK)
        self.assertIn("below threshold", result.rollback_reason or "")
        self.assertTrue(result.chain_valid)
        self.assertEqual(
            [r.to_state for r in result.receipts],
            [
                "DETECT",
                "VERIFY_SPARE_FABRIC",
                "CORDON_FAULTY",
                "CHECKPOINT_DRAIN",
                "PROMOTE_SPARE",
                "VERIFY_GOODPUT",
                "ROLLBACK",
            ],
        )

    def test_b2_refuses_id_only_missing_undated_and_multisite_fabric(self) -> None:
        # Regression B2: missing fabric_profile (ID-only / boolean-only) must be refused
        with self.assertRaises(ValueError):
            size_hotswap_pool(
                coherent_nodes=16,
                gpus_per_node=8,
                target_availability_nines=3.5,
                failure_domains=4,
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                raw_price_per_gpu_hr=3.20,
            )

        sm = HotSwapStateMachine(cluster_id="id-only-cluster")
        with self.assertRaises(ValueError):
            sm.execute_cutover(
                faulty_node_id="n1",
                spare_node_id="s1",
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                spare_fabric_healthy=True,
                spare_rail_link_gbps=400.0,
                checkpoint_drain_ok=True,
                post_cutover_goodput_ratio=0.92,
            )

        # Undated provenance must be refused
        undated = _ndr_profile()
        undated["provenance"]["scale_out.oversubscription"]["as_of"] = ""
        with self.assertRaises(ValueError):
            size_hotswap_pool(
                coherent_nodes=16,
                gpus_per_node=8,
                target_availability_nines=3.5,
                failure_domains=4,
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                raw_price_per_gpu_hr=3.20,
                fabric_profile=undated,
            )

        # Multi-site refusal (sites > 1 or single_coherent_fabric=False)
        with self.assertRaises(ValueError):
            size_hotswap_pool(
                coherent_nodes=32,
                gpus_per_node=8,
                target_availability_nines=4.0,
                failure_domains=4,
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                raw_price_per_gpu_hr=3.20,
                fabric_profile=_ndr_profile(),
                sites=2,
            )
        with self.assertRaises(ValueError):
            size_hotswap_pool(
                coherent_nodes=32,
                gpus_per_node=8,
                target_availability_nines=4.0,
                failure_domains=4,
                single_coherent_fabric=False,
                scale_out_fabric="infiniband_ndr",
                raw_price_per_gpu_hr=3.20,
                fabric_profile=_ndr_profile(),
            )

        # Unqualified fabrics refusal
        for bad_fabric in ("ethernet_tcp_only", "none", "", "wan_vpn"):
            with self.subTest(fabric=bad_fabric):
                with self.assertRaises(ValueError):
                    size_hotswap_pool(
                        coherent_nodes=32,
                        gpus_per_node=8,
                        target_availability_nines=3.5,
                        failure_domains=4,
                        single_coherent_fabric=True,
                        scale_out_fabric=bad_fabric,
                        raw_price_per_gpu_hr=3.20,
                        fabric_profile=_ndr_profile(),
                    )

    def test_refuses_non_finite_and_negative_inputs(self) -> None:
        for bad_val in (math.nan, math.inf, -math.inf, -1.0, 0.0):
            with self.subTest(raw_price=bad_val):
                with self.assertRaises(ValueError):
                    size_hotswap_pool(
                        coherent_nodes=16,
                        gpus_per_node=8,
                        target_availability_nines=3.5,
                        failure_domains=4,
                        single_coherent_fabric=True,
                        scale_out_fabric="infiniband_ndr",
                        raw_price_per_gpu_hr=bad_val,
                        fabric_profile=_ndr_profile(),
                    )

        for bad_nines in (math.nan, math.inf, -3.0, 0.0):
            with self.subTest(nines=bad_nines):
                with self.assertRaises(ValueError):
                    size_hotswap_pool(
                        coherent_nodes=16,
                        gpus_per_node=8,
                        target_availability_nines=bad_nines,
                        failure_domains=4,
                        single_coherent_fabric=True,
                        scale_out_fabric="infiniband_ndr",
                        raw_price_per_gpu_hr=2.50,
                        fabric_profile=_ndr_profile(),
                    )

        sm = HotSwapStateMachine()
        with self.assertRaises(ValueError):
            sm.execute_cutover(
                faulty_node_id="n1",
                spare_node_id="s1",
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                spare_fabric_healthy=True,
                spare_rail_link_gbps=math.nan,
                checkpoint_drain_ok=True,
                post_cutover_goodput_ratio=0.90,
                fabric_profile=_ndr_profile(),
            )

    def test_pool_ceiling_includes_spares_and_recovers_at_equality(self) -> None:
        def plan(limit):
            return size_hotswap_pool(
                8, 8, 4, 4, True, "infiniband_ndr", 1.0,
                fabric_profile=make_reference_fabric_profile(max_accelerators=limit),
            )

        for limit in (63, 64, 87, 87.0):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "max_accelerators_per_fabric"):
                plan(limit)
        for limit in (88, 89):
            result = plan(limit)
            self.assertEqual(result["raw_active_gpus"], 64)
            self.assertEqual(result["raw_spare_gpus"], 24)
            self.assertEqual(result["total_raw_gpus"], 88)
            self.assertEqual(result["useful_cluster_gpus"], 60.16)

    def test_pool_refuses_unrepresentable_counts_prices_and_costs(self) -> None:
        valid = dict(
            coherent_nodes=8, gpus_per_node=8, target_availability_nines=4,
            failure_domains=4, single_coherent_fabric=True, scale_out_fabric="infiniband_ndr",
            raw_price_per_gpu_hr=1.0, fabric_profile=_ndr_profile(),
        )
        for field in ("coherent_nodes", "gpus_per_node",
                      "target_availability_nines", "raw_price_per_gpu_hr"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                size_hotswap_pool(**{**valid, field: 10**400})
        # A regression must fail without trying to materialize an enormous domain map.
        def bounded_range(*args):
            self.assertLessEqual(max(args), 1_000_000)
            return range(*args)
        with patch("hotswap_controller.range", bounded_range, create=True), self.assertRaises(ValueError):
            size_hotswap_pool(**{**valid, "failure_domains": 10**400})
        with self.assertRaises(ValueError):
            size_hotswap_pool(**{**valid, "raw_price_per_gpu_hr": sys.float_info.max})
        with self.assertRaises(ValueError):
            size_hotswap_pool(**{**valid, "fabric_profile":
                make_reference_fabric_profile(max_accelerators=10**400)})
        json.dumps(size_hotswap_pool(**valid), allow_nan=False)

    def test_large_pool_has_finite_minimal_spare_solution(self) -> None:
        # Independent recurrence from zero failures, still representable at this size.
        plan = size_hotswap_pool(
            16000, 1, 4, 4, True, "infiniband_ndr", 1.0, fabric_profile=_ndr_profile(),
        )
        def coverage(k):
            n = 16000 + k
            mass = 0.985**n
            total = mass
            for i in range(1, k + 1):
                mass *= (n - i + 1) * 0.015 / (i * 0.985)
                total += mass
            return total
        k = plan["spare_nodes"]
        self.assertLess(coverage(k - 1), 0.9999)
        self.assertGreaterEqual(coverage(k), 0.9999)
        self.assertAlmostEqual(plan["achieved_availability_simulated"], coverage(k), places=7)
        json.dumps(plan, allow_nan=False)

    def test_failure_domain_spread_and_reserve_economics(self) -> None:
        with self.assertRaises(ValueError):
            size_hotswap_pool(
                coherent_nodes=64,
                gpus_per_node=8,
                target_availability_nines=4.0,
                failure_domains=1,
                single_coherent_fabric=True,
                scale_out_fabric="infiniband_ndr",
                raw_price_per_gpu_hr=3.50,
                fabric_profile=_ndr_profile(),
            )

        plan = size_hotswap_pool(
            coherent_nodes=64,
            gpus_per_node=8,
            target_availability_nines=4.0,
            failure_domains=4,
            single_coherent_fabric=True,
            scale_out_fabric="infiniband_ndr",
            raw_price_per_gpu_hr=3.50,
            fabric_profile=_ndr_profile(),
        )

        self.assertEqual(plan["qualification_status"], "SIMULATED")
        self.assertEqual(plan["ettr_projection"]["qualification"], "SIMULATED")
        self.assertGreater(plan["ettr_projection"]["projected_ettr_reduction_pct"], 80.0)
        self.assertTrue(plan["domain_spread_compliant"])
        self.assertGreaterEqual(plan["spare_nodes"], 2)
        self.assertGreaterEqual(plan["distinct_domains_used"], 2)
        self.assertLess(plan["max_spares_per_domain"], plan["spare_nodes"])
        self.assertEqual(sum(plan["spare_placement_by_domain"].values()), plan["spare_nodes"])

        expected_without = 3.50 / 0.94
        expected_with = ((64 + plan["spare_nodes"]) * 8 * 3.50) / (64 * 8 * 0.94)
        self.assertAlmostEqual(
            plan["reserve_overhead_per_useful_gpu_hr"],
            expected_with - expected_without,
            places=5,
        )

    def test_hash_chain_verification_detects_tampering(self) -> None:
        sm = HotSwapStateMachine(cluster_id="cluster-chain-01")
        result = sm.execute_cutover(
            faulty_node_id="gpu-node-01",
            spare_node_id="spare-node-09",
            single_coherent_fabric=True,
            scale_out_fabric="infiniband_xdr",
            spare_fabric_healthy=True,
            spare_rail_link_gbps=800.0,
            checkpoint_drain_ok=True,
            post_cutover_goodput_ratio=0.95,
            min_goodput_threshold=0.90,
            fabric_profile=_xdr_profile(),
        )
        self.assertTrue(verify_receipt_chain(result.receipts))

        tampered = list(result.receipts)
        tampered[1] = replace(tampered[1], details_json='{"tampered":true}')
        self.assertFalse(verify_receipt_chain(tampered))

        broken_link = list(result.receipts)
        broken_link[2] = replace(broken_link[2], prev_hash="f" * 64)
        self.assertFalse(verify_receipt_chain(broken_link))

        self.assertFalse(verify_receipt_chain([]))


if __name__ == "__main__":
    unittest.main()
