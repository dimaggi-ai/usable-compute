"""Unit tests for DIMAGGI Dispatch (Dynamic KV-Cache & Fabric-Aware Load Balancer)."""

from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

_THIS_DIR = Path(__file__).resolve().parent
_VS_ROOT = _THIS_DIR.parent
for p in (str(_THIS_DIR), str(_VS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from dynamic_router import (  # noqa: E402
    CircuitBreaker,
    CircuitState,
    CoherentPod,
    DynamicLoadBalancer,
    EVIDENCE_CLASS,
    FabricProfile,
    FabricStatus,
    InferenceRequest,
    NoEligiblePodError,
    PodRole,
    RoutingValidationError,
    simulate_workload_vs_round_robin,
)
from fabric_qualification import make_reference_fabric_profile  # noqa: E402


def _valid_fp() -> FabricProfile:
    return FabricProfile(
        profile_doc=make_reference_fabric_profile("test-dispatch-ndr"),
        is_single_coherent_site=True,
        sites=1,
    )


class TestDimaggiDispatch(unittest.TestCase):
    """Comprehensive unittest suite for DIMAGGI Dispatch."""

    def test_b2_refuses_id_only_undated_and_multisite_pods_by_default(self) -> None:
        """Regression B2: ID-only pod (no fabric_profile) is refused by default."""
        id_only_pod = CoherentPod(pod_id="unspecified-id-only")
        self.assertEqual(id_only_pod.effective_fabric_status(), FabricStatus.REFUSED)
        self.assertEqual(id_only_pod.useful_accelerator_capacity(), 0.0)

        # Even if caller passes fabric_status=QUALIFIED without a fabric_profile, must refuse!
        claimed_qualified_no_profile = CoherentPod(
            pod_id="no-profile-pod",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
        )
        self.assertEqual(claimed_qualified_no_profile.effective_fabric_status(), FabricStatus.REFUSED)
        self.assertEqual(claimed_qualified_no_profile.useful_accelerator_capacity(), 0.0)

        # Undated provenance must be refused
        undated_doc = make_reference_fabric_profile("undated-pod")
        undated_doc["provenance"]["scale_out.bandwidth_gbps_per_accelerator"]["as_of"] = ""
        undated_pod = CoherentPod(
            pod_id="pod-undated",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=FabricProfile(profile_doc=undated_doc, is_single_coherent_site=True, sites=1),
        )
        self.assertEqual(undated_pod.effective_fabric_status(), FabricStatus.REFUSED)

        lb = DynamicLoadBalancer([id_only_pod, claimed_qualified_no_profile, undated_pod])
        with self.assertRaises(NoEligiblePodError) as ctx:
            lb.route(InferenceRequest(request_id="req-id-only", prefix_hash="p", stage=PodRole.UNIFIED))
        self.assertEqual(ctx.exception.rejected_pods["unspecified-id-only"], "missing_fabric_qualification_v1")
        self.assertEqual(ctx.exception.rejected_pods["no-profile-pod"], "missing_fabric_qualification_v1")
        self.assertEqual(ctx.exception.rejected_pods["pod-undated"], "invalid_fabric_qualification_v1")

    def test_kv_prefix_hit_routing(self) -> None:
        """Router prefers a qualified pod with a warm KV-cache prefix hit."""
        cold_pod = CoherentPod(
            pod_id="pod-prefill-cold",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            kv_prefix_hashes={"other-prefix"},
            queue_depth=2,
            rdma_congestion_ratio=0.05,
            fabric_profile=_valid_fp(),
        )
        warm_pod = CoherentPod(
            pod_id="pod-prefill-warm",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            kv_prefix_hashes={"tenant-finance-prompt-v2"},
            queue_depth=6,
            rdma_congestion_ratio=0.10,
            fabric_profile=_valid_fp(),
        )
        lb = DynamicLoadBalancer([cold_pod, warm_pod])
        req = InferenceRequest(
            request_id="req-kv-1",
            prefix_hash="tenant-finance-prompt-v2",
            stage=PodRole.PREFILL,
        )
        decision = lb.route(req)
        self.assertEqual(decision.selected_pod_id, "pod-prefill-warm")
        self.assertTrue(decision.kv_cache_hit)
        self.assertTrue(decision.role_exact_match)
        self.assertEqual(decision.evidence_class, EVIDENCE_CLASS)

    def test_pd_disaggregation_routing(self) -> None:
        """Prefill routes to prefill pods, decode to decode pods, rejecting strict mismatches."""
        prefill_pod = CoherentPod(
            pod_id="pod-p1",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            queue_depth=4,
            rdma_congestion_ratio=0.10,
            fabric_profile=_valid_fp(),
        )
        decode_pod = CoherentPod(
            pod_id="pod-d1",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            queue_depth=4,
            rdma_congestion_ratio=0.10,
            fabric_profile=_valid_fp(),
        )
        unified_pod = CoherentPod(
            pod_id="pod-u1",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            queue_depth=4,
            rdma_congestion_ratio=0.10,
            fabric_profile=_valid_fp(),
        )
        lb = DynamicLoadBalancer([prefill_pod, decode_pod, unified_pod])

        prefill_dec = lb.route(
            InferenceRequest(request_id="r-p", prefix_hash="p", stage=PodRole.PREFILL)
        )
        self.assertEqual(prefill_dec.selected_pod_id, "pod-p1")
        self.assertTrue(prefill_dec.role_exact_match)
        self.assertIn("pod-d1", prefill_dec.rejected_pods)
        self.assertIn("role_mismatch", prefill_dec.rejected_pods["pod-d1"])

        decode_dec = lb.route(
            InferenceRequest(request_id="r-d", prefix_hash="d", stage=PodRole.DECODE)
        )
        self.assertEqual(decode_dec.selected_pod_id, "pod-d1")
        self.assertTrue(decode_dec.role_exact_match)
        self.assertIn("pod-p1", decode_dec.rejected_pods)
        self.assertIn("role_mismatch", decode_dec.rejected_pods["pod-p1"])

    def test_automatic_exclusion_of_refused_and_degraded_pods(self) -> None:
        """REFUSED, multi-site, and DEGRADED pods are excluded by default."""
        refused_pod = CoherentPod(
            pod_id="pod-refused",
            fabric_status=FabricStatus.REFUSED,
            role=PodRole.UNIFIED,
            kv_prefix_hashes={"hot-prefix"},
            fabric_profile=_valid_fp(),
        )
        multisite_pod = CoherentPod(
            pod_id="pod-multisite",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            kv_prefix_hashes={"hot-prefix"},
            fabric_profile=FabricProfile(
                profile_doc=make_reference_fabric_profile("ms"),
                is_single_coherent_site=False,
                sites=2,
            ),
        )
        degraded_pod = CoherentPod(
            pod_id="pod-degraded",
            fabric_status=FabricStatus.DEGRADED,
            role=PodRole.UNIFIED,
            kv_prefix_hashes={"hot-prefix"},
            fabric_profile=_valid_fp(),
        )
        lb = DynamicLoadBalancer([refused_pod, multisite_pod, degraded_pod])

        self.assertEqual(multisite_pod.useful_accelerator_capacity(), 0.0)
        self.assertEqual(refused_pod.useful_accelerator_capacity(), 0.0)

        with self.assertRaises(NoEligiblePodError) as ctx:
            lb.route(
                InferenceRequest(
                    request_id="req-strict",
                    prefix_hash="hot-prefix",
                    stage=PodRole.UNIFIED,
                    allow_degraded_fabric=False,
                )
            )
        self.assertEqual(ctx.exception.rejected_pods["pod-refused"], "fabric_refused")
        self.assertEqual(ctx.exception.rejected_pods["pod-multisite"], "multi_site_fabric_refused")
        self.assertEqual(ctx.exception.rejected_pods["pod-degraded"], "fabric_degraded_not_allowed")

        dec = lb.route(
            InferenceRequest(
                request_id="req-degraded-ok",
                prefix_hash="hot-prefix",
                stage=PodRole.UNIFIED,
                allow_degraded_fabric=True,
            )
        )
        self.assertEqual(dec.selected_pod_id, "pod-degraded")
        self.assertEqual(dec.fabric_status, FabricStatus.DEGRADED)
        self.assertIn("pod-refused", dec.rejected_pods)
        self.assertIn("pod-multisite", dec.rejected_pods)

    def test_circuit_breaker_trip_and_recovery(self) -> None:
        """Repeated SLO timeouts trip OPEN; pod is bypassed until recovery succeeds."""
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout_s=20.0)
        primary = CoherentPod(
            pod_id="pod-primary",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            kv_prefix_hashes={"shared-prefix"},
            circuit_breaker=cb,
            fabric_profile=_valid_fp(),
        )
        backup = CoherentPod(
            pod_id="pod-backup",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            kv_prefix_hashes=set(),
            fabric_profile=_valid_fp(),
        )
        lb = DynamicLoadBalancer([primary, backup])

        self.assertEqual(
            lb.record_outcome("pod-primary", observed_ttft_ms=250.0, slo_ttft_ms=100.0, now_s=5.0),
            CircuitState.CLOSED,
        )
        self.assertEqual(
            lb.record_outcome("pod-primary", observed_ttft_ms=260.0, slo_ttft_ms=100.0, now_s=10.0),
            CircuitState.OPEN,
        )
        self.assertEqual(cb.trip_count, 1)

        dec_open = lb.route(
            InferenceRequest(
                request_id="req-bypass",
                prefix_hash="shared-prefix",
                stage=PodRole.PREFILL,
                timestamp_s=15.0,
            )
        )
        self.assertEqual(dec_open.selected_pod_id, "pod-backup")
        self.assertEqual(dec_open.rejected_pods["pod-primary"], "circuit_breaker_open")

        self.assertEqual(cb.state_at(31.0), CircuitState.HALF_OPEN)
        dec_half = lb.route(
            InferenceRequest(
                request_id="req-probe",
                prefix_hash="shared-prefix",
                stage=PodRole.PREFILL,
                timestamp_s=31.0,
            )
        )
        self.assertEqual(dec_half.selected_pod_id, "pod-primary")

        state_after = lb.record_outcome(
            "pod-primary", observed_ttft_ms=40.0, slo_ttft_ms=100.0, now_s=32.0
        )
        self.assertEqual(state_after, CircuitState.CLOSED)

    def test_non_finite_and_negative_input_refusal(self) -> None:
        """NaN, Inf, -Inf, and negative numeric values are rejected fail-closed."""
        for bad_val in (math.nan, math.inf, -math.inf, -0.1):
            with self.assertRaises(RoutingValidationError):
                CoherentPod(
                    pod_id="pod-bad-rdma",
                    fabric_status=FabricStatus.QUALIFIED,
                    role=PodRole.UNIFIED,
                    rdma_congestion_ratio=bad_val,
                    fabric_profile=_valid_fp(),
                )
            with self.assertRaises(RoutingValidationError):
                InferenceRequest(
                    request_id="req-bad-slo",
                    prefix_hash="x",
                    slo_ttft_ms=bad_val,
                )
            bad_doc = make_reference_fabric_profile("bad-bw")
            bad_doc["scale_out"]["bandwidth_gbps_per_accelerator"] = bad_val
            with self.assertRaises(RoutingValidationError):
                FabricProfile(profile_doc=bad_doc, is_single_coherent_site=True)

        with self.assertRaises(RoutingValidationError):
            CoherentPod(
                pod_id="pod-neg-q",
                fabric_status=FabricStatus.QUALIFIED,
                role=PodRole.UNIFIED,
                queue_depth=-1,
                fabric_profile=_valid_fp(),
            )

        pod = CoherentPod(
            pod_id="pod-ok",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_valid_fp(),
        )
        lb = DynamicLoadBalancer([pod])
        with self.assertRaises(RoutingValidationError):
            lb.record_outcome("pod-ok", observed_ttft_ms=math.nan, slo_ttft_ms=100.0, now_s=1.0)

    def test_rdma_congestion_and_queue_depth_avoidance(self) -> None:
        """Among equal-role, equal-cache pods, router avoids congested RDMA links."""
        congested = CoherentPod(
            pod_id="pod-congested",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            queue_depth=28,
            rdma_congestion_ratio=0.75,
            fabric_profile=_valid_fp(),
        )
        clean = CoherentPod(
            pod_id="pod-clean",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            queue_depth=3,
            rdma_congestion_ratio=0.05,
            fabric_profile=_valid_fp(),
        )
        lb = DynamicLoadBalancer([congested, clean])
        dec = lb.route(
            InferenceRequest(request_id="req-clean", prefix_hash="cold", stage=PodRole.DECODE)
        )
        self.assertEqual(dec.selected_pod_id, "pod-clean")

    def test_deterministic_benchmark_beats_naive_round_robin(self) -> None:
        """DIMAGGI Dispatch deterministically beats naive round-robin on KV hit rate and p99 TTFT."""
        run1 = simulate_workload_vs_round_robin(num_requests=200, seed=42)
        run2 = simulate_workload_vs_round_robin(num_requests=200, seed=42)

        self.assertEqual(run1, run2)
        self.assertEqual(run1["evidence_class"], "SIMULATED")

        self.assertGreater(
            run1["dispatch"]["kv_cache_hit_rate"],
            run1["round_robin"]["kv_cache_hit_rate"],
        )
        self.assertLess(
            run1["dispatch"]["p99_ttft_ms"],
            run1["round_robin"]["p99_ttft_ms"],
        )
        self.assertGreaterEqual(
            run1["dispatch"]["slo_pass_rate"],
            run1["round_robin"]["slo_pass_rate"],
        )
        self.assertGreater(run1["deltas"]["goodput_delta_pct"], 0.0)
        self.assertEqual(run1["dispatch"]["refused_pod_routes"], 0)
        self.assertGreater(run1["round_robin"]["refused_pod_routes"], 0)


if __name__ == "__main__":
    unittest.main()
