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
            "additionalProperties": False,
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


_RESERVE_SCHEMA = next(tool["inputSchema"] for tool in TOOLS if tool["name"] == "size_hotswap_reserve")
_JSON_TYPES = {
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "string": (str,),
    "object": (dict,),
}


def _reserve_plan(args: Any) -> dict[str, Any]:
    """Validate the wire types and let Reserve check the original values and ranges."""
    if not isinstance(args, dict):
        raise ValueError("reserve arguments must be an object")
    fields = _RESERVE_SCHEMA["properties"]
    if args.keys() - fields.keys():
        raise ValueError("unknown reserve argument")
    for key in _RESERVE_SCHEMA["required"]:
        if key not in args:
            raise ValueError(f"missing reserve argument: {key}")
    for key, value in args.items():
        expected = fields[key]["type"]
        # Exact types matter. bool is a subclass of int, and bool("false") is True.
        if type(value) not in _JSON_TYPES[expected]:
            raise ValueError(f"{key} must have JSON type {expected}")
    return size_hotswap_pool(**args)


def handle_rpc(req: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params", {})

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
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "invalid tool parameters"}}
        name = params.get("name")
        args = params.get("arguments", {})
        try:
            if name == "size_hotswap_reserve":
                res = _reserve_plan(args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(_serialize(res), allow_nan=False)}], "isError": False},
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


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Preserve the caller's declarations by refusing ambiguous JSON objects."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle_rpc(req)
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
