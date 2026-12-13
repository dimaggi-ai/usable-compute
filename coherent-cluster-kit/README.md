# Coherent Cluster Kit

[S] This is an offline **SIMULATED** preview. The [collector](measurement-kit/collector.py)
generates fixture logs. A checksum can show that bytes changed. It cannot show
that a benchmark ran. The [validator](measurement-kit/fabric_validator.py)
refuses measured and emulated-measured inputs, even if a client supplies a
receipt or valid hashes. There is no trusted live capture path. A successful
preview returns `ok_for_admission=false`.

## Run the offline preview

[S] Run these commands here with Python 3.12. Use a fresh output directory.

```sh
python3 measurement-kit/collector.py --dry-run --scenario coherent-ib-h100-pass --out-dir /tmp/kit-preview
python3 measurement-kit/fabric_validator.py /tmp/kit-preview/qualification_claim.json --log-dir /tmp/kit-preview/raw_logs
python3 cluster-qual-app/dashboard_builder.py
```

[S] The scenario date must be a calendar date no later than today in UTC.
It dates the scenario, never an observation. Even legacy `measured_*` fields
contain synthetic values. The [pricing](decision-fabric-bridge/pricing_engine.py)
and [manifest](decision-fabric-bridge/k8s_dra_kueue_export.py) previews
revalidate each request. Both accept an optional local `log_dir` for integrity
verification. An explicit bundle must contain all five files with matching
digests. Without it a preview makes no assertion about files on disk. RPC clients
cannot supply local paths. A refused run withholds capacity and cost. Pricing
a degraded simulation requires explicitly setting `allow_degraded=True`.

## Check the shared v1 contract

[S] Point `PYTHONPATH` to the root of a reviewed checkout containing
[the public v1 validator](https://github.com/dimaggi-ai/usable-compute/tree/f9b889835ff53937af09b2f17cb0f3650726b25c/fabric).
The kit routes unchanged v1 documents to that validator, including the
workload requirements and site checks. Missing code or profiles fail closed.
`CONTRACT_VALID` means only that the contract passed. A v1 document lacks
the kit scenario inputs for pricing and export. The internal v1.1 scenario
format has no authority to change public v1 semantics.

[S] The [offline adapter](measurement-kit/fabric_validator.py) preserves a
v1 claim's `ASSUMPTION`, `scenario` or `SIMULATED` label. It checks
inline, per-site and referenced profile metadata for observation claims and
receipts. An earlier reference date also bounds profile source dates. Supplying
a fixture directory for v1 triggers refusal because the v1 contract has no
kit logs to verify. An offline v1.1 scenario must list nonblank limitations.
Its congestion ratio must be in [0, 1] when present. A single node still needs
a declared qualifying scale-out fabric with positive bandwidth.

[S] The [v1.1 export schema](measurement-kit/schema/fabric-qualification.v1.1.schema.json)
declares the allowed keys for each record, including the collector's tool
versions, fixture digests and verdict warnings. The offline validator uses the
same field list. Keep the schema beside the validator. Unknown fields such as
`evidenceClass` and `measurementReceipt` cause refusal even inside a nested
record. An inline simulation may omit the verdict. The collector generates
it after validation, and consumers recheck the supplied scenario.

[S] Accelerator models must be nonblank, printable single-line labels.
Spaces, slashes and printable punctuation are supported. The [DRA preview](decision-fabric-bridge/k8s_dra_kueue_export.py)
escapes quotes and backslashes in the selector while preserving printable
non-BMP characters as Unicode scalars. This checks preview text only. CEL
evaluation and scheduling require separate verification.

[S] The same nonblank, single-line rule covers nested scenario labels,
including inventory, tool versions, limitations and verdict text. The
[schema](measurement-kit/schema/fabric-qualification.v1.1.schema.json)
stores one generated printable range set in `$defs.label`. It follows
Python's Unicode 15.0 printability categories, excluding controls, format
characters, private use, surrogates and code points unassigned in that
version. Characters first assigned later need a reviewed table update.
Use a Unicode-aware regex engine (ECMAScript `u` mode). Engines that
split UTF-16 pairs cannot validate this schema reliably. The runtime
reads the table directly. Reproduce the one generated pattern from the
`measurement-kit` directory with CPython 3.12 (Unicode 15.0.0).

```sh
python3 -c 'import json, test_measurement_kit as t; print(json.dumps(t._nonprintable_pattern()))'
python3 -m unittest test_measurement_kit.ScenarioBoundaryTests.test_schema_printable_ranges_reproduce
```

[S] The validator requires integer counts through 10^15, including
positive failure-domain counts and nonnegative throttle events. A boolean
is invalid. The public v1 adapter rejects aliases such as `evidenceClass`,
`measurementReceipt` and `okForAdmission` in offline metadata, including
nested profiles. This adds no authority to the public v1 contract.

```sh
export PYTHONPATH=/path/to/reviewed-v1-checkout
python3 measurement-kit/fabric_validator.py "$PYTHONPATH/fabric/examples/claim-workload-qualified.json"
```

## Run the full checks

[S] Use local copies of the pinned schemas, PyYAML 6.0.3 and jsonschema 4.25.1
for [parsed manifest tests](decision-fabric-bridge/test_pinned_manifests.py).
The tests verify both file digests and reject the old flattened device request.

- [Kubernetes v1.34.0 resource API schema](https://github.com/kubernetes/kubernetes/blob/f28b4c9efbca5c5c0af716d9f2d5702667ee8a45/api/openapi-spec/v3/apis__resource.k8s.io__v1_openapi.json)
- [Kueue v0.21.1 Topology CRD](https://github.com/kubernetes-sigs/kueue/blob/a7e72c60ba764aac3bf3cd6867ec3deeae33fd58/config/components/crd/bases/kueue.x-k8s.io_topologies.yaml)

[S] The [Kubernetes resource types](https://github.com/kubernetes/kubernetes/blob/f28b4c9efbca5c5c0af716d9f2d5702667ee8a45/staging/src/k8s.io/api/resource/v1/types.go)
limit an allocation to 32 results and require an identifier after the domain
in an attribute name. The preview describes one domain per claim. Its selectors
assume the driver exposes the stated attributes. [J] Validate those assumptions,
the CEL expressions and actual scheduling separately in an isolated API server.
No workload, queue or live admission is configured here.

[S] The [preview exporter](decision-fabric-bridge/k8s_dra_kueue_export.py)
has a driver and domain label mapping only for the H100 NVLink fixture.
Generic simulated NVLink inputs require a matching
`dimaggi.ai/acceleratorModel` attribute and a generic scale-up domain label. Other interconnects have no verified preview mapping,
so export refuses without affecting the separate simulation result.
The local fixture schema test runs with `jsonschema` alone. Testing upstream
manifests requires both pinned schema files and PyYAML.

[S] For historical replay, set `DIMAGGI_INFRA_REPOS_BASE` to the directory
containing sibling checkouts of
[the network model](https://github.com/dimaggi-ai/network-vs-more-gpus/tree/59b1d716343d537f26d2ef9a2308e6374bb02e8b)
and [the reliability model](https://github.com/dimaggi-ai/reliability-economics/tree/16ff30c8c1ca93028964d4eaeca9514ccf03ce11).
Keep their original directory names and use an environment with their Python dependencies.
The tests reconstruct v1 from a fresh v2 replay and compare every byte
of the frozen JSON.
Without external fixtures the affected checks report a skip. A skipped run
does not establish joined compatibility.

```sh
export K8S_DRA_SCHEMA=/path/to/apis__resource.k8s.io__v1_openapi.json
export KUEUE_TOPOLOGY_CRD=/path/to/kueue.x-k8s.io_topologies.yaml
export DIMAGGI_INFRA_REPOS_BASE=/path/to/siblings
for suite in measurement-kit decision-fabric-bridge cluster-qual-app calibration; do
  python3 -m unittest discover -s "$suite" -v || exit 1
done
replay_dir=$(mktemp -d)
python3 calibration/run_calibration.py --out-dir "$replay_dir"
python3 calibration/row_match.py "$DIMAGGI_INFRA_REPOS_BASE/network-vs-more-gpus"
```

[S] The [unit erratum](calibration/UNIT-ERRATUM.md) corrects the two network
diagnostics. V1 called accelerator-seconds `productive_fraction`. V2 divides
productive accelerator-seconds by total paid accelerator-seconds. The CLI
prints v2 JSON. The optional `--out-dir` also writes `calibration_report.v2.json`
and `CALIBRATION.v2.md` without replacing either historical report.

[S] The [original calibration](calibration/calibration_report.json) failed.
Its historical summary label is not an evidence grade. Predictions are simulated.
See the [separate matching plan](calibration/ROW-MATCH-PLAN.md) and
[qualification limits](papers/PAPER-1-COHERENT-CLUSTERS-NOT-RAW-ACCELERATORS.md).
The [reference inventory](calibration/opensource_cluster_benchmarks.json)
uses summaries, flags Spectrum-X as a vendor claim and sets the two Fairwater
entries aside as unverified. Neither supplies an observed goodput value.
