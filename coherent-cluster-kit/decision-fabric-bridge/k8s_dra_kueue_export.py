#!/usr/bin/env python3
"""Kubernetes v1.34 DRA + Kueue Topology-Aware Scheduling (TAS) exporter (Step 12).

Translates a QUALIFIED fabric-qualification/v1.1 claim into:
  1. Kueue `Topology` CRD (kueue.x-k8s.io/v1beta2) describing rack/leaf/fabric locality
  2. Kubernetes v1.34 GA DRA `DeviceClass` & `ResourceClaimTemplate` (resource.k8s.io/v1)
Refuses to emit manifests for REFUSED or DEGRADED claims.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

KIT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "measurement-kit"))
if KIT_DIR not in sys.path:
    sys.path.insert(0, KIT_DIR)

from fabric_validator import QUALIFYING_SCALE_OUT, validate_claim


def export_k8s_manifests(claim: dict[str, Any], namespace: str = "ai-training", *,
                         log_dir: str | None = None) -> str:
    """Emit Kueue Topology + K8s v1.34 DRA YAML manifests; fail closed if not QUALIFIED."""
    res = validate_claim(claim, log_dir=log_dir)
    if res.status != "QUALIFIED":
        raise ValueError(
            f"cannot export Kubernetes DRA/Kueue manifests for {res.status} fabric: {'; '.join(res.reasons)}"
        )

    ci = claim["cluster_identity"]
    su = claim["scale_up"]
    so = claim["scale_out"]
    name_slug = ci["cluster_name"].lower().replace("_", "-")

    device_class = f"{name_slug}-{so['fabric_type'].replace('_', '-')}"
    for name in (namespace, device_class, f"{name_slug}-coherent-fabric", f"{name_slug}-coherent-gang"):
        if not isinstance(name, str) or not re.fullmatch("[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?", name):
            raise ValueError("invalid Kubernetes name or namespace")
    if su["domain_size_accelerators"] > 32:
        # Kubernetes 1.34 AllocationResultsMaxSize. Splitting across claims
        # needs a separate locality policy and cannot be inferred here.
        raise ValueError("a single DRA claim cannot allocate more than 32 devices")
    if su["interconnect"] != "nvlink_nvswitch":
        raise ValueError("DRA preview has no verified mapping for this scale-up interconnect")
    # Keep the H100 example's driver selector. Other simulated NVLink inputs
    # rely exclusively on declared attributes, without inferring a driver.
    h100 = ci["accelerator_model"] == "H100-SXM5-80GB"
    domain_label = "nvlink-domain" if h100 else "scale-up-domain"
    if h100:
        selector = 'device.driver == "gpu.nvidia.com"'
    else:
        # Keep the requested model constraint when there is no driver mapping.
        # CEL accepts Unicode scalars, not JSON's paired UTF-16 escapes.
        # Retain the scalar while still escaping quotes and backslashes.
        model = json.dumps(ci["accelerator_model"], ensure_ascii=False)
        selector = ('"acceleratorModel" in device.attributes["dimaggi.ai"] && '
                    f'device.attributes["dimaggi.ai"].acceleratorModel == {model}')
    if so["fabric_type"] not in QUALIFYING_SCALE_OUT:
        raise ValueError("unsupported fabric_type for DRA")
    annotations = f"""  annotations:
    dimaggi.ai/claim-id: "{claim['claim_id']}"
    dimaggi.ai/evidence-class: "{res.evidence_class}"
    dimaggi.ai/fabric-as-of: "{claim['as_of_date']}"
    dimaggi.ai/oversubscription: "{so['oversubscription_ratio']}"
""".rstrip()

    return f"""# SIMULATED preview only. No admission or hardware measurement.
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: Topology
metadata:
  name: {name_slug}-coherent-fabric
{annotations}
spec:
  levels:
    - nodeLabel: "dimaggi.ai/fabric-site"
    - nodeLabel: "dimaggi.ai/scale-out-leaf"
    - nodeLabel: "dimaggi.ai/{domain_label}"
    - nodeLabel: "kubernetes.io/hostname"
---
apiVersion: resource.k8s.io/v1
kind: DeviceClass
metadata:
  name: {device_class}
{annotations}
spec:
  selectors:
    - cel:
        expression: >-
          "dimaggi.ai" in device.attributes &&
          {selector} &&
          device.attributes["dimaggi.ai"].fabricType == "{so['fabric_type']}" &&
          device.attributes["dimaggi.ai"].scaleUp == "{su['interconnect']}" &&
          device.attributes["dimaggi.ai"].railAffinityVerified == true
---
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: {name_slug}-coherent-gang
  namespace: "{namespace}"
{annotations}
spec:
  spec:
    devices:
      requests:
        - name: coherent-accelerators
          exactly:
            deviceClassName: {device_class}
            allocationMode: ExactCount
            count: {su['domain_size_accelerators']}
      constraints:
        - requests: ["coherent-accelerators"]
          matchAttribute: "dimaggi.ai/scaleOutLeaf"
"""
