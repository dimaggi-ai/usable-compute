#!/usr/bin/env python3
"""Turnkey single-command CLI for the DIMAGGI Vertically Integrated Stack.

Note: Token Factory (TPM dissection & Lease vs. Own) delegates to
the Token Factory engine (separate, internal) under the one-writer rule.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, is_dataclass

HERE = os.path.dirname(os.path.abspath(__file__))
for sub in ("", "reserve", "fabricops", "dispatch", "suite"):
    p = os.path.join(HERE, sub) if sub else HERE
    if p not in sys.path:
        sys.path.insert(0, p)

from dynamic_router import simulate_workload_vs_round_robin
from fabric_qualification import make_reference_fabric_profile
from hotswap_controller import size_hotswap_pool


def _ser(obj):
    return asdict(obj) if is_dataclass(obj) else obj


def run_demo() -> dict:
    fabric_profile = make_reference_fabric_profile(
        "demo-hgx-h200-ndr-400g",
        scale_out_technology="infiniband_ndr",
        scale_out_bw_gbps=400.0,
    )
    reserve = _ser(
        size_hotswap_pool(
            coherent_nodes=16,
            gpus_per_node=8,
            target_availability_nines=3.5,
            failure_domains=4,
            single_coherent_fabric=True,
            scale_out_fabric="infiniband_ndr",
            raw_price_per_gpu_hr=3.19,
            fabric_profile=fabric_profile,
        )
    )
    dispatch = _ser(simulate_workload_vs_round_robin(num_requests=200, seed=42))
    return {
        "evidence_class": "SIMULATED",
        "reserve": reserve,
        "dispatch_deltas": dispatch["deltas"],
        "token_factory_delegation": {
            "owner_repo": "the Token Factory engine (separate, internal)",
            "note": "TPM dissection and Lease vs. Own delegate to the Token Factory engine (separate, internal).",
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="DIMAGGI Vertically Integrated AI Infrastructure Stack CLI")
    ap.add_argument("command", choices=["demo"], help="Run turnkey end-to-end vertically integrated stack demo")
    args = ap.parse_args()
    if args.command == "demo":
        print(json.dumps(run_demo(), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
