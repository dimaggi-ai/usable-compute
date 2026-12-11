"""Unit tests for DIMAGGI FabricOps (Agentic Networking Control Plane)."""

from __future__ import annotations

import math
import sys
import unittest
from dataclasses import replace
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_VS_ROOT = _THIS_DIR.parent
for p in (str(_THIS_DIR), str(_VS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from fabric_qualification import make_reference_fabric_profile  # noqa: E402
from agentic_net_loop import (  # noqa: E402
    FABRIC_ASSUMPTIONS_DATE,
    ActuatorResult,
    AgenticNetLoop,
    CircuitBreaker,
    CircuitState,
    IncidentType,
    IndependentObservation,
    NetworkIncident,
    ProposedAction,
    verify_audit_chain,
)


def _make_roce_incident(
    incident_id: str = "inc-roce-001",
    *,
    telemetry_quality: str = "HEALTHY",
    incident_type: str = IncidentType.ROCE_PFC_STORM.value,
    single_coherent_fabric: bool = True,
    scale_out_fabric: str = "roce_v2_dcqcn",
    baseline_goodput_ratio: float = 0.90,
    observed_goodput_ratio: float = 0.60,
    baseline_p99_latency_us: float = 15.0,
    observed_p99_latency_us: float = 100.0,
    requested_action_override: ProposedAction | None = None,
    fabric_profile: dict | None = None,
    include_default_profile: bool = True,
    sites: int = 1,
) -> NetworkIncident:
    prof = (
        fabric_profile
        if fabric_profile is not None
        else (
            make_reference_fabric_profile("fabricops-roce-400g", scale_out_technology=scale_out_fabric)
            if include_default_profile
            else None
        )
    )
    return NetworkIncident(
        incident_id=incident_id,
        incident_type=incident_type,
        cluster_id="coherent-roce-pod-01",
        single_coherent_fabric=single_coherent_fabric,
        scale_out_fabric=scale_out_fabric,
        telemetry_quality=telemetry_quality,
        baseline_goodput_ratio=baseline_goodput_ratio,
        observed_goodput_ratio=observed_goodput_ratio,
        baseline_p99_latency_us=baseline_p99_latency_us,
        observed_p99_latency_us=observed_p99_latency_us,
        requested_action_override=requested_action_override,
        fabric_profile=prof,
        sites=sites,
    )


class TestDimaggiFabricOps(unittest.TestCase):
    def test_roce_congestion_remediation_and_independent_verification(self) -> None:
        executed: list[str] = []
        rolled_back: list[str] = []

        loop = AgenticNetLoop(
            actuator=lambda act: (
                executed.append(act.action_name),
                ActuatorResult(ok=True, detail="DCQCN ECN profile updated"),
            )[1],
            rollback_actuator=lambda act: (
                rolled_back.append(act.rollback_action or ""),
                ActuatorResult(ok=True, detail="Rolled back"),
            )[1],
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.88,
                post_p99_latency_us=20.0,
                packet_drop_rate=0.0001,
            ),
        )

        outcome = loop.handle_incident(_make_roce_incident("inc-roce-ok"))

        self.assertEqual(outcome.status, "RECONCILED")
        self.assertEqual(outcome.qualification_status, "SIMULATED")
        self.assertEqual(outcome.fabric_assumptions_date, FABRIC_ASSUMPTIONS_DATE)
        self.assertFalse(outcome.deduplicated)
        self.assertFalse(outcome.rolled_back)
        self.assertFalse(outcome.escalated_to_human)
        self.assertTrue(outcome.policy_allowed)
        self.assertEqual(outcome.executed_attempts, 1)
        self.assertEqual(executed, ["tune_roce_ecn_dcqcn"])
        self.assertEqual(rolled_back, [])
        self.assertTrue(verify_audit_chain(loop.receipts))

        phases = [r.phase for r in loop.receipts]
        self.assertEqual(
            phases,
            [
                "OBSERVE",
                "PROPOSE",
                "VALIDATE",
                "EXECUTE",
                "INDEPENDENT_EFFECT_OBSERVE",
                "RECONCILE_OR_ROLLBACK",
                "MEASURE_VS_BASELINE",
            ],
        )

    def test_failed_independent_effect_triggers_automatic_rollback(self) -> None:
        rolled_back: list[str] = []

        loop = AgenticNetLoop(
            actuator=lambda act: ActuatorResult(ok=True, detail="Rail isolated"),
            rollback_actuator=lambda act: (
                rolled_back.append(act.rollback_action or ""),
                ActuatorResult(ok=True, detail="Restored IB rail membership"),
            )[1],
            # Independent observer reports goodput did NOT improve (stayed degraded)
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.58,
                post_p99_latency_us=120.0,
                packet_drop_rate=0.02,
            ),
        )

        inc = _make_roce_incident(
            "inc-ib-rollback",
            incident_type=IncidentType.DEGRADED_IB_RAIL.value,
            scale_out_fabric="infiniband_ndr",
        )
        outcome = loop.handle_incident(inc)

        self.assertEqual(outcome.status, "ROLLED_BACK")
        self.assertTrue(outcome.rolled_back)
        self.assertTrue(outcome.escalated_to_human)
        self.assertEqual(rolled_back, ["restore_ib_rail_membership"])
        self.assertTrue(verify_audit_chain(loop.receipts))

    def test_idempotency_deduplication_prevents_double_execution(self) -> None:
        exec_count = 0

        def counting_actuator(act: ProposedAction) -> ActuatorResult:
            nonlocal exec_count
            exec_count += 1
            return ActuatorResult(ok=True, detail="Applied once")

        loop = AgenticNetLoop(
            actuator=counting_actuator,
            rollback_actuator=lambda act: ActuatorResult(ok=True, detail="rb"),
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.89,
                post_p99_latency_us=18.0,
                packet_drop_rate=0.0,
            ),
        )

        inc = _make_roce_incident("inc-dup-42")
        first = loop.handle_incident(inc)
        second = loop.handle_incident(inc)

        self.assertEqual(exec_count, 1)
        self.assertFalse(first.deduplicated)
        self.assertTrue(second.deduplicated)
        self.assertEqual(second.executed_attempts, 0)
        self.assertEqual(second.status, first.status)
        self.assertEqual(loop.receipts[-1].phase, "DEDUPLICATED")
        self.assertTrue(verify_audit_chain(loop.receipts))

    def test_circuit_breaker_trips_on_repeated_failures_and_recovers(self) -> None:
        now = [100.0]
        breaker = CircuitBreaker(
            failure_threshold=3,
            recovery_timeout_seconds=30.0,
            clock=lambda: now[0],
        )

        should_succeed = [False]
        actuator_calls = 0

        def flaky_actuator(act: ProposedAction) -> ActuatorResult:
            nonlocal actuator_calls
            actuator_calls += 1
            if should_succeed[0]:
                return ActuatorResult(ok=True, detail="Recovered actuator")
            return ActuatorResult(ok=False, detail="Switch control plane timeout")

        loop = AgenticNetLoop(
            actuator=flaky_actuator,
            rollback_actuator=lambda act: ActuatorResult(ok=True, detail="rb"),
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.91,
                post_p99_latency_us=16.0,
                packet_drop_rate=0.0,
            ),
            circuit_breaker=breaker,
            max_retries=2,  # 1 + 2 = 3 attempts -> hits failure_threshold=3 and trips OPEN
        )

        # Incident 1 exhausts retries and trips circuit breaker to OPEN
        out1 = loop.handle_incident(_make_roce_incident("inc-cb-1"))
        self.assertEqual(out1.status, "EXECUTION_FAILED")
        self.assertEqual(out1.executed_attempts, 3)
        self.assertEqual(breaker.state, CircuitState.OPEN)
        self.assertEqual(actuator_calls, 3)

        # Incident 2 arrives while circuit is OPEN -> blocked immediately without calling actuator
        out2 = loop.handle_incident(_make_roce_incident("inc-cb-2"))
        self.assertEqual(out2.status, "CIRCUIT_OPEN_BLOCKED")
        self.assertEqual(out2.executed_attempts, 0)
        self.assertTrue(out2.escalated_to_human)
        self.assertEqual(actuator_calls, 3)

        # Advance clock past recovery_timeout_seconds -> HALF_OPEN probe succeeds -> CLOSED
        now[0] += 31.0
        should_succeed[0] = True
        out3 = loop.handle_incident(
            _make_roce_incident(
                "inc-cb-3",
                incident_type=IncidentType.OPTICAL_CIRCUIT_DRIFT.value,
                scale_out_fabric="tpu_ici_ocs",
            )
        )
        self.assertEqual(out3.status, "RECONCILED")
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertEqual(actuator_calls, 4)
        self.assertTrue(verify_audit_chain(loop.receipts))

    def test_unknown_and_degraded_telemetry_escalates_without_acting(self) -> None:
        actuator_called = False

        def fail_if_called(act: ProposedAction) -> ActuatorResult:
            nonlocal actuator_called
            actuator_called = True
            return ActuatorResult(ok=True, detail="should not run")

        loop = AgenticNetLoop(
            actuator=fail_if_called,
            rollback_actuator=fail_if_called,
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.90,
                post_p99_latency_us=15.0,
                packet_drop_rate=0.0,
            ),
        )

        # Case 1: unknown_telemetry incident type
        out_unknown = loop.handle_incident(
            _make_roce_incident(
                "inc-unknown-1",
                incident_type=IncidentType.UNKNOWN_TELEMETRY.value,
                telemetry_quality="UNKNOWN",
            )
        )
        self.assertEqual(out_unknown.status, "ESCALATED_HUMAN_REQUIRED")
        self.assertTrue(out_unknown.escalated_to_human)
        self.assertEqual(out_unknown.executed_attempts, 0)

        # Case 2: degraded telemetry on known incident type
        out_degraded = loop.handle_incident(
            _make_roce_incident("inc-degraded-2", telemetry_quality="DEGRADED")
        )
        self.assertEqual(out_degraded.status, "ESCALATED_HUMAN_REQUIRED")
        self.assertTrue(out_degraded.escalated_to_human)
        self.assertEqual(out_degraded.executed_attempts, 0)

        self.assertFalse(actuator_called)
        self.assertTrue(verify_audit_chain(loop.receipts))

    def test_policy_denied_irreversible_action_blocked(self) -> None:
        actuator_called = False

        def fail_if_called(act: ProposedAction) -> ActuatorResult:
            nonlocal actuator_called
            actuator_called = True
            return ActuatorResult(ok=True, detail="should not run")

        loop = AgenticNetLoop(
            actuator=fail_if_called,
            rollback_actuator=fail_if_called,
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.90,
                post_p99_latency_us=15.0,
                packet_drop_rate=0.0,
            ),
        )

        irreversible = ProposedAction(
            action_id="act-danger-01",
            action_name="flash_spine_switch_firmware",
            reversible=False,
            rollback_action=None,
            max_blast_radius_pct=50.0,
        )
        outcome = loop.handle_incident(
            _make_roce_incident("inc-policy-deny", requested_action_override=irreversible)
        )

        self.assertEqual(outcome.status, "POLICY_DENIED")
        self.assertFalse(outcome.policy_allowed)
        self.assertTrue(outcome.escalated_to_human)
        self.assertEqual(outcome.executed_attempts, 0)
        self.assertFalse(actuator_called)
        self.assertTrue(verify_audit_chain(loop.receipts))

    def test_baseline_comparison_measurement_and_hash_chain_tamper_detection(self) -> None:
        loop = AgenticNetLoop(
            actuator=lambda act: ActuatorResult(ok=True, detail="Tuned"),
            rollback_actuator=lambda act: ActuatorResult(ok=True, detail="rb"),
            independent_observer=lambda inc, act: IndependentObservation(
                telemetry_quality="HEALTHY",
                post_goodput_ratio=0.87,
                post_p99_latency_us=25.0,
                packet_drop_rate=0.0002,
            ),
        )

        outcome = loop.handle_incident(
            _make_roce_incident(
                "inc-baseline-01",
                baseline_goodput_ratio=0.90,
                observed_goodput_ratio=0.60,
                baseline_p99_latency_us=15.0,
                observed_p99_latency_us=100.0,
            )
        )

        self.assertIsNotNone(outcome.baseline_comparison)
        bc = outcome.baseline_comparison
        assert bc is not None
        self.assertEqual(bc["qualification"], "SIMULATED")
        self.assertAlmostEqual(bc["goodput_delta_vs_incident"], 0.27, places=5)
        self.assertAlmostEqual(bc["goodput_gap_to_baseline"], -0.03, places=5)
        self.assertAlmostEqual(bc["latency_reduction_pct"], 75.0, places=2)
        self.assertAlmostEqual(bc["useful_capacity_recovered_pct"], 90.0, places=2)

        # Verify hash chain passes when untampered and fails when tampered
        self.assertTrue(verify_audit_chain(loop.receipts))
        tampered = list(loop.receipts)
        tampered[0] = replace(tampered[0], outcome="FORGED")
        self.assertFalse(verify_audit_chain(tampered))

    def test_refuses_multisite_unqualified_fabric_and_non_finite_metrics(self) -> None:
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
                _make_roce_incident("inc-multi", single_coherent_fabric=False)
            )
        with self.assertRaises(ValueError):
            loop.handle_incident(
                _make_roce_incident("inc-tcp", scale_out_fabric="ethernet_tcp_only")
            )
        with self.assertRaises(ValueError):
            loop.handle_incident(
                _make_roce_incident("inc-nan", observed_goodput_ratio=math.nan)
            )
        with self.assertRaises(ValueError):
            loop.handle_incident(
                _make_roce_incident("inc-inf", observed_p99_latency_us=math.inf)
            )

    def test_b2_refuses_id_only_missing_undated_and_multisite_fabric(self) -> None:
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

        # ID-only incident (no fabric_profile) must be refused
        with self.assertRaises(ValueError):
            loop.handle_incident(
                NetworkIncident(
                    incident_id="inc-id-only",
                    incident_type=IncidentType.ROCE_PFC_STORM.value,
                    cluster_id="unspecified-cluster",
                )
            )

        # Missing fabric_profile even with single_coherent_fabric=True must be refused
        with self.assertRaises(ValueError):
            loop.handle_incident(
                _make_roce_incident("inc-no-profile", include_default_profile=False)
            )

        # Undated provenance must be refused
        undated = make_reference_fabric_profile("undated-fabricops")
        undated["provenance"]["scale_out.max_accelerators_per_fabric"]["as_of"] = ""
        with self.assertRaises(ValueError):
            loop.handle_incident(
                _make_roce_incident("inc-undated", fabric_profile=undated)
            )

        # Multi-site (sites > 1) must be refused
        with self.assertRaises(ValueError):
            loop.handle_incident(_make_roce_incident("inc-sites-2", sites=2))


if __name__ == "__main__":
    unittest.main()
