#!/usr/bin/env python3
"""Build a self-contained, zero-CDN DIMAGGI Coherent-Cluster Qualification Dashboard.

Uses the approved DIMAGGI star mark (shared-mark-dark.svg), never logo.png.
Displays all dry-run scenarios, calibration residuals, and multi-currency cost per useful GPU-hour.
"""

from __future__ import annotations

from pathlib import Path
import json
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for sub in ("measurement-kit", "decision-fabric-bridge"):
    p = os.path.join(ROOT, sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from collector import DRY_RUN_SCENARIOS, run_dry_run
from pricing_engine import FX_RATES_2026_12_08


def build_dashboard(out_html: str) -> str:
    rows = []
    with tempfile.TemporaryDirectory() as td:
        for name in sorted(DRY_RUN_SCENARIOS):
            claim = run_dry_run(name, os.path.join(td, name), as_of="2026-12-08")
            rows.append(claim)

    cal_path = os.path.join(ROOT, "calibration", "calibration_report.json")
    cal_data = json.loads(Path(cal_path).read_text(encoding="utf-8")) if os.path.isfile(cal_path) else {"results": []}

    svg_path = os.path.join(os.path.dirname(__file__), "assets", "shared-mark-dark.svg")
    star_svg = Path(svg_path).read_text(encoding="utf-8") if os.path.isfile(svg_path) else ""

    # Only project the original rows. The legacy summary label is not an evidence class.
    payload_json = json.dumps({"clusters": rows, "calibration": {"results": cal_data.get("results", [])},
                               "fx": FX_RATES_2026_12_08})
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DIMAGGI AI — Coherent-Cluster Qualification Dashboard</title>
<style>
  :root {{ --bg:#0b1220; --card:#121c2f; --border:#23324d; --text:#e6edf7; --muted:#93a4bf; --ok:#22c55e; --warn:#f59e0b; --bad:#ef4444; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
  header {{ display:flex; align-items:center; justify-content:space-between; padding:18px 28px; border-bottom:1px solid var(--border); background:#0d1628; }}
  .brand {{ display:flex; align-items:center; gap:12px; font-weight:700; letter-spacing:.04em; }}
  .brand svg {{ width:28px; height:28px; }}
  .badge {{ font-size:12px; padding:3px 9px; border-radius:999px; font-weight:600; }}
  .QUALIFIED {{ background:#14532d; color:#86efac; }}
  .DEGRADED {{ background:#78350f; color:#fde68a; }}
  .REFUSED {{ background:#7f1d1d; color:#fca5a5; }}
  main {{ max-width:1180px; margin:0 auto; padding:24px; }}
  .controls {{ display:flex; gap:12px; align-items:center; margin-bottom:18px; }}
  select {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:6px 10px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:16px; margin-bottom:28px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .card h3 {{ margin:0 0 8px 0; font-size:15px; }}
  .metric {{ font-size:24px; font-weight:700; color:var(--accent); margin:6px 0; }}
  .sub {{ font-size:12px; color:var(--muted); }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:10px; overflow:hidden; margin-bottom:24px; }}
  th, td {{ padding:10px 12px; border-bottom:1px solid var(--border); text-align:left; font-size:13px; }}
  th {{ color:var(--muted); font-weight:600; background:#0f192d; }}
  footer {{ text-align:center; color:var(--muted); font-size:12px; padding:20px; border-top:1px solid var(--border); }}
</style>
</head>
<body>
<header>
  <div class="brand">{star_svg}<span>DIMAGGI AI — COHERENT-CLUSTER QUALIFICATION</span></div>
  <div class="sub">SIMULATED &middot; Offline previews only &middot; No hardware observations</div>
</header>
<main id="main-content">
  <div class="controls">
    <label for="currency">Display Currency (FX as of 2026-12-08):</label>
    <select id="currency"><option value="USD">USD</option><option value="EUR">EUR</option><option value="GBP">GBP</option><option value="AED">AED</option></select>
  </div>
  <h2>Simulated cluster capacity and cost</h2>
  <div id="cards" class="grid"></div>
  <h2>Frozen calibration residuals (pre-registered &le; 15% band)</h2>
  <p>Both MFU estimates miss the band. The ETTR anchor is the lower boundary of a reported range.
     These comparisons use external reference values and simulated predictions.</p>
  <table>
    <thead><tr><th>Anchor</th><th>Model</th><th>Metric</th><th>Reference</th><th>Simulated</th><th>Residual</th><th>Rel. Error</th><th>Status</th></tr></thead>
    <tbody id="cal-body"></tbody>
  </table>
</main>
<footer>DIMAGGI AI &middot; Coherent Clusters Standard (2026-12-07) &middot; Simulated/dry-run fixtures are not production guarantees.</footer>
<script>
const DATA = {payload_json};
function render() {{
  const cur = document.getElementById('currency').value;
  const fx = DATA.fx[cur] || 1.0;
  const cards = document.getElementById('cards');
  cards.innerHTML = '';
  for (const c of DATA.clusters) {{
    const cs = c.capacity_summary;
    const div = document.createElement('div');
    div.className = 'card';
    if (c.verdict.status === 'REFUSED' || !cs) {{
      div.textContent = c.cluster_identity.cluster_name + ' · SIMULATED · REFUSED — ' + c.verdict.reasons.join(' · ');
      cards.appendChild(div);
      continue;
    }}
    const rawP = (cs.raw_price_per_accel_hour * fx).toFixed(2);
    const useP = cs.cost_per_useful_accel_hour ? (cs.cost_per_useful_accel_hour * fx).toFixed(2) : 'REFUSED';
    div.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center">
        <h3>${{c.cluster_identity.cluster_name}}</h3>
        <span class="badge ${{c.verdict.status}}">${{c.verdict.status}}</span>
      </div>
      <div class="sub">SIMULATED &middot; ${{c.cluster_identity.raw_accelerators}} &times; ${{c.cluster_identity.accelerator_model}} (${{c.scale_out.fabric_type}})</div>
      <div class="metric">${{cur}} ${{useP}} <span class="sub">/ useful GPU-hr</span></div>
      <div class="sub">Raw sticker: ${{cur}} ${{rawP}}/hr &middot; Goodput: ${{(cs.effective_goodput_factor*100).toFixed(0)}}% &middot; Useful GPUs: ${{cs.useful_accelerators}}</div>
      <div class="sub" style="margin-top:8px">${{c.verdict.reasons.join(' · ')}}</div>
    `;
    cards.appendChild(div);
  }}
  const tb = document.getElementById('cal-body');
  tb.innerHTML = '';
  for (const r of (DATA.calibration.results || [])) {{
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${{r.id}}</td><td>${{r.model_target}}</td><td>${{r.metric}}</td><td>${{r.measured.toFixed(4)}}</td><td>${{r.predicted.toFixed(4)}}</td><td>${{r.signed_residual >= 0 ? '+' : ''}}${{r.signed_residual.toFixed(4)}}</td><td>${{(r.relative_error*100).toFixed(2)}}%</td><td><span class="badge ${{r.within_pre_registered_band ? 'QUALIFIED' : 'REFUSED'}}">${{r.within_pre_registered_band ? 'PASS' : 'FAIL'}}</span></td>`;
    tb.appendChild(tr);
  }}
}}
document.getElementById('currency').addEventListener('change', render);
render();
</script>
</body>
</html>
"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(page)
    return out_html


if __name__ == "__main__":
    target = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard", "index.html")
    print("WROTE", build_dashboard(target))
