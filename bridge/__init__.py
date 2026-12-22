"""Local host bridge for dgou-whale-doll (USB Serial JSONL v2 -> events.jsonl)."""

from .bridge import BridgeConfig, BridgeStats, WhaleDollBridge
from .protocol import ProtocolError, normalize_and_validate

__all__ = [
    "BridgeConfig",
    "BridgeStats",
    "ProtocolError",
    "WhaleDollBridge",
    "normalize_and_validate",
]
