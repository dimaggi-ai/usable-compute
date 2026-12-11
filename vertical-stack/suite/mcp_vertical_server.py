#!/usr/bin/env python3
"""Unified MCP JSON-RPC 2.0 stdio server for the DIMAGGI Vertically Integrated Stack.

Exposes agent-callable tools (designed to sit behind Tool Guard / tg-mcp-gateway):
  1. size_hotswap_reserve     (DIMAGGI Reserve — requires explicit fabric-qualification/v1 profile)
  2. run_dispatch_benchmark   (DIMAGGI Dispatch — KV-cache & fabric-aware dynamic load balancer)
  3. inspect_stack_catalog    (Product catalog & delegation metadata; TPM delegates to the Token Factory engine (separate, internal))
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, is_dataclass
from typing import Any

VS_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for sub in ("", "reserve", "dispatch", "fabricops"):
    p = os.path.join(VS_ROOT, sub) if sub else VS_ROOT
    if p not in sys.path:
        sys.path.insert(0, p)

from dynamic_router import simulate_workload_vs_round_robin
from hotswap_controller import size_hotswap_pool

TOOLS = [
    {
        "name": "size_hotswap_reserve",
        "description": (
            "Size an N+K hot-swap spare pool across failure domains inside a "
            "fabric-qualification/v1 coherent fabric and compute reserve overhead per useful GPU-hour (SIMULATED)."
        ),
        "inputSchema": {
            "type": "object",
            "required": [
                "coherent_nodes",
                "gpus_per_node",
                "target_availability_nines",
                "failure_domains",
                "single_coherent_fabric",
                "scale_out_fabric",
                "raw_price_per_gpu_hr",
                "fabric_profile",
            ],
            "properties": {
                "coherent_nodes": {"type": "integer"},
                "gpus_per_node": {"type": "integer"},
                "target_availability_nines": {"type": "number"},
                "failure_domains": {"type": "integer"},
                "single_coherent_fabric": {"type": "boolean"},
                "scale_out_fabric": {"type": "string"},
                "raw_price_per_gpu_hr": {"type": "number"},
                "fabric_profile": {"type": "object"},
                "sites": {"type": "integer", "default": 1},
            },
        },
    },
    {
        "name": "run_dispatch_benchmark",
        "description": "Run DIMAGGI Dispatch (KV-cache & fabric-aware dynamic load balancer) vs naive round-robin on synthetic multi-turn inference traffic (SIMULATED).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "num_requests": {"type": "integer", "default": 200},
                "seed": {"type": "integer", "default": 42},
            },
        },
    },
    {
        "name": "inspect_stack_catalog",
        "description": "Return DIMAGGI vertical-stack component catalog, fabric-qualification/v1 enforcement status, and Token Factory delegation pointer.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _serialize(obj: Any) -> Any:
    if is_dataclass(obj):
        return asdict(obj)
    return obj


def handle_rpc(req: dict[str, Any]) -> dict[str, Any]:
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2026-07-28",
                "serverInfo": {"name": "dimaggi-vertical-stack", "version": "1.1.0"},
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "size_hotswap_reserve":
                res = size_hotswap_pool(
                    coherent_nodes=int(args["coherent_nodes"]),
                    gpus_per_node=int(args["gpus_per_node"]),
                    target_availability_nines=float(args["target_availability_nines"]),
                    failure_domains=int(args["failure_domains"]),
                    single_coherent_fabric=bool(args.get("single_coherent_fabric", False)),
                    scale_out_fabric=str(args.get("scale_out_fabric", "")),
                    raw_price_per_gpu_hr=float(args["raw_price_per_gpu_hr"]),
                    fabric_profile=args.get("fabric_profile"),
                    sites=int(args.get("sites", 1)),
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(_serialize(res))}], "isError": False},
                }

            if name == "run_dispatch_benchmark":
                res = simulate_workload_vs_round_robin(
                    num_requests=int(args.get("num_requests", 200)),
                    seed=int(args.get("seed", 42)),
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(_serialize(res))}], "isError": False},
                }

            if name == "inspect_stack_catalog":
                catalog = {
                    "evidence_class": "SIMULATED",
                    "fabric_qualification_schema": "fabric-qualification/v1",
                    "components": ["reserve", "fabricops", "dispatch"],
                    "delegated": {
                        "token_factory_tpm": "the Token Factory engine (separate, internal)",
                    },
                }
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(catalog)}], "isError": False},
                }

            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"unknown tool: {name!r}"}}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"REFUSED: {exc}"}], "isError": True}}

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method!r}"}}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        sys.stdout.write(json.dumps(handle_rpc(req)) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
