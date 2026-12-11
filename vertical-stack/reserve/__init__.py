"""DIMAGGI Reserve — Coherent Cluster Hot-Swap & Redundancy Controller."""

from .hotswap_controller import (
    FABRIC_ASSUMPTIONS_DATE,
    QUALIFYING_SCALE_OUT_FABRICS,
    HotSwapResult,
    HotSwapState,
    HotSwapStateMachine,
    StepReceipt,
    size_hotswap_pool,
    verify_receipt_chain,
)

__all__ = [
    "FABRIC_ASSUMPTIONS_DATE",
    "QUALIFYING_SCALE_OUT_FABRICS",
    "HotSwapResult",
    "HotSwapState",
    "HotSwapStateMachine",
    "StepReceipt",
    "size_hotswap_pool",
    "verify_receipt_chain",
]
