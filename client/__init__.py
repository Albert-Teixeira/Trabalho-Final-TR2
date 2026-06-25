from .dash_client import DASHClient, ServerPool
from .abr import (
    RateBasedABR, BufferAwareABR, BufferBasedBBA, PredictiveABR,
    make_abr, ABR_REGISTRY,
)
from .buffer_manager import BufferManager
from .metrics import MetricsLogger, SegmentRecord

# Aliases de compatibilidade
BufferBasedABR = BufferAwareABR
HybridABR = BufferAwareABR

__all__ = [
    "DASHClient", "ServerPool",
    "RateBasedABR", "BufferAwareABR", "BufferBasedBBA", "PredictiveABR",
    "BufferBasedABR", "HybridABR",
    "make_abr", "ABR_REGISTRY",
    "BufferManager",
    "MetricsLogger", "SegmentRecord",
]
