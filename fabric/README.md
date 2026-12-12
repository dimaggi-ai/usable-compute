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
| `validate_fabric.py` | Normative stdlib validator. Exit 0 if every document is valid, 1 otherwise |
| `profiles/*.json` | Dated fabric profiles: HGX H100 400G RoCE, GB300 NVL72 800G, Vera Rubin NVL72 1.6T |
| `examples/claim-*.json` | One qualified claim, and one claim the validator must reject |
| `inventory/scan_fabric_params.py`, `inventory/inventory-2026-12-07.json` | Read-only keyword inventory of fabric parameters in the 13 public members |
| `../tools/test_fabric_validation.py` | Tests, run by the existing evidence workflow |

```sh
python3 fabric/validate_fabric.py fabric/profiles/*.json fabric/examples/claim-qualified.json
python3 -m unittest discover -s tools -p 'test_*.py'
```

## Rules the validator enforces

- **Profiles.** Every required number needs a non-empty `source` and an ISO `as_of` date no later than the reference date (today in UTC, or `--as-of YYYY-MM-DD`):
  - scale-up domain size and bandwidth;
  - scale-out bandwidth per accelerator;
  - oversubscription (≥ 1);
  - `max_accelerators_per_fabric`.

  Values must be finite, positive and of the right type. Storage checkpoint bandwidth must be present: either a number with its own dated provenance entry (`storage.checkpoint_bandwidth_gbps_per_accelerator`), or `null` with a note saying why. Today only `hgx-h100-8gpu-400g-roce` states one: 0.977 Gbit/s per GPU, derived from the 2 TB/s sustained storage throughput that the Llama 3 paper reports for its 16K-GPU cluster (§3.3.1). The NVL72-class profiles stay `null` until a source is found. Failure domains must be listed.
- **Claims.** A capacity figure must name its fabric, either a profile id or an inline profile. It is rejected when:
  - it has no fabric;
  - its accelerator count exceeds one fabric's limit;
  - it presents several sites as one fabric.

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
