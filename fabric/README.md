# Fabric qualification: coherent clusters, not raw accelerators

**Principle (Maggie, 7 December 2026; critical).** Capacity means coherent clusters. An accelerator is useful capacity only inside a fabric that can carry its workload:
- the scale-up domain (NVLink/NVSwitch, TPU ICI/OCS, UALink);
- scale-out bandwidth per accelerator (InfiniBand, RoCE or Ultra Ethernet), with oversubscription, topology and a bounded number of accelerators on one fabric;
- storage and checkpoint bandwidth;
- failure domains.

A multi-site inventory is never one fabric. Tracker: internal tracker #143.

## Contents

| Path | What it is |
|---|---|
| `fabric-qualification.v1.schema.json` | Documentation schema for `profile` and `claim` documents |
| `validate_fabric.py` | Normative stdlib validator. Exit 0 if all inputs are readable and every requested document is valid, 1 otherwise |
| `profiles/*.json` | Dated fabric profiles: HGX H100 400G RoCE, GB300 NVL72 800G, Vera Rubin NVL72 1.6T |
| `examples/claim-*.json` | A qualified capacity claim, a qualified workload claim, and one claim the validator must reject |
| `conformance/workload_requirements.json` | The workload contract's 22-row case table (version 1). Every implementation must pass it |
| `inventory/scan_fabric_params.py`, `inventory/inventory-2026-12-07.json` | Read-only keyword inventory of fabric parameters in the 13 public members |
| `../tools/test_fabric_validation.py` | Tests, run by the existing evidence workflow |

```sh
python3 fabric/validate_fabric.py fabric/profiles/*.json fabric/examples/claim-qualified.json fabric/examples/claim-workload-qualified.json
python3 -m unittest discover -s tools -p 'test_*.py'
```

The CLI reads UTF-8 JSON. If it cannot list the `--profiles` directory or read or decode a profile or document, it records `unreadable:` under that path in the JSON report's `errors` object. This includes numbers and nesting beyond the JSON decoder's limits. The CLI still checks the remaining documents against the valid profiles it loaded. Correct the reported inputs and rerun the same command.

Library callers of `load_profiles(directory)` receive only valid profiles. File read and decoding exceptions propagate to the caller. For a decoded claim, `validate_claim` returns an `evidence_class:` error for values outside the allowed strings without rendering the supplied value.

## Rules the validator enforces

- **One fabric per profile.** Put `sites`, `single_fabric` and `site_claims` on the claim. These keys are forbidden at the profile root and directly inside `scale_up`, `scale_out` or `storage`, even when the value is `1`, `true`, `null` or an empty list. This applies to standalone, inline and referenced profiles. For multiple sites, set `single_fabric` to `false` on the claim and qualify each site's fabric in `site_claims`.
- **Profiles.** Every required number needs a non-empty `source` and an ISO `as_of` date. Additional dated entries also need a source. The default cutoff is today in UTC. Use `--as-of YYYY-MM-DD` to choose an earlier date. The CLI refuses future cutoffs.
  - scale-up domain size and bandwidth;
  - scale-out bandwidth per accelerator;
  - oversubscription (≥ 1);
  - `max_accelerators_per_fabric`.

  Values must be finite, positive and of the right type. Storage checkpoint bandwidth must be present: either a number with its own dated provenance entry (`storage.checkpoint_bandwidth_gbps_per_accelerator`), or `null` with a non-blank text note explaining why. Today only `hgx-h100-8gpu-400g-roce` states one: 0.977 Gbit/s per GPU, derived from the 2 TB/s sustained storage throughput that the Llama 3 paper reports for its 16K-GPU cluster (§3.3.1). The NVL72-class profiles stay `null` until a source is found. Each failure domain needs a name. When a caller supplies a profile map, each requested key must match the profile’s `id`.
- **Dates and numbers.** Every `as_of` is a strict `YYYY-MM-DD` string (not `20240731` or `2024-W01`), no later than the reference date. Integer fields (`domain_size`, `max_accelerators_per_fabric`) refuse floats such as `18432.0`. Any number whose magnitude exceeds 10^15 (for example `10**400`) is refused, never raised as an exception.
- **Claims.** A capacity figure states `sites` (a positive integer) and a boolean `single_fabric`. It is rejected when:
  - either is missing, or `single_fabric` is not a boolean (`0`, `null` and `"false"` are refused);
  - a single-fabric claim has no fabric (a profile id or an inline profile), or its accelerator count exceeds that fabric's limit;
  - it presents several sites as one fabric.

  A multi-site claim sets `single_fabric` to `false`, names no top-level fabric and carries `site_claims`: one sub-claim per site, each with `site`, `fabric` and `accelerators` (and an optional `note`). Each site is checked as its own fabric, including its size limit, and the site accelerators must add up to the claim's.

## Workload requirements (contract version 1)

A fabric qualifies for a workload only if it can carry that workload. The contract is dimaggi-cto's decision on internal tracker #150. This file's `check_workload_requirements(fabric, requirements)` is the normative implementation, and `conformance/workload_requirements.json` is the case table that every implementation must pass. A change to either is a version 2 decision by dimaggi-cto on task 143.

- `validate_claim` runs the check when a claim has a `workload_requirements` key, with any value, including `null`. A claim without the key stays a pure capacity claim. No placement path may call `validate_claim` without the key; in this repository only the validator and its tests call it, and a test enforces that.
- Requirements: `min_scale_up_domain` (an integer ≥ 1), `min_scale_out_gbps_per_accel` and `min_checkpoint_gbps_per_accel` (finite numbers ≥ 0) are required. `max_oversubscription` (a finite number ≥ 1) is optional. There are no defaults.
- The fabric is read raw from the profile (`fabric_view`): scale-up `domain_size`, scale-out bandwidth per accelerator, oversubscription and storage checkpoint bandwidth per accelerator.
- A fabric qualifies when every condition holds (all bounds inclusive): domain ≥ minimum; scale-out ÷ oversubscription ≥ minimum; checkpoint ≥ minimum; oversubscription ≤ `max_oversubscription` when it is given. A `null` checkpoint bandwidth is refused for every workload, even with a minimum of 0.
- Reason codes, first match wins: `empty_requirements`, `bad_value`, `unknown_key`, `missing_key`, `fabric_invalid`, `checkpoint_null`, `scale_up_domain`, `scale_out`, `checkpoint`, `oversubscription_limit`. The first error starts with the workload code, followed by any claim diagnostics. Invalid requirements take precedence over profile lookup errors. With valid requirements, a missing, unknown or invalid selected fabric gives `fabric_invalid`. A malformed claim that selects no fabric (for example a non-boolean `single_fabric`) keeps its claim error alone when the requirements are valid.
- Multi-site claims state requirements once, at the top level, and each site's fabric is checked in claim order. The error names the first failing site. A sub-claim that carries its own `workload_requirements` key is refused with `unknown_key`, before any requirements are checked.
- **Today only `hgx-h100-8gpu-400g-roce` can qualify a workload.** The NVL72-class profiles state no checkpoint bandwidth, so every workload on them is refused with `checkpoint_null` until a sourced value is supplied. This is intended. On the H100 profile, scale-out after oversubscription is 400 ÷ 7 = 57.1 Gbit/s per GPU, so a job that needs 100 is refused with `scale_out` even though it fits by count.

Profiles describe configurations. They are vendor claims or scenario assumptions, as each provenance entry's `basis` says, and never measurements of a deployed cluster.

## Consumers

These were delivered together with this change:
- **network-vs-more-gpus:** scenario files carry dated `fabric_provenance`, and undated fabrics are refused. `experiments/fabric_generations.py` reruns the study baseline under the three profiles.
- **scheduler-vs-more-gpus:** stranded-capacity results carry a qualification block. A run is UNQUALIFIED without `--fabric`, and refused under `--require-fabric` or when the fleet is larger than one fabric. The profiles are vendored from here.

## Inventory (2026-12-07, members at their default heads)

This is a keyword scan of tracked code and config, not a semantic review. A "literal" is a fabric-term line that assigns a number.

| Member | SHA | Code/config hits | Literal numeric | Files |
|---|---|---|---|---|
| usable-compute | eca07149 | 80 | 0 | 2 |
| scheduler-vs-more-gpus | 2eff691e | 66 | 20 | 11 |
| network-vs-more-gpus | 59b1d716 | 337 | 103 | 28 |
| reliability-economics | 16ff30c8 | 8 | 2 | 1 |
| ai-cluster-chaos-fidelity | dc5a5577 | 70 | 0 | 8 |
| slice-packer-torus | f2d99608 | 393 | 20 | 24 |
| span-contract | c444784a | 115 | 41 | 27 |
| optical-circuit-intent | 92f5f5af | 165 | 57 | 25 |
| compute-power-placement | 43425ce6 | 12 | 8 | 5 |
| governed-autonomy | 63361b6c | 17 | 1 | 7 |
| airan-neocloud-resiliency | 3427e13f | 9 | 4 | 4 |
| edge-continuum-placement | 9015c7b8 | 97 | 19 | 13 |
| cooling-pue-ladder | 538314a7 | 3 | 0 | 3 |
Reading, checked by opening the flagged files:

**Covered in this change**
- **network-vs-more-gpus:** the fabric is fully parameterised (scale-up bandwidth and domain, NIC bandwidth, pod, oversubscription). It is now dated and refused when undated.
- **scheduler-vs-more-gpus:** the stranded-capacity calculator had no fabric at all; it is now qualified as described above.
  - The `loop_study` "fabric" factor is a stylised multiplier.
  - The `orbital` `goodput_gbps` values are ground-contact links, not a cluster fabric.

**Follow-up candidates (not changed here)**
- **edge-continuum-placement:** has per-tier `max_fabric_gpus` ceilings and InfiniBand buffer constants. It is the closest existing match to `max_accelerators_per_fabric`, but its values are undated.
- **slice-packer-torus:** topology-native (torus, OCS cubes); dated parameter sources were not checked.
- **optical-circuit-intent:** topology-native, with OCS link rates; dated parameter sources were not checked.
- **span-contract:** models inter-hall spans. This is consistent with "multi-site is not one fabric", but it should emit `single_fabric: false` claims.

**Not cluster fabric**
- compute-power-placement: `wan_gbps` is inter-site WAN.
- airan-neocloud-resiliency: RAN transport `capacity_gbps`.
- reliability-economics: v0 `fabric_detect_min` is failure-detection time.
- cooling-pue-ladder, governed-autonomy and ai-cluster-chaos-fidelity: no capacity fabric parameters. The chaos catalog's RoCE fidelity specs were already covered by tracker #102.
