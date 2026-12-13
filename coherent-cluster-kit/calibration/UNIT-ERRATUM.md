# Calibration unit correction · 13 December 2026

[S] The two network rows in the [archived v1 report](https://github.com/dimaggi-ai/usable-compute/blob/e62e1b6f7f21d94ccc41eb87dbcc77b3c2776778/coherent-cluster-kit/calibration/calibration_report.json#L21-L55)
put productive accelerator-seconds in `model_diagnostics.productive_fraction`.
The [pinned capacity ledger](https://github.com/dimaggi-ai/network-vs-more-gpus/blob/59b1d716343d537f26d2ef9a2308e6374bb02e8b/src/netcap/accounting.py#L47-L91)
defines total paid accelerator-seconds as pool size times window duration in seconds.

[S] The [v2 replay](run_calibration.py) divides unrounded productive time by
that total. The table shows the historical numerator at v1 precision and
the unitless fraction rounded to eight decimal places.

| Anchor | V1 productive accelerator-seconds | Total accelerator-seconds | V2 productive fraction |
|---|---:|---:|---:|
| llama3-16k-mfu | 52,170,910,650.5978 | 78,736,665,600 | 0.66259995 |
| llama3-8k-mfu | 28,884,397,926.3510 | 39,368,332,800 | 0.73369624 |

[S] In `dimaggi-calibration-report/v2`, the four time fields are
`productive_accelerator_seconds`, `total_accelerator_seconds`,
`blocked_comm_accelerator_seconds` and `blocked_bubble_accelerator_seconds`.
The last two replace `blocked_comm` and `blocked_bubble` and cover selected
losses only. The productive fraction and model FLOPs utilization (MFU)
have different denominators.

[S] With the [pinned sibling checkouts](../README.md) and
`DIMAGGI_INFRA_REPOS_BASE` set, run these commands from `coherent-cluster-kit/`.

```sh
replay_dir=$(mktemp -d)
python3 calibration/run_calibration.py --out-dir "$replay_dir"
python3 -m unittest discover -s calibration -p test_calibration.py -v
```

[S] The CLI prints JSON and writes `calibration_report.v2.json` and
`CALIBRATION.v2.md` only with `--out-dir`. The [replay test](test_calibration.py)
reconstructs the archived JSON byte for byte. The [original anchors](anchors.json),
predictions and 15% relative-error limit are unchanged. The two MFU rows still
fail with relative errors of 24.17% and 26.81%. The overall result remains failed.

[J] Use v2 for diagnostics. Treat the results as simulations. The unit correction
provides no new hardware observation or evidence of a better model fit.
