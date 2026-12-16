#!/usr/bin/env python3
"""Read-only inventory of fabric and topology parameters in portfolio member checkouts.

Usage: scan_fabric_params.py <dir-containing-member-clones> <out.json>
It runs `git ls-files` in each clone and greps tracked source, config and doc
files for fabric terms. It reports file:line hits per repository, and whether
each hit looks like a literal numeric value (hard-coded) or a named parameter.
Nothing is written into the scanned clones. Stdlib only.
"""
import json, re, subprocess, sys
from pathlib import Path

MEMBERS = ["usable-compute", "scheduler-vs-more-gpus", "network-vs-more-gpus", "reliability-economics",
           "ai-cluster-chaos-fidelity", "slice-packer-torus", "span-contract", "optical-circuit-intent",
           "compute-power-placement", "governed-autonomy", "airan-neocloud-resiliency",
           "edge-continuum-placement", "cooling-pue-ladder"]
TERMS = re.compile(r"(nvlink|nvswitch|infiniband|\broce\b|ultra ethernet|ualink|\bici\b|scale[-_ ]?up|scale[-_ ]?out|"
                   r"oversubscri|bisection|\bnic\b|nic_bw|_gbps|gb/s|tb/s|\btorus\b|fat[-_ ]?tree|dragonfly|"
                   r"interconnect|fabric|pod_size|rail)", re.I)
NUM = re.compile(r"[:=]\s*-?\d+(\.\d+)?(e[+-]?\d+)?\b")
EXT = {".py", ".yaml", ".yml", ".json", ".toml", ".md", ".go", ".js", ".ts"}
SKIP = re.compile(r"^(results|figures|paper|assets|article|docs/img|data)/|\.min\.|package-lock|evidence\.json$")

def scan(repo: Path):
    files = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "ls-files"], capture_output=True, text=True).stdout.split()
    sha = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    hits = []
    for f in files:
        p = repo / f
        if p.suffix not in EXT or SKIP.search(f) or not p.is_file() or p.stat().st_size > 400_000:
            continue
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if TERMS.search(line):
                code = p.suffix in {".py", ".yaml", ".yml", ".json", ".toml", ".go", ".js", ".ts"}
                hits.append({"file": f, "line": n, "kind": "code/config" if code else "doc",
                             "literal_numeric": bool(code and NUM.search(line)), "text": line.strip()[:160]})
    code_hits = [h for h in hits if h["kind"] == "code/config"]
    return {"repository": repo.name, "sha": sha, "hits_total": len(hits), "code_config_hits": len(code_hits),
            "literal_numeric_hits": sum(h["literal_numeric"] for h in code_hits),
            "files_with_code_hits": sorted({h["file"] for h in code_hits}), "hits": hits}

if __name__ == "__main__":
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    rows = [scan(root / m) for m in MEMBERS if (root / m / ".git").exists()]
    Path(out).write_text(json.dumps({"schema": "fabric-inventory/v1", "method": __doc__.strip().splitlines()[0], "members": rows}, indent=1) + "\n")
    for r in rows:
        print(f"{r['repository']:28} {r['sha'][:8]} code/config {r['code_config_hits']:4} literal {r['literal_numeric_hits']:4} files {len(r['files_with_code_hits'])}")
