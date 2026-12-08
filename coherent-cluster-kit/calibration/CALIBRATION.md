# Free Calibration Report (Predicted vs. Published Measured Anchors)

- **Pre-registered acceptance band:** `<= 15.0%` relative error (no retroactive tuning).
- **All anchors within band:** `False`

| Anchor | Model | Metric | Measured | Predicted | Residual | Rel. Error | Pass? |
|---|---|---|---:|---:|---:|---:|---|
| `llama3-16k-ettr` | `reliability-economics@16ff30c8` | `ettr` | 0.9000 | 0.7753 | -0.1247 | 13.86% | PASS |
| `llama3-16k-mfu` | `network-vs-more-gpus@59b1d716` | `mfu` | 0.4050 | 0.5029 | +0.0979 | 24.17% | FAIL |
| `llama3-8k-mfu` | `network-vs-more-gpus@59b1d716` | `mfu` | 0.4200 | 0.5326 | +0.1126 | 26.81% | FAIL |

Residuals are published verbatim. Calibration against published papers does not replace direct Level-1/Level-2 cluster measurements.
