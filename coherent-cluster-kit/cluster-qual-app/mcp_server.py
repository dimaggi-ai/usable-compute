#!/usr/bin/env python3
"""Typed MCP JSON-RPC 2.0 stdio server for DIMAGGI Coherent-Cluster Qualification.

Exposes three agent-callable tools (designed to run behind tg-mcp-gateway / Tool Guard):
  1. qualify_fabric        — Validate a fabric-qualification/v1.1 claim fail-closed
  2. price_coherent_cluster — Compute cost per useful accelerator-hour (refuses unqualified fabrics)
  3. export_k8s_topology   — Emit Kubernetes v1.34 DRA + Kueue Topology YAML (QUALIFIED only)
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from typing import Any

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for sub in ("measurement-kit", "decision-fabric-bridge"):
    p = os.path.join(ROOT, sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from fabric_validator import validate_claim
from k8s_dra_kueue_export import export_k8s_manifests
from pricing_engine import price_coherent_cluster

TOOLS = [
    {
        "name": "qualify_fabric",
        "description": "Validate a canonical v1 contract or preview a SIMULATED kit scenario across scale-up, scale-out (IB/RoCE/UE), congestion, rail affinity, thermal throttling, and checkpoint-storage bandwidth.",
        "inputSchema": {
            "type": "object",
            "required": ["claim"],
            "properties": {
                "claim": {"type": "object", "description": "canonical v1 claim or simulated kit scenario"}
            },
        },
    },
    {
        "name": "price_coherent_cluster",
        "description": "Compute cluster-level goodput, cost per useful accelerator-hour, and monthly stranded fabric tax in USD/EUR/GBP/AED. Refuses unqualified or multi-site fabrics.",
        "inputSchema": {
            "type": "object",
            "required": ["claim"],
            "properties": {
                "claim": {"type": "object"},
                "target_currency": {"type": "string", "enum": ["USD", "EUR", "GBP", "AED"], "default": "USD"},
                "allow_degraded": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "export_k8s_topology",
        "description": "Preview SIMULATED Kubernetes v1.34 GA DRA DeviceClass/ResourceClaimTemplate and Kueue Topology CRD manifests for a QUALIFIED coherent cluster.",
        "inputSchema": {
            "type": "object",
            "required": ["claim"],
            "properties": {
                "claim": {"type": "object"},
                "namespace": {"type": "string", "default": "ai-training"},
            },
        },
    },
]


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
                "serverInfo": {"name": "dimaggi-cluster-qual", "version": "1.1.0"},
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        if (not isinstance(params, dict) or not isinstance(params.get("name"), str)
                or not isinstance(params.get("arguments", {}), dict)):
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32602, "message": "expected a tool name and object arguments"}}
        name = params["name"]
        args = params.get("arguments", {})
        try:
            if name == "qualify_fabric":
                res = validate_claim(args.get("claim"))
                payload = asdict(res) | {"ok_for_admission": res.ok_for_admission}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload)}],
                        "isError": res.status == "REFUSED",
                    },
                }
            if name == "price_coherent_cluster":
                quote = price_coherent_cluster(
                    args.get("claim"),
                    target_currency=args.get("target_currency", "USD"),
                    allow_degraded=args.get("allow_degraded", False),
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(asdict(quote))}], "isError": False},
                }
            if name == "export_k8s_topology":
                yaml_text = export_k8s_manifests(args.get("claim"), namespace=args.get("namespace", "ai-training"))
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": yaml_text}], "isError": False},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"unknown tool: {name!r}"},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"REFUSED: {exc}"}], "isError": True},
            }

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method!r}"}}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except (ValueError, RecursionError):
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid JSON"}}
        else:
            resp = handle_rpc(req)
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
