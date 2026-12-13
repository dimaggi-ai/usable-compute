"""DIMAGGI Reserve — Hot-Swap & Redundancy Controller for Coherent Clusters.

Zero-dependency Python 3 stdlib implementation enforcing the Coherent Clusters
standard:
- Counts capacity as coherent clusters with qualifying scale-up/scale-out
  fabrics, never as raw accelerator counts across disconnected sites.
- Refuses NaN, Inf, negative, multi-site, or unqualified fabric inputs.
- Labels all modeled/projected outputs explicitly as SIMULATED.
- Emits immutable SHA-256 hash-chained receipts for every state transition.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Sequence

_VS_ROOT = str(Path(__file__).resolve().parents[1])
if _VS_ROOT not in sys.path:
    sys.path.insert(0, _VS_ROOT)

from fabric_qualification import require_qualified_fabric  # noqa: E402

FABRIC_ASSUMPTIONS_DATE = "2026-12-10"
GENESIS_HASH = "0" * 64

# Dated fabric qualification parameters (2026-12-08, SIMULATED baselines).
QUALIFYING_SCALE_OUT_FABRICS: Mapping[str, Mapping[str, Any]] = {
    "infiniband_ndr": {
        "bw_gbps_per_gpu": 400.0,
        "oversubscription": "1:1",
        "congestion_control": "adaptive_routing_cc",
        "scale_up_domain": "nvlink_nvswitch",
        "baseline_goodput_ratio": 0.94,
    },
    "infiniband_xdr": {
        "bw_gbps_per_gpu": 800.0,
        "oversubscription": "1:1",
        "congestion_control": "adaptive_routing_cc",
        "scale_up_domain": "nvlink_nvswitch",
        "baseline_goodput_ratio": 0.96,
    },
    "roce_v2_dcqcn": {
        "bw_gbps_per_gpu": 400.0,
        "oversubscription": "1:1",
        "congestion_control": "dcqcn_ecn_pfc",
        "scale_up_domain": "nvlink_nvswitch",
        "baseline_goodput_ratio": 0.90,
    },
    "ultra_ethernet": {
        "bw_gbps_per_gpu": 400.0,
        "oversubscription": "1:1",
        "congestion_control": "uec_packet_spray",
        "scale_up_domain": "ualink",
        "baseline_goodput_ratio": 0.93,
    },
    "tpu_ici_ocs": {
        "bw_gbps_per_gpu": 400.0,
        "oversubscription": "1:1",
        "congestion_control": "optical_circuit_switch",
        "scale_up_domain": "tpu_ici_slice",
        "baseline_goodput_ratio": 0.95,
    },
}

NON_QUALIFYING_FABRICS = frozenset({"ethernet_tcp_only", "none", ""})

# Dated reliability & ETTR model assumptions (2026-12-08, SIMULATED).
# Model limit per input count, matching standalone Reserve. Bounds the domain
# allocation and spare search independently of a caller-provided fabric ceiling.
MAX_SIZING_COUNT = 1_000_000
SIMULATED_NODE_FAILURE_PROB = 0.015
SIMULATED_COLD_ETTR_MINUTES = 45.0
SIMULATED_HOTSWAP_ETTR_MINUTES = 3.5


def _validate_positive_int(value: Any, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    if not minimum <= value <= MAX_SIZING_COUNT:
        raise ValueError(f"{name} must be between {minimum} and {MAX_SIZING_COUNT}")
    return value


def _validate_finite_float(
    value: Any,
    name: str,
    *,
    allow_zero: bool = False,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric, got {type(value).__name__}")
    try:
        fval = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be representable as a finite number") from exc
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


def _validate_coherent_fabric(
    single_coherent_fabric: Any, scale_out_fabric: Any
) -> tuple[str, Mapping[str, Any]]:
    if single_coherent_fabric is not True:
        raise ValueError(
            "Refused: single_coherent_fabric must be True; multi-site or "
            "disconnected inventory is not a coherent cluster."
        )
    if not isinstance(scale_out_fabric, str):
        raise ValueError(
            f"Refused: scale_out_fabric must be a string, got {type(scale_out_fabric).__name__}"
        )
    normalized = scale_out_fabric.strip().lower()
    if normalized in NON_QUALIFYING_FABRICS or normalized not in QUALIFYING_SCALE_OUT_FABRICS:
        raise ValueError(
            f"Refused: scale_out_fabric '{scale_out_fabric}' does not qualify "
            "for coherent cluster hot-swap capacity."
        )
    return normalized, QUALIFYING_SCALE_OUT_FABRICS[normalized]


def _binomial_cdf(n: int, k: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p), normalized around its mode.

    Starting at a relative mass of one avoids overflowing binomial coefficients
    or underflowing the probability of zero failures on large pools.
    """
    if k < 0:
        return 0.0
    if k >= n or p == 0.0:
        return 1.0
    if p == 1.0:
        return 0.0
    q = 1.0 - p
    mode = min(n, math.floor((n + 1) * p))
    below, above = [], []
    (below if mode <= k else above).append(1.0)
    weight = 1.0
    for i in range(mode, 0, -1):
        weight *= (i * q) / ((n - i + 1) * p)
        if weight < sys.float_info.min:
            break
        (below if i - 1 <= k else above).append(weight)
    weight = 1.0
    for i in range(mode, n):
        weight *= ((n - i) * p) / ((i + 1) * q)
        if weight < sys.float_info.min:
            break
        (below if i + 1 <= k else above).append(weight)
    covered, tail = math.fsum(below), math.fsum(above)
    return covered / (covered + tail)


def _minimum_spares(nodes: int, minimum: int, target: float) -> tuple[int, float]:
    """Find the first K meeting the target, including failures among spares."""
    def availability(k: int) -> float:
        return _binomial_cdf(nodes + k, k, SIMULATED_NODE_FAILURE_PROB)

    # One extra spare adds at most one failure, so coverage is nondecreasing.
    low, high = minimum - 1, max(nodes, 64)
    achieved = availability(high)
    if achieved < target:
        raise ValueError("target availability exceeds the supported spare search range")
    while low + 1 < high:
        mid = (low + high) // 2
        coverage = availability(mid)
        if coverage >= target:
            high, achieved = mid, coverage
        else:
            low = mid
    return high, achieved


def _reserve_costs(raw_price: float, goodput: float, nodes: int, spares: int) -> tuple[float, ...]:
    """Price per useful GPU-hour without forming the much larger fleet bill."""
    # The GPU count per node cancels. Use the supplied goodput, before rounding
    # it for display. Convert each ratio only once, at its final magnitude.
    unit = Fraction(raw_price) / Fraction(goodput)
    extra = unit * spares / nodes
    error = "raw_price_per_gpu_hr yields an unrepresentable reserve cost"
    try:
        costs = (raw_price, float(unit), float(unit + extra), float(extra))
    except OverflowError as exc:
        raise ValueError(error) from exc
    if any(not math.isfinite(value) or value <= 0 for value in costs):
        raise ValueError(error)
    # Preserve small positive unit prices when six decimals would hide them.
    if min(costs) < 1e-6:
        return costs
    return tuple(round(value, 6) for value in costs)


def size_hotswap_pool(
    coherent_nodes: int,
    gpus_per_node: int,
    target_availability_nines: float,
    failure_domains: int,
    single_coherent_fabric: bool = False,
    scale_out_fabric: str = "",
    raw_price_per_gpu_hr: float = 0.0,
    *,
    fabric_profile: Mapping[str, Any] | None = None,
    sites: int = 1,
) -> dict[str, Any]:
    """Size an N+K hot-spare pool across distinct failure domains.

    Requires an explicit fabric-qualification/v1 profile with per-parameter
    dated provenance. Refuses missing/ID-only fabric inputs, non-finite/negative
    inputs, non-coherent multi-site inventories, non-qualifying fabrics, and
    single-domain pools (failure_domains < 2).
    """
    nodes = _validate_positive_int(coherent_nodes, "coherent_nodes", minimum=1)
    gpus = _validate_positive_int(gpus_per_node, "gpus_per_node", minimum=1)
    nines = _validate_finite_float(
        target_availability_nines,
        "target_availability_nines",
        min_value=1.0,
        max_value=6.0,
    )
    domains = _validate_positive_int(failure_domains, "failure_domains", minimum=2)
    try:
        validated_profile = require_qualified_fabric(
            fabric_profile,
            accelerators=nodes * gpus,
            sites=sites,
            single_fabric=single_coherent_fabric,
        )
    except OverflowError as exc:
        raise ValueError("fabric_profile contains an unrepresentable number") from exc
    fabric_key, fabric_spec = _validate_coherent_fabric(
        single_coherent_fabric, scale_out_fabric
    )
    raw_price = _validate_finite_float(raw_price_per_gpu_hr, "raw_price_per_gpu_hr")

    target_availability = 1.0 - (10.0 ** (-nines))

    # Minimum K >= 1; require at least 2 spares when targeting >= 4 nines so
    # redundancy spans at least 2 distinct failure domains.
    min_spares = 2 if nines >= 4.0 else 1
    spare_nodes, achieved_availability = _minimum_spares(nodes, min_spares, target_availability)

    # Hot spares occupy the same fabric, but do not add to active goodput.
    raw_active_gpus = nodes * gpus
    raw_spare_gpus = spare_nodes * gpus
    total_raw_gpus = raw_active_gpus + raw_spare_gpus
    limit = validated_profile["scale_out"]["max_accelerators_per_fabric"]
    if total_raw_gpus > limit:
        raise ValueError(
            f"Refused: active + spare accelerators ({raw_active_gpus} + {raw_spare_gpus}) "
            f"exceed max_accelerators_per_fabric {limit}"
        )

    baseline_goodput = float(fabric_spec["baseline_goodput_ratio"])
    useful_cluster_gpus = round(raw_active_gpus * baseline_goodput, 4)

    price, without_reserve, with_reserve, overhead = _reserve_costs(
        raw_price, baseline_goodput, nodes, spare_nodes
    )
    reserve_overhead_pct = (spare_nodes / nodes) * 100.0

    # Spread spares round-robin across distinct failure domains.
    spare_placement_by_domain: dict[str, int] = {
        f"fd-{idx + 1}": 0 for idx in range(domains)
    }
    for i in range(spare_nodes):
        domain_name = f"fd-{(i % domains) + 1}"
        spare_placement_by_domain[domain_name] += 1

    distinct_domains_used = sum(1 for count in spare_placement_by_domain.values() if count > 0)
    max_spares_per_domain = max(spare_placement_by_domain.values())
    expected_distinct = min(spare_nodes, domains)
    domain_spread_compliant = (
        distinct_domains_used == expected_distinct
        and (spare_nodes < 2 or max_spares_per_domain < spare_nodes)
    )

    projected_ettr_reduction_pct = (
        (SIMULATED_COLD_ETTR_MINUTES - SIMULATED_HOTSWAP_ETTR_MINUTES)
        / SIMULATED_COLD_ETTR_MINUTES
    ) * 100.0

    return {
        "qualification_status": "SIMULATED",
        "fabric_assumptions_date": FABRIC_ASSUMPTIONS_DATE,
        "fabric_assumptions": {
            "single_coherent_fabric": True,
            "scale_out_fabric": fabric_key,
            **dict(fabric_spec),
        },
        "coherent_nodes": nodes,
        "spare_nodes": spare_nodes,
        "redundancy_scheme": f"N+{spare_nodes}",
        "gpus_per_node": gpus,
        "raw_active_gpus": raw_active_gpus,
        "raw_spare_gpus": raw_spare_gpus,
        "total_raw_gpus": total_raw_gpus,
        "useful_cluster_gpus": useful_cluster_gpus,
        "failure_domains": domains,
        "distinct_domains_used": distinct_domains_used,
        "max_spares_per_domain": max_spares_per_domain,
        "spare_placement_by_domain": spare_placement_by_domain,
        "domain_spread_compliant": domain_spread_compliant,
        "target_availability_nines": nines,
        "target_availability": round(target_availability, 8),
        "achieved_availability_simulated": round(achieved_availability, 8),
        "raw_price_per_gpu_hr": price,
        "effective_cost_per_useful_gpu_hr_without_reserve": without_reserve,
        "effective_cost_per_useful_gpu_hr_with_reserve": with_reserve,
        "reserve_overhead_per_useful_gpu_hr": overhead,
        "reserve_overhead_pct": round(reserve_overhead_pct, 4),
        "ettr_projection": {
            "qualification": "SIMULATED",
            "cold_ettr_minutes": SIMULATED_COLD_ETTR_MINUTES,
            "hotswap_ettr_minutes": SIMULATED_HOTSWAP_ETTR_MINUTES,
            "projected_ettr_reduction_pct": round(projected_ettr_reduction_pct, 2),
        },
    }


class HotSwapState(str, Enum):
    IDLE = "IDLE"
    DETECT = "DETECT"
    VERIFY_SPARE_FABRIC = "VERIFY_SPARE_FABRIC"
    CORDON_FAULTY = "CORDON_FAULTY"
    CHECKPOINT_DRAIN = "CHECKPOINT_DRAIN"
    PROMOTE_SPARE = "PROMOTE_SPARE"
    VERIFY_GOODPUT = "VERIFY_GOODPUT"
    COMPLETE = "COMPLETE"
    ROLLBACK = "ROLLBACK"


def _compute_receipt_hash(
    seq: int,
    timestamp_utc: str,
    from_state: str,
    to_state: str,
    outcome: str,
    details_json: str,
    prev_hash: str,
) -> str:
    payload = json.dumps(
        {
            "seq": seq,
            "timestamp_utc": timestamp_utc,
            "from_state": from_state,
            "to_state": to_state,
            "outcome": outcome,
            "details_json": details_json,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class StepReceipt:
    """Immutable SHA-256 hash-chained state-transition receipt."""

    seq: int
    timestamp_utc: str
    from_state: str
    to_state: str
    outcome: str
    details_json: str
    prev_hash: str
    receipt_hash: str


@dataclass(frozen=True)
class HotSwapResult:
    """Immutable outcome of a HotSwapStateMachine cutover execution."""

    qualification_status: str
    fabric_assumptions_date: str
    faulty_node_id: str
    spare_node_id: str
    final_state: HotSwapState
    succeeded: bool
    rolled_back: bool
    rollback_reason: str | None
    receipts: tuple[StepReceipt, ...]
    chain_valid: bool
    chain_head_hash: str


def verify_receipt_chain(receipts: Sequence[StepReceipt]) -> bool:
    """Verify monotonic sequence numbers, prev_hash links, and SHA-256 digests."""
    if not receipts:
        return False
    expected_prev = GENESIS_HASH
    for idx, receipt in enumerate(receipts, start=1):
        if receipt.seq != idx:
            return False
        if receipt.prev_hash != expected_prev:
            return False
        expected_hash = _compute_receipt_hash(
            seq=receipt.seq,
            timestamp_utc=receipt.timestamp_utc,
            from_state=receipt.from_state,
            to_state=receipt.to_state,
            outcome=receipt.outcome,
            details_json=receipt.details_json,
            prev_hash=receipt.prev_hash,
        )
        if receipt.receipt_hash != expected_hash:
            return False
        expected_prev = receipt.receipt_hash
    return True


class HotSwapStateMachine:
    """Deterministic fail-closed hot-swap cutover state machine.

    Normal path:
        DETECT -> VERIFY_SPARE_FABRIC -> CORDON_FAULTY -> CHECKPOINT_DRAIN
        -> PROMOTE_SPARE -> VERIFY_GOODPUT -> COMPLETE

    Fail-closed rollback path:
        Automatically transitions to ROLLBACK if the spare fails fabric/rail
        verification, checkpoint drain fails, or post-cutover goodput falls
        below min_goodput_threshold.
    """

    def __init__(self, cluster_id: str = "coherent-cluster-01") -> None:
        if not isinstance(cluster_id, str) or not cluster_id.strip():
            raise ValueError("cluster_id must be a non-empty string")
        self.cluster_id = cluster_id.strip()
        self._state: HotSwapState = HotSwapState.IDLE
        self._receipts: list[StepReceipt] = []

    @property
    def state(self) -> HotSwapState:
        return self._state

    @property
    def receipts(self) -> tuple[StepReceipt, ...]:
        return tuple(self._receipts)

    def _transition(
        self,
        to_state: HotSwapState,
        outcome: str,
        details: Mapping[str, Any],
    ) -> StepReceipt:
        seq = len(self._receipts) + 1
        prev_hash = self._receipts[-1].receipt_hash if self._receipts else GENESIS_HASH
        ts = datetime.now(timezone.utc).isoformat()
        details_json = json.dumps(dict(details), sort_keys=True, separators=(",", ":"))
        digest = _compute_receipt_hash(
            seq=seq,
            timestamp_utc=ts,
            from_state=self._state.value,
            to_state=to_state.value,
            outcome=outcome,
            details_json=details_json,
            prev_hash=prev_hash,
        )
        receipt = StepReceipt(
            seq=seq,
            timestamp_utc=ts,
            from_state=self._state.value,
            to_state=to_state.value,
            outcome=outcome,
            details_json=details_json,
            prev_hash=prev_hash,
            receipt_hash=digest,
        )
        self._receipts.append(receipt)
        self._state = to_state
        return receipt

    def execute_cutover(
        self,
        *,
        faulty_node_id: str,
        spare_node_id: str,
        single_coherent_fabric: bool = False,
        scale_out_fabric: str = "",
        spare_fabric_healthy: bool = False,
        spare_rail_link_gbps: float = 0.0,
        checkpoint_drain_ok: bool = False,
        post_cutover_goodput_ratio: float = 0.0,
        min_goodput_threshold: float = 0.85,
        fabric_profile: Mapping[str, Any] | None = None,
        sites: int = 1,
        accelerators: int = 8,
    ) -> HotSwapResult:
        """Execute a deterministic fail-closed hot-swap cutover."""
        if not isinstance(faulty_node_id, str) or not faulty_node_id.strip():
            raise ValueError("faulty_node_id must be a non-empty string")
        if not isinstance(spare_node_id, str) or not spare_node_id.strip():
            raise ValueError("spare_node_id must be a non-empty string")
        if faulty_node_id.strip() == spare_node_id.strip():
            raise ValueError("spare_node_id must be distinct from faulty_node_id")

        validated_profile = require_qualified_fabric(
            fabric_profile,
            accelerators=accelerators,
            sites=sites,
            single_fabric=single_coherent_fabric,
        )
        fabric_key, fabric_spec = _validate_coherent_fabric(
            single_coherent_fabric, scale_out_fabric
        )
        rail_gbps = _validate_finite_float(
            spare_rail_link_gbps, "spare_rail_link_gbps", allow_zero=True
        )
        post_goodput = _validate_finite_float(
            post_cutover_goodput_ratio,
            "post_cutover_goodput_ratio",
            allow_zero=True,
            max_value=1.0,
        )
        threshold = _validate_finite_float(
            min_goodput_threshold,
            "min_goodput_threshold",
            min_value=0.01,
            max_value=1.0,
        )
        if not isinstance(spare_fabric_healthy, bool):
            raise ValueError("spare_fabric_healthy must be a bool")
        if not isinstance(checkpoint_drain_ok, bool):
            raise ValueError("checkpoint_drain_ok must be a bool")

        # Reset machine state for this cutover run.
        self._state = HotSwapState.IDLE
        self._receipts = []
        required_bw = float(validated_profile["scale_out"]["bandwidth_gbps_per_accelerator"])

        # 1. DETECT
        self._transition(
            HotSwapState.DETECT,
            "OK",
            {
                "cluster_id": self.cluster_id,
                "faulty_node_id": faulty_node_id,
                "spare_node_id": spare_node_id,
                "scale_out_fabric": fabric_key,
                "qualification": "SIMULATED",
            },
        )

        # 2. VERIFY_SPARE_FABRIC
        fabric_ok = spare_fabric_healthy and (rail_gbps >= required_bw)
        self._transition(
            HotSwapState.VERIFY_SPARE_FABRIC,
            "OK" if fabric_ok else "FAILED",
            {
                "spare_node_id": spare_node_id,
                "spare_fabric_healthy": spare_fabric_healthy,
                "spare_rail_link_gbps": rail_gbps,
                "required_bw_gbps": required_bw,
            },
        )
        if not fabric_ok:
            reason = (
                f"Spare '{spare_node_id}' failed fabric/rail verification "
                f"(healthy={spare_fabric_healthy}, link_gbps={rail_gbps} < required={required_bw})"
            )
            self._transition(
                HotSwapState.ROLLBACK,
                "ROLLED_BACK",
                {"reason": reason, "action": "abort_before_cordon"},
            )
            return self._build_result(faulty_node_id, spare_node_id, False, True, reason)

        # 3. CORDON_FAULTY
        self._transition(
            HotSwapState.CORDON_FAULTY,
            "OK",
            {"faulty_node_id": faulty_node_id, "cordoned": True},
        )

        # 4. CHECKPOINT_DRAIN
        self._transition(
            HotSwapState.CHECKPOINT_DRAIN,
            "OK" if checkpoint_drain_ok else "FAILED",
            {"faulty_node_id": faulty_node_id, "checkpoint_drain_ok": checkpoint_drain_ok},
        )
        if not checkpoint_drain_ok:
            reason = f"Checkpoint drain failed for faulty node '{faulty_node_id}'"
            self._transition(
                HotSwapState.ROLLBACK,
                "ROLLED_BACK",
                {"reason": reason, "action": "uncordon_faulty_abort_promotion"},
            )
            return self._build_result(faulty_node_id, spare_node_id, False, True, reason)

        # 5. PROMOTE_SPARE
        self._transition(
            HotSwapState.PROMOTE_SPARE,
            "OK",
            {"spare_node_id": spare_node_id, "promoted": True},
        )

        # 6. VERIFY_GOODPUT
        goodput_ok = post_goodput >= threshold
        self._transition(
            HotSwapState.VERIFY_GOODPUT,
            "OK" if goodput_ok else "FAILED",
            {
                "post_cutover_goodput_ratio": post_goodput,
                "min_goodput_threshold": threshold,
            },
        )
        if not goodput_ok:
            reason = (
                f"Post-cutover goodput {post_goodput:.4f} below threshold "
                f"{threshold:.4f}; demoting spare '{spare_node_id}'"
            )
            self._transition(
                HotSwapState.ROLLBACK,
                "ROLLED_BACK",
                {"reason": reason, "action": "demote_spare_restore_previous_membership"},
            )
            return self._build_result(faulty_node_id, spare_node_id, False, True, reason)

        # 7. COMPLETE
        self._transition(
            HotSwapState.COMPLETE,
            "OK",
            {
                "active_replacement_node": spare_node_id,
                "retired_faulty_node": faulty_node_id,
                "verified_goodput_ratio": post_goodput,
                "qualification": "SIMULATED",
            },
        )
        return self._build_result(faulty_node_id, spare_node_id, True, False, None)

    def _build_result(
        self,
        faulty_node_id: str,
        spare_node_id: str,
        succeeded: bool,
        rolled_back: bool,
        rollback_reason: str | None,
    ) -> HotSwapResult:
        receipts = tuple(self._receipts)
        valid = verify_receipt_chain(receipts)
        head_hash = receipts[-1].receipt_hash if receipts else GENESIS_HASH
        return HotSwapResult(
            qualification_status="SIMULATED",
            fabric_assumptions_date=FABRIC_ASSUMPTIONS_DATE,
            faulty_node_id=faulty_node_id,
            spare_node_id=spare_node_id,
            final_state=self._state,
            succeeded=succeeded,
            rolled_back=rolled_back,
            rollback_reason=rollback_reason,
            receipts=receipts,
            chain_valid=valid,
            chain_head_hash=head_hash,
        )
