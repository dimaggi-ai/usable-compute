"""DIMAGGI FabricOps — Agentic Networking Control Plane for Coherent Clusters.

Zero-dependency Python 3 stdlib implementation of the explicit agentic
networking control loop:
    observe -> propose -> validate (fail-closed policy gate) -> execute
    -> independent_effect_observe -> reconcile_or_rollback -> measure_vs_baseline

Enforces:
- Coherent Clusters standard: refuses NaN/Inf/negative inputs, multi-site
  inventories, and unqualified fabrics; labels simulated measurements SIMULATED.
- Real stateful CircuitBreaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED).
- Bounded retries and idempotency-key deduplication (no double execution).
- Degraded/unknown telemetry escalation (never acts blindly).
- Immutable SHA-256 hash-chained audit receipts.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_VS_ROOT = str(Path(__file__).resolve().parents[1])
if _VS_ROOT not in sys.path:
    sys.path.insert(0, _VS_ROOT)

from fabric_qualification import require_qualified_fabric  # noqa: E402

FABRIC_ASSUMPTIONS_DATE = "2026-12-10"
GENESIS_HASH = "0" * 64

QUALIFYING_SCALE_OUT_FABRICS = frozenset(
    {
        "infiniband_ndr",
        "infiniband_xdr",
        "roce_v2_dcqcn",
        "ultra_ethernet",
        "tpu_ici_ocs",
    }
)
NON_QUALIFYING_FABRICS = frozenset({"ethernet_tcp_only", "none", ""})
VALID_TELEMETRY_QUALITIES = frozenset({"HEALTHY", "DEGRADED", "UNKNOWN"})


class IncidentType(str, Enum):
    ROCE_PFC_STORM = "roce_pfc_storm"
    DEGRADED_IB_RAIL = "degraded_ib_rail"
    OPTICAL_CIRCUIT_DRIFT = "optical_circuit_drift"
    UNKNOWN_TELEMETRY = "unknown_telemetry"


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


def _validate_finite_float(
    value: Any,
    name: str,
    *,
    allow_zero: bool = True,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric, got {type(value).__name__}")
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError(f"{name} must be finite (no NaN/Inf), got {value!r}")
    if allow_zero:
        if fval < 0.0:
            raise ValueError(f"{name} must be >= 0, got {fval}")
    else:
        if fval <= 0.0:
            raise ValueError(f"{name} must be > 0, got {fval}")
    if min_value is not None and fval < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {fval}")
    if max_value is not None and fval > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {fval}")
    return fval


def _validate_coherent_fabric(single_coherent_fabric: Any, scale_out_fabric: Any) -> str:
    if single_coherent_fabric is not True:
        raise ValueError(
            "Refused: single_coherent_fabric must be True; multi-site inventory "
            "cannot be governed as one coherent fabric."
        )
    if not isinstance(scale_out_fabric, str):
        raise ValueError(
            f"Refused: scale_out_fabric must be a string, got {type(scale_out_fabric).__name__}"
        )
    normalized = scale_out_fabric.strip().lower()
    if normalized in NON_QUALIFYING_FABRICS or normalized not in QUALIFYING_SCALE_OUT_FABRICS:
        raise ValueError(
            f"Refused: scale_out_fabric '{scale_out_fabric}' is not a qualifying "
            "coherent-cluster scale-out fabric."
        )
    return normalized


@dataclass(frozen=True)
class NetworkIncident:
    """Coherent-cluster networking incident input.

    Refuses by default when an explicit fabric-qualification/v1 fabric_profile
    is missing, invalid, undated, or multi-site.
    """

    incident_id: str
    incident_type: str
    cluster_id: str
    single_coherent_fabric: bool = False
    scale_out_fabric: str = ""
    telemetry_quality: str = "UNKNOWN"
    baseline_goodput_ratio: float = 0.0
    observed_goodput_ratio: float = 0.0
    baseline_p99_latency_us: float = 0.0
    observed_p99_latency_us: float = 0.0
    requested_action_override: ProposedAction | None = None
    fabric_profile: Mapping[str, Any] | None = None
    sites: int = 1
    accelerators: int = 8


@dataclass(frozen=True)
class ProposedAction:
    """Candidate remediation action proposed by the control loop."""

    action_id: str
    action_name: str
    reversible: bool
    rollback_action: str | None
    max_blast_radius_pct: float
    parameters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActuatorResult:
    """Result returned by a fabric actuator invocation."""

    ok: bool
    detail: str


@dataclass(frozen=True)
class IndependentObservation:
    """Post-action telemetry sampled independently of the actuator."""

    telemetry_quality: str
    post_goodput_ratio: float
    post_p99_latency_us: float
    packet_drop_rate: float


def _compute_audit_hash(
    seq: int,
    timestamp_utc: str,
    incident_id: str,
    phase: str,
    outcome: str,
    details_json: str,
    prev_hash: str,
) -> str:
    payload = json.dumps(
        {
            "seq": seq,
            "timestamp_utc": timestamp_utc,
            "incident_id": incident_id,
            "phase": phase,
            "outcome": outcome,
            "details_json": details_json,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class AuditReceipt:
    """Immutable SHA-256 hash-chained control-plane audit receipt."""

    seq: int
    timestamp_utc: str
    incident_id: str
    phase: str
    outcome: str
    details_json: str
    prev_hash: str
    receipt_hash: str


def verify_audit_chain(receipts: Sequence[AuditReceipt]) -> bool:
    """Verify monotonic sequence numbers, prev_hash links, and SHA-256 digests."""
    if not receipts:
        return False
    expected_prev = GENESIS_HASH
    for idx, receipt in enumerate(receipts, start=1):
        if receipt.seq != idx:
            return False
        if receipt.prev_hash != expected_prev:
            return False
        expected_hash = _compute_audit_hash(
            seq=receipt.seq,
            timestamp_utc=receipt.timestamp_utc,
            incident_id=receipt.incident_id,
            phase=receipt.phase,
            outcome=receipt.outcome,
            details_json=receipt.details_json,
            prev_hash=receipt.prev_hash,
        )
        if receipt.receipt_hash != expected_hash:
            return False
        expected_prev = receipt.receipt_hash
    return True


class CircuitBreaker:
    """Stateful circuit breaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED)."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(failure_threshold, bool) or not isinstance(failure_threshold, int) or failure_threshold < 1:
            raise ValueError("failure_threshold must be an int >= 1")
        _validate_finite_float(
            recovery_timeout_seconds, "recovery_timeout_seconds", allow_zero=False
        )
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = float(recovery_timeout_seconds)
        self._clock = clock
        self._state: CircuitState = CircuitState.CLOSED
        self._consecutive_failures: int = 0
        self._opened_at: float | None = None
        self._half_open_probe_in_flight: bool = False

    @property
    def state(self) -> CircuitState:
        return self._state

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    def allow_request(self) -> bool:
        if self._state == CircuitState.CLOSED:
            return True
        if self._state == CircuitState.OPEN:
            assert self._opened_at is not None
            if (self._clock() - self._opened_at) >= self.recovery_timeout_seconds:
                self._state = CircuitState.HALF_OPEN
                self._half_open_probe_in_flight = True
                return True
            return False
        # HALF_OPEN: allow only one probe at a time
        if not self._half_open_probe_in_flight:
            self._half_open_probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._half_open_probe_in_flight = False
        self._state = CircuitState.CLOSED

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        self._half_open_probe_in_flight = False
        if (
            self._state == CircuitState.HALF_OPEN
            or self._consecutive_failures >= self.failure_threshold
        ):
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()


class PolicyGate:
    """Fail-closed policy gate for autonomous coherent-cluster networking actions."""

    ALLOWED_AUTONOMOUS_ACTIONS = frozenset(
        {
            "tune_roce_ecn_dcqcn",
            "isolate_degraded_ib_rail",
            "recalibrate_optical_circuit",
        }
    )

    def __init__(self, max_allowed_blast_radius_pct: float = 25.0) -> None:
        self.max_allowed_blast_radius_pct = _validate_finite_float(
            max_allowed_blast_radius_pct,
            "max_allowed_blast_radius_pct",
            allow_zero=False,
            max_value=100.0,
        )

    def evaluate(
        self, incident: NetworkIncident, action: ProposedAction
    ) -> tuple[bool, str]:
        if incident.telemetry_quality.upper() != "HEALTHY":
            return (
                False,
                f"Denied: telemetry quality '{incident.telemetry_quality}' is not HEALTHY.",
            )
        if not action.reversible or not action.rollback_action:
            return (
                False,
                f"Denied: action '{action.action_name}' is irreversible or lacks a rollback_action.",
            )
        if action.action_name not in self.ALLOWED_AUTONOMOUS_ACTIONS:
            return (
                False,
                f"Denied: action '{action.action_name}' is outside autonomous allowlist.",
            )
        blast = _validate_finite_float(
            action.max_blast_radius_pct,
            "max_blast_radius_pct",
            allow_zero=True,
            max_value=100.0,
        )
        if blast > self.max_allowed_blast_radius_pct:
            return (
                False,
                f"Denied: blast radius {blast:.1f}% exceeds cap {self.max_allowed_blast_radius_pct:.1f}%.",
            )
        return True, "Allowed: bounded, reversible, allowlisted coherent-fabric action."


@dataclass(frozen=True)
class LoopOutcome:
    """Immutable outcome of a single AgenticNetLoop incident cycle."""

    incident_id: str
    status: str
    qualification_status: str
    fabric_assumptions_date: str
    deduplicated: bool
    escalated_to_human: bool
    executed_attempts: int
    rolled_back: bool
    policy_allowed: bool | None
    circuit_state_after: CircuitState
    baseline_comparison: Mapping[str, Any] | None
    reason: str
    receipt_count_at_completion: int


ActuatorFn = Callable[[ProposedAction], ActuatorResult]
RollbackFn = Callable[[ProposedAction], ActuatorResult]
ObserverFn = Callable[[NetworkIncident, ProposedAction], IndependentObservation]


class AgenticNetLoop:
    """Explicit 7-phase agentic networking control plane.

    Phases:
        1. observe
        2. propose
        3. validate (fail-closed PolicyGate)
        4. execute (CircuitBreaker + bounded retries)
        5. independent_effect_observe
        6. reconcile_or_rollback
        7. measure_vs_baseline
    """

    def __init__(
        self,
        *,
        actuator: ActuatorFn,
        rollback_actuator: RollbackFn,
        independent_observer: ObserverFn,
        policy_gate: PolicyGate | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        max_retries: int = 2,
        min_goodput_improvement: float = 0.05,
    ) -> None:
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise ValueError("max_retries must be an int >= 0")
        _validate_finite_float(
            min_goodput_improvement,
            "min_goodput_improvement",
            allow_zero=True,
            max_value=1.0,
        )
        self._actuator = actuator
        self._rollback_actuator = rollback_actuator
        self._independent_observer = independent_observer
        self.policy_gate = policy_gate or PolicyGate()
        self.circuit_breaker = circuit_breaker or CircuitBreaker()
        self.max_retries = max_retries
        self.min_goodput_improvement = float(min_goodput_improvement)

        self._receipts: list[AuditReceipt] = []
        self._processed_incidents: dict[str, LoopOutcome] = {}

    @property
    def receipts(self) -> tuple[AuditReceipt, ...]:
        return tuple(self._receipts)

    def _emit_receipt(
        self,
        incident_id: str,
        phase: str,
        outcome: str,
        details: Mapping[str, Any],
    ) -> AuditReceipt:
        seq = len(self._receipts) + 1
        prev_hash = self._receipts[-1].receipt_hash if self._receipts else GENESIS_HASH
        ts = datetime.now(timezone.utc).isoformat()
        details_json = json.dumps(dict(details), sort_keys=True, separators=(",", ":"))
        digest = _compute_audit_hash(
            seq=seq,
            timestamp_utc=ts,
            incident_id=incident_id,
            phase=phase,
            outcome=outcome,
            details_json=details_json,
            prev_hash=prev_hash,
        )
        receipt = AuditReceipt(
            seq=seq,
            timestamp_utc=ts,
            incident_id=incident_id,
            phase=phase,
            outcome=outcome,
            details_json=details_json,
            prev_hash=prev_hash,
            receipt_hash=digest,
        )
        self._receipts.append(receipt)
        return receipt

    def _validate_incident_inputs(self, incident: NetworkIncident) -> str:
        if not isinstance(incident.incident_id, str) or not incident.incident_id.strip():
            raise ValueError("incident_id must be a non-empty string")
        if not isinstance(incident.cluster_id, str) or not incident.cluster_id.strip():
            raise ValueError("cluster_id must be a non-empty string")

        require_qualified_fabric(
            incident.fabric_profile,
            accelerators=incident.accelerators,
            sites=incident.sites,
            single_fabric=incident.single_coherent_fabric,
        )
        fabric = _validate_coherent_fabric(
            incident.single_coherent_fabric, incident.scale_out_fabric
        )

        if incident.telemetry_quality.upper() not in VALID_TELEMETRY_QUALITIES:
            raise ValueError(
                f"Invalid telemetry_quality '{incident.telemetry_quality}'; "
                f"expected one of {sorted(VALID_TELEMETRY_QUALITIES)}"
            )

        _validate_finite_float(
            incident.baseline_goodput_ratio,
            "baseline_goodput_ratio",
            allow_zero=False,
            max_value=1.0,
        )
        _validate_finite_float(
            incident.observed_goodput_ratio,
            "observed_goodput_ratio",
            allow_zero=True,
            max_value=1.0,
        )
        _validate_finite_float(
            incident.baseline_p99_latency_us,
            "baseline_p99_latency_us",
            allow_zero=False,
        )
        _validate_finite_float(
            incident.observed_p99_latency_us,
            "observed_p99_latency_us",
            allow_zero=False,
        )
        return fabric

    def _propose_action(self, incident: NetworkIncident) -> ProposedAction:
        if incident.requested_action_override is not None:
            return incident.requested_action_override

        itype = incident.incident_type.strip().lower()
        if itype == IncidentType.ROCE_PFC_STORM.value:
            return ProposedAction(
                action_id=f"act-{incident.incident_id}-roce",
                action_name="tune_roce_ecn_dcqcn",
                reversible=True,
                rollback_action="restore_roce_ecn_dcqcn_profile",
                max_blast_radius_pct=12.5,
                parameters={"ecn_kmin_kb": 150, "ecn_kmax_kb": 600, "pfc_watchdog_ms": 200},
            )
        if itype == IncidentType.DEGRADED_IB_RAIL.value:
            return ProposedAction(
                action_id=f"act-{incident.incident_id}-ib",
                action_name="isolate_degraded_ib_rail",
                reversible=True,
                rollback_action="restore_ib_rail_membership",
                max_blast_radius_pct=12.5,
                parameters={"drain_before_isolate": True, "rail_index": 3},
            )
        if itype == IncidentType.OPTICAL_CIRCUIT_DRIFT.value:
            return ProposedAction(
                action_id=f"act-{incident.incident_id}-ocs",
                action_name="recalibrate_optical_circuit",
                reversible=True,
                rollback_action="restore_optical_mirror_profile",
                max_blast_radius_pct=10.0,
                parameters={"recalibration_mode": "hitless_slice_shift"},
            )
        raise ValueError(f"Unsupported incident_type '{incident.incident_type}'")

    def handle_incident(self, incident: NetworkIncident) -> LoopOutcome:
        """Run one complete control-loop cycle for a coherent-cluster incident."""
        # Phase 1: OBSERVE (validate inputs & check idempotency)
        fabric = self._validate_incident_inputs(incident)

        if incident.incident_id in self._processed_incidents:
            prior = self._processed_incidents[incident.incident_id]
            self._emit_receipt(
                incident.incident_id,
                "DEDUPLICATED",
                "SKIPPED_DUPLICATE",
                {"prior_status": prior.status, "qualification": "SIMULATED"},
            )
            return LoopOutcome(
                incident_id=incident.incident_id,
                status=prior.status,
                qualification_status="SIMULATED",
                fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
                deduplicated=True,
                escalated_to_human=prior.escalated_to_human,
                executed_attempts=0,
                rolled_back=prior.rolled_back,
                policy_allowed=prior.policy_allowed,
                circuit_state_after=self.circuit_breaker.state,
                baseline_comparison=prior.baseline_comparison,
                reason=f"Idempotent deduplication: incident '{incident.incident_id}' already processed.",
                receipt_count_at_completion=len(self._receipts),
            )

        self._emit_receipt(
            incident.incident_id,
            "OBSERVE",
            "OK",
            {
                "cluster_id": incident.cluster_id,
                "incident_type": incident.incident_type,
                "scale_out_fabric": fabric,
                "telemetry_quality": incident.telemetry_quality.upper(),
                "observed_goodput_ratio": incident.observed_goodput_ratio,
                "observed_p99_latency_us": incident.observed_p99_latency_us,
                "qualification": "SIMULATED",
            },
        )

        # Refuse to act blindly on unknown/degraded telemetry -> escalate!
        if (
            incident.incident_type.strip().lower() == IncidentType.UNKNOWN_TELEMETRY.value
            or incident.telemetry_quality.upper() in {"DEGRADED", "UNKNOWN"}
        ):
            reason = (
                f"Escalated: refusing autonomous action under telemetry_quality="
                f"'{incident.telemetry_quality}' / incident_type='{incident.incident_type}'."
            )
            self._emit_receipt(
                incident.incident_id,
                "ESCALATE",
                "ESCALATED_HUMAN_REQUIRED",
                {"reason": reason},
            )
            outcome = LoopOutcome(
                incident_id=incident.incident_id,
                status="ESCALATED_HUMAN_REQUIRED",
                qualification_status="SIMULATED",
                fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
                deduplicated=False,
                escalated_to_human=True,
                executed_attempts=0,
                rolled_back=False,
                policy_allowed=None,
                circuit_state_after=self.circuit_breaker.state,
                baseline_comparison=None,
                reason=reason,
                receipt_count_at_completion=len(self._receipts),
            )
            self._processed_incidents[incident.incident_id] = outcome
            return outcome

        # Phase 2: PROPOSE
        action = self._propose_action(incident)
        self._emit_receipt(
            incident.incident_id,
            "PROPOSE",
            "OK",
            {
                "action_id": action.action_id,
                "action_name": action.action_name,
                "reversible": action.reversible,
                "rollback_action": action.rollback_action,
                "max_blast_radius_pct": action.max_blast_radius_pct,
            },
        )

        # Phase 3: VALIDATE (Fail-Closed Policy Gate)
        allowed, policy_reason = self.policy_gate.evaluate(incident, action)
        self._emit_receipt(
            incident.incident_id,
            "VALIDATE",
            "ALLOWED" if allowed else "POLICY_DENIED",
            {"allowed": allowed, "reason": policy_reason},
        )
        if not allowed:
            outcome = LoopOutcome(
                incident_id=incident.incident_id,
                status="POLICY_DENIED",
                qualification_status="SIMULATED",
                fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
                deduplicated=False,
                escalated_to_human=True,
                executed_attempts=0,
                rolled_back=False,
                policy_allowed=False,
                circuit_state_after=self.circuit_breaker.state,
                baseline_comparison=None,
                reason=policy_reason,
                receipt_count_at_completion=len(self._receipts),
            )
            self._processed_incidents[incident.incident_id] = outcome
            return outcome

        # Phase 4: EXECUTE (CircuitBreaker + Bounded Retries)
        if not self.circuit_breaker.allow_request():
            reason = (
                f"Blocked: circuit breaker is {self.circuit_breaker.state.value}; "
                "escalating incident to human operator."
            )
            self._emit_receipt(
                incident.incident_id,
                "EXECUTE",
                "CIRCUIT_OPEN_BLOCKED",
                {"circuit_state": self.circuit_breaker.state.value, "reason": reason},
            )
            outcome = LoopOutcome(
                incident_id=incident.incident_id,
                status="CIRCUIT_OPEN_BLOCKED",
                qualification_status="SIMULATED",
                fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
                deduplicated=False,
                escalated_to_human=True,
                executed_attempts=0,
                rolled_back=False,
                policy_allowed=True,
                circuit_state_after=self.circuit_breaker.state,
                baseline_comparison=None,
                reason=reason,
                receipt_count_at_completion=len(self._receipts),
            )
            self._processed_incidents[incident.incident_id] = outcome
            return outcome

        attempts = 0
        exec_ok = False
        last_detail = ""
        max_attempts = 1 + self.max_retries
        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            res = self._actuator(action)
            last_detail = res.detail
            if res.ok:
                exec_ok = True
                self.circuit_breaker.record_success()
                self._emit_receipt(
                    incident.incident_id,
                    "EXECUTE",
                    "OK",
                    {
                        "attempt": attempt,
                        "action_name": action.action_name,
                        "detail": res.detail,
                        "circuit_state": self.circuit_breaker.state.value,
                    },
                )
                break
            self.circuit_breaker.record_failure()
            self._emit_receipt(
                incident.incident_id,
                "EXECUTE",
                "ATTEMPT_FAILED",
                {
                    "attempt": attempt,
                    "action_name": action.action_name,
                    "detail": res.detail,
                    "circuit_state": self.circuit_breaker.state.value,
                },
            )
            if self.circuit_breaker.state == CircuitState.OPEN:
                break

        if not exec_ok:
            reason = (
                f"Execution failed after {attempts} attempt(s): {last_detail} "
                f"(circuit={self.circuit_breaker.state.value})."
            )
            self._emit_receipt(
                incident.incident_id,
                "ESCALATE",
                "EXECUTION_FAILED",
                {"attempts": attempts, "reason": reason},
            )
            outcome = LoopOutcome(
                incident_id=incident.incident_id,
                status="EXECUTION_FAILED",
                qualification_status="SIMULATED",
                fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
                deduplicated=False,
                escalated_to_human=True,
                executed_attempts=attempts,
                rolled_back=False,
                policy_allowed=True,
                circuit_state_after=self.circuit_breaker.state,
                baseline_comparison=None,
                reason=reason,
                receipt_count_at_completion=len(self._receipts),
            )
            self._processed_incidents[incident.incident_id] = outcome
            return outcome

        # Phase 5: INDEPENDENT_EFFECT_OBSERVE
        obs = self._independent_observer(incident, action)
        post_goodput = _validate_finite_float(
            obs.post_goodput_ratio,
            "post_goodput_ratio",
            allow_zero=True,
            max_value=1.0,
        )
        post_latency = _validate_finite_float(
            obs.post_p99_latency_us,
            "post_p99_latency_us",
            allow_zero=False,
        )
        drop_rate = _validate_finite_float(
            obs.packet_drop_rate,
            "packet_drop_rate",
            allow_zero=True,
            max_value=1.0,
        )
        self._emit_receipt(
            incident.incident_id,
            "INDEPENDENT_EFFECT_OBSERVE",
            "OK",
            {
                "telemetry_quality": obs.telemetry_quality.upper(),
                "post_goodput_ratio": post_goodput,
                "post_p99_latency_us": post_latency,
                "packet_drop_rate": drop_rate,
                "qualification": "SIMULATED",
            },
        )

        # Phase 6: RECONCILE_OR_ROLLBACK
        effect_verified = (
            obs.telemetry_quality.upper() == "HEALTHY"
            and post_goodput >= (incident.observed_goodput_ratio + self.min_goodput_improvement)
            and post_latency <= incident.observed_p99_latency_us
        )

        rolled_back = False
        if not effect_verified:
            rb_res = self._rollback_actuator(action)
            rolled_back = True
            rb_reason = (
                f"Independent effect check failed (post_goodput={post_goodput:.4f}, "
                f"post_p99_latency_us={post_latency:.2f}, quality={obs.telemetry_quality}); "
                f"executed rollback '{action.rollback_action}' (ok={rb_res.ok})."
            )
            self._emit_receipt(
                incident.incident_id,
                "RECONCILE_OR_ROLLBACK",
                "ROLLED_BACK" if rb_res.ok else "ROLLBACK_FAILED",
                {
                    "rollback_action": action.rollback_action,
                    "rollback_ok": rb_res.ok,
                    "rollback_detail": rb_res.detail,
                    "reason": rb_reason,
                },
            )
            status = "ROLLED_BACK" if rb_res.ok else "ROLLBACK_FAILED"
            final_reason = rb_reason
        else:
            self._emit_receipt(
                incident.incident_id,
                "RECONCILE_OR_ROLLBACK",
                "RECONCILED",
                {
                    "action_name": action.action_name,
                    "verified_post_goodput_ratio": post_goodput,
                    "verified_post_p99_latency_us": post_latency,
                },
            )
            status = "RECONCILED"
            final_reason = (
                f"Action '{action.action_name}' reconciled after independent effect verification."
            )

        # Phase 7: MEASURE_VS_BASELINE
        goodput_delta_vs_incident = round(post_goodput - incident.observed_goodput_ratio, 6)
        goodput_gap_to_baseline = round(post_goodput - incident.baseline_goodput_ratio, 6)
        latency_reduction_pct = round(
            ((incident.observed_p99_latency_us - post_latency) / incident.observed_p99_latency_us)
            * 100.0,
            2,
        )
        baseline_deficit = max(incident.baseline_goodput_ratio - incident.observed_goodput_ratio, 1e-9)
        useful_capacity_recovered_pct = round(
            max(0.0, min(100.0, (goodput_delta_vs_incident / baseline_deficit) * 100.0)),
            2,
        )
        baseline_comparison = {
            "qualification": "SIMULATED",
            "fabric_assumptions_date": FABRIC_ASSUMPTIONS_DATE,
            "baseline_goodput_ratio": incident.baseline_goodput_ratio,
            "incident_goodput_ratio": incident.observed_goodput_ratio,
            "post_goodput_ratio": post_goodput,
            "goodput_delta_vs_incident": goodput_delta_vs_incident,
            "goodput_gap_to_baseline": goodput_gap_to_baseline,
            "baseline_p99_latency_us": incident.baseline_p99_latency_us,
            "incident_p99_latency_us": incident.observed_p99_latency_us,
            "post_p99_latency_us": post_latency,
            "latency_reduction_pct": latency_reduction_pct,
            "useful_capacity_recovered_pct": useful_capacity_recovered_pct,
        }
        self._emit_receipt(
            incident.incident_id,
            "MEASURE_VS_BASELINE",
            "OK",
            baseline_comparison,
        )

        outcome = LoopOutcome(
            incident_id=incident.incident_id,
            status=status,
            qualification_status="SIMULATED",
            fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
            deduplicated=False,
            escalated_to_human=rolled_back,
            executed_attempts=attempts,
            rolled_back=rolled_back,
            policy_allowed=True,
            circuit_state_after=self.circuit_breaker.state,
            baseline_comparison=baseline_comparison,
            reason=final_reason,
            receipt_count_at_completion=len(self._receipts),
        )
        self._processed_incidents[incident.incident_id] = outcome
        return outcome
