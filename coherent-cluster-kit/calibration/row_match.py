"""Retrospective sensitivity analysis. The original calibration outputs are read-only."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = "fa7630b3ad73433bb19c552a159d76c36bf1a03c"
SOURCE = "https://arxiv.org/pdf/2407.21783v3"
CONFIGS = {
    "8k": (0.43, "e6657e3d619b23fad2bae4c9b136967264404a6bb7b06621fe3611ff237a5d19"),
    "16k": (0.41, "b11db91d55ffe9a7694a8a6e1bedafb06bcee750033cd6ebff94a340042fbc4a"),
}


def _pinned(path, sha):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError(f"{path.name} changed since the row-match plan")
    return data


def compare(network_repo: Path) -> dict:
    original = json.loads(_pinned(HERE / "calibration_report.json",
                                  "aba38a453f8bf6f2f0697baf3ce1d5f5e85cda6b1062fa7436af1752c6f309e7"))
    _pinned(HERE / "anchors.json", "de976826aa08d43b024caf70c37ba04d9818cd69b5b4c274db15c173e652b74a")
    for size, (_, sha) in CONFIGS.items():
        _pinned(network_repo / "configs" / "scenarios" / f"llama3_405b_{size}.yaml", sha)
    predictions = {row["id"]: row["predicted"] for row in original["results"]}
    band = original["pre_registered_max_relative_error"]
    rows = []
    for size, (external, _) in CONFIGS.items():
        name = f"llama3-{size}-mfu"
        predicted = predictions[name]
        residual = predicted - external
        error = abs(residual) / external
        rows.append({"scenario": name, "external_mfu": external, "simulated_mfu": predicted,
                     "signed_residual": round(residual, 6), "absolute_relative_error": round(error, 6),
                     "inside_original_band": error <= band})
    ettr = predictions["llama3-16k-ettr"]
    return {
        "plan": PLAN, "source": SOURCE, "evidence_class": "SIMULATED",
        "scope": "retrospective sensitivity of frozen predictions against external data",
        "original_band": band, "matched": rows,
        "unmatched": {"gpus": 16384, "sequence_length": 131072, "external_mfu": 0.38,
                      "simulated_mfu": None, "reason": "no matching long-context scenario"},
        # For 0 < prediction < 0.9, 1 - prediction / actual increases with actual.
        "ettr": {"simulated": ettr, "external_range": "(0.90, 1]",
                 "relative_error_open_lower": round(1 - ettr / 0.90, 6),
                 "relative_error_upper": round(1 - ettr, 6),
                 "largest_actual_inside_band": round(ettr / (1 - band), 6)},
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("network_repo", type=Path)
    print(json.dumps(compare(parser.parse_args().network_repo), indent=2))
