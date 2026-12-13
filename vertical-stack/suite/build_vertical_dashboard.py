#!/usr/bin/env python3
"""Build a zero-CDN interactive executive dashboard for the DIMAGGI Vertically Integrated Stack.

Uses approved DIMAGGI star mark (shared-mark-dark.svg), never logo.png.
Token Factory (TPM) delegates to the Token Factory engine (separate, internal).
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, is_dataclass

VS_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for sub in ("", "reserve", "dispatch"):
    p = os.path.join(VS_ROOT, sub) if sub else VS_ROOT
    if p not in sys.path:
        sys.path.insert(0, p)

from dynamic_router import simulate_workload_vs_round_robin
from fabric_qualification import make_reference_fabric_profile
from hotswap_controller import size_hotswap_pool


def _ser(x):
    return asdict(x) if is_dataclass(x) else x


def build_vertical_dashboard(out_html: str) -> str:
    fabric_profile = make_reference_fabric_profile(
        "dashboard-hgx-h200-ndr-400g",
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

    svg_path = os.path.join(os.path.dirname(__file__), "assets", "shared-mark-dark.svg")
    with open(svg_path, "r", encoding="utf-8") as f:
        star_svg = f.read()

    # Keep the model outputs intact. Only the card formats the price for display.
    data = json.dumps({"reserve": reserve, "dispatch": dispatch})
    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DIMAGGI AI — Vertically Integrated Infrastructure Stack</title>
<style>
  :root {{ --bg:#09111f; --card:#111c30; --border:#233352; --text:#e6edf7; --muted:#93a4bf; --accent:#38bdf8; --ok:#22c55e; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
  header {{ display:flex; align-items:center; justify-content:space-between; padding:18px 28px; border-bottom:1px solid var(--border); background:#0c1526; }}
  .brand {{ display:flex; align-items:center; gap:12px; font-weight:700; letter-spacing:.04em; }}
  .brand svg {{ width:28px; height:28px; }}
  main {{ max-width:1180px; margin:0 auto; padding:24px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:16px; margin-bottom:24px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .card h3 {{ margin:0 0 8px 0; font-size:15px; color:var(--accent); }}
  .big {{ font-size:24px; font-weight:700; margin:6px 0; }}
  .sub {{ font-size:12px; color:var(--muted); }}
  footer {{ text-align:center; color:var(--muted); font-size:12px; padding:18px; border-top:1px solid var(--border); }}
</style>
</head>
<body>
<header>
  <div class="brand">{star_svg}<span>DIMAGGI AI — VERTICALLY INTEGRATED STACK</span></div>
  <div class="sub">Maturity: M2 (Verified Offline Contracts) &middot; Evidence: SIMULATED &middot; Schema: fabric-qualification/v1</div>
</header>
<main id="main-content">
  <h2>SIMULATED · Coherent cluster summary</h2>
  <div id="cards" class="grid"></div>
</main>
<footer>DIMAGGI AI &middot; Coherent Clusters Standard (fabric-qualification/v1, 2026-12-10) &middot; Simulated outputs are not production guarantees.</footer>
<script>
const D = {data};
const cards = [
  {{
    title: "L2 · DIMAGGI Reserve (Hot-Swap Pool)",
    big: `${{D.reserve.spare_nodes}} hot spares · ${{D.reserve.coherent_nodes}} active nodes`,
    sub: `Reserve overhead: $${{D.reserve.reserve_overhead_per_useful_gpu_hr.toFixed(6)}}/useful GPU-hr · Spares in ${{D.reserve.distinct_domains_used}} of ${{D.reserve.failure_domains}} failure domains`
  }},
  {{
    title: "L4 · DIMAGGI Dispatch (KV-Cache + Fabric Router)",
    big: `-${{D.dispatch.deltas.p99_ttft_reduction_pct.toFixed(1)}}% p99 TTFT`,
    sub: `Goodput +${{D.dispatch.deltas.goodput_delta_pct.toFixed(1)}}% vs Round-Robin · Refused pod routes: ${{D.dispatch.dispatch.refused_pod_routes}}`
  }},
  {{
    title: "L5 · Token Factory (Delegated)",
    big: "No estimate in this run",
    sub: "Use the Token Factory engine (separate, internal) for tokens per minute and lease-versus-own comparisons."
  }}
];
const root = document.getElementById('cards');
for (const c of cards) {{
  const el = document.createElement('div');
  el.className = 'card';
  el.innerHTML = `<h3>${{c.title}}</h3><div class="big">${{c.big}}</div><div class="sub">${{c.sub}}</div>`;
  root.appendChild(el);
}}
</script>
</body>
</html>
"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(html_doc)
    return out_html


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(out_html)) if "out_html" in locals() else os.path.dirname(os.path.abspath(__file__)), "dashboard", "index.html")
    print("WROTE", build_vertical_dashboard(out))
