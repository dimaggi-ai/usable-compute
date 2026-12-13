#!/usr/bin/env python3
"""Fabric-Qualified Pricing & Lifecycle Engine (bridge for fabric-qualified pricing, NEON-015).

Refuses raw accelerator counts without a passing fabric-qualification/v1.1 claim.
Reports cluster-level useful capacity (goodput and cost per useful accelerator-hour)
alongside raw counts, with dated multi-currency FX (USD/EUR/GBP/AED).
"""

from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass
from typing import Any

KIT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "measurement-kit"))
if KIT_DIR not in sys.path:
    sys.path.insert(0, KIT_DIR)

from fabric_validator import validate_claim

# Dated indicative FX table (as of 2026-12-08, USD base)
FX_RATES_2026_12_08: dict[str, float] = {
    "USD": 1.0,
    "EUR": 0.92,
    "GBP": 0.79,
    "AED": 3.6725,
}


@dataclass(frozen=True)
class FabricPricingQuote:
    claim_id: str
    evidence_class: str
    verdict_status: str
    currency: str
    fx_as_of_date: str
    raw_accelerators: int
    effective_goodput_factor: float
    useful_accelerators: float
    raw_price_per_accel_hour: float
    cost_per_useful_accel_hour: float
    monthly_raw_spend: float
    monthly_stranded_fabric_tax: float


def price_coherent_cluster(
    claim: dict[str, Any],
    target_currency: str = "USD",
    hours_per_month: float = 730.0,
    allow_degraded: bool = False,
    *, log_dir: str | None = None,
) -> FabricPricingQuote:
    """Compute fabric-qualified unit economics; fail closed on REFUSED/unqualified claims."""
    if type(allow_degraded) is not bool:
        raise ValueError("allow_degraded must be a boolean")
    if type(hours_per_month) not in (int, float) or not 0 < hours_per_month <= 10 ** 15:
        raise ValueError("hours_per_month must be finite and > 0")
    if not isinstance(target_currency, str) or target_currency not in FX_RATES_2026_12_08:
        raise ValueError(f"unsupported currency {target_currency!r}; supported: {sorted(FX_RATES_2026_12_08)}")

    res = validate_claim(claim, log_dir=log_dir)
    if res.status not in ("QUALIFIED", "DEGRADED"):
        raise ValueError(f"pricing refused — no qualifying coherent fabric: {'; '.join(res.reasons)}")
    if res.status == "DEGRADED" and not allow_degraded:
        raise ValueError(f"pricing refused — fabric is DEGRADED (set allow_degraded=True to price with penalty): {'; '.join(res.reasons)}")

    cs = claim["capacity_summary"]
    src_curr = cs["currency"]
    if src_curr not in FX_RATES_2026_12_08:
        raise ValueError(f"unsupported source currency {src_curr!r}")

    fx_factor = FX_RATES_2026_12_08[target_currency] / FX_RATES_2026_12_08[src_curr]
    raw_acc = int(cs["raw_accelerators"])
    egf = float(cs["effective_goodput_factor"])
    if egf <= 0.0:
        raise ValueError("effective_goodput_factor must be > 0 to price useful capacity")

    raw_price = float(cs["raw_price_per_accel_hour"]) * fx_factor
    useful_acc = raw_acc * egf
    useful_cost = raw_price / egf
    monthly_raw = raw_acc * raw_price * hours_per_month
    monthly_stranded = monthly_raw * (1.0 - egf)

    if not all(math.isfinite(v) for v in (useful_cost, monthly_raw, monthly_stranded)):
        raise ValueError("non-finite simulated price")
    return FabricPricingQuote(
        claim_id=claim["claim_id"],
        evidence_class=res.evidence_class,
        verdict_status=res.status,
        currency=target_currency,
        fx_as_of_date="2026-12-08",
        raw_accelerators=raw_acc,
        effective_goodput_factor=round(egf, 4),
        useful_accelerators=round(useful_acc, 2),
        raw_price_per_accel_hour=round(raw_price, 4),
        cost_per_useful_accel_hour=round(useful_cost, 4),
        monthly_raw_spend=round(monthly_raw, 2),
        monthly_stranded_fabric_tax=round(monthly_stranded, 2),
    )
