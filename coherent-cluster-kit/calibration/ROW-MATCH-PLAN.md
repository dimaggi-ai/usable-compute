# Row-matched sensitivity plan, 2026-12-13

[J] This separate retrospective diagnostic uses published values and already
visible model predictions. It cannot estimate held-out performance. Preserve
the original 15% band, failed calibration and all original files. Report every
specified comparison and any unmatched rows. No coefficient changes, fitted
offsets, threshold changes or selection by residual.

[S] [Dubey et al., version 3, Table 4](https://arxiv.org/pdf/2407.21783v3#page=10)
lists these BF16 Llama 3 405B configurations. The matching simulation inputs
are the
[8K](https://github.com/dimaggi-ai/network-vs-more-gpus/blob/59b1d716343d537f26d2ef9a2308e6374bb02e8b/configs/scenarios/llama3_405b_8k.yaml)
and [16K](https://github.com/dimaggi-ai/network-vs-more-gpus/blob/59b1d716343d537f26d2ef9a2308e6374bb02e8b/configs/scenarios/llama3_405b_16k.yaml)
scenarios. TP, CP, PP and DP are tensor, context, pipeline and data parallelism.

| H100 GPUs | Sequence length | TP | CP | PP | DP | Sequences per DP group | External MFU | Scenario |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 8,192 | 8,192 | 8 | 1 | 16 | 64 | 32 | 43% | llama3-8k-mfu |
| 16,384 | 8,192 | 8 | 1 | 16 | 128 | 16 | 41% | llama3-16k-mfu |
| 16,384 | 131,072 | 8 | 16 | 16 | 8 | 16 | 38% | unmatched, no long-context simulation |

[J] Check the hashes of the frozen [predictions](calibration_report.json) and
both scenario files before computing any comparison. Use the stored predictions
at their original four decimal places. For each matched configuration report
prediction minus external MFU and absolute residual divided by external MFU.
Interpret the reported 15% band descriptively. An unmatched row gets no prediction.

[S] [Section 3.3.4](https://arxiv.org/html/2407.21783v3) reports effective
training time above 90%. The 0.90 anchor in [the original plan](anchors.json)
uses the lower endpoint. [J] Evaluate the range of relative errors for every
compatible fraction in (0.90, 1], reporting the open lower endpoint, upper
endpoint and crossing of the original band. Do not substitute a point
measurement or claim that the reliability model is calibrated.
