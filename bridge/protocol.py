"""Protocol v2 validation and v1 backward-compatible normalization."""

from __future__ import annotations

from typing import Any

VALID_EVENTS = frozenset(
    {"tap", "slap", "squeeze", "rub", "shake", "flip", "drop", "hold", "heartbeat"}
)
VALID_PARTS = frozenset({"head_top", "cheek_l", "cheek_r", "back", "belly"})
PART_ALIASES = {
    "left_cheek": "cheek_l",
    "right_cheek": "cheek_r",
    "head": "head_top",
}
VALID_FORCES = frozenset({"light", "mid", "hard"})
VALID_PHASES = frozenset({"onset", "final", "heartbeat"})
VALID_COMBOS = frozenset({"pinch_face", "hug", "repeated_slap", "shake_hit"})


class ProtocolError(ValueError):
    """Raised when an incoming frame violates the whale-doll event protocol."""


def normalize_and_validate(raw: Any) -> dict[str, Any]:
    """Validate and normalize a decoded JSON frame into canonical v2 format."""
    if not isinstance(raw, dict):
        raise ProtocolError("frame must be a JSON object")

    version = raw.get("v")
    if version not in (1, 2):
        raise ProtocolError(f"unsupported protocol version: {version!r}")

    device = raw.get("device")
    if not isinstance(device, str) or not device.strip():
        raise ProtocolError("device must be a non-empty string")
    device = device.strip()

    boot_id = raw.get("boot_id")
    if version == 2:
        if not isinstance(boot_id, str) or not boot_id.strip():
            raise ProtocolError("v2 frame requires non-empty string boot_id")
        boot_id = boot_id.strip()
    else:
        if boot_id is None:
            boot_id = "legacy-v1"
        elif not isinstance(boot_id, str) or not boot_id.strip():
            raise ProtocolError("boot_id must be a non-empty string when provided")
        else:
            boot_id = boot_id.strip()

    seq = raw.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise ProtocolError("seq must be a non-negative integer")

    event = raw.get("event")
    if not isinstance(event, str) or event not in VALID_EVENTS:
        raise ProtocolError(f"invalid event: {event!r}")

    phase = raw.get("phase")
    if phase is None:
        phase = "heartbeat" if event == "heartbeat" else "final"
    elif not isinstance(phase, str) or phase not in VALID_PHASES:
        raise ProtocolError(f"invalid phase: {phase!r}")

    action_id = raw.get("action_id")
    if action_id is not None:
        if not isinstance(action_id, str) or not action_id.strip():
            raise ProtocolError("action_id must be a non-empty string or null")
        action_id = action_id.strip()

    # Timestamp: v2 uses t_ms, v1 uses ts
    t_ms = raw.get("t_ms") if "t_ms" in raw else raw.get("ts")
    if isinstance(t_ms, bool) or not isinstance(t_ms, int) or t_ms < 0:
        raise ProtocolError("t_ms (or v1 ts) must be a non-negative integer")

    parts_raw = raw.get("parts")
    if parts_raw is None and event == "heartbeat":
        parts_raw = []
    if not isinstance(parts_raw, list):
        raise ProtocolError("parts must be a list of part names")
    parts: list[str] = []
    for item in parts_raw:
        if not isinstance(item, str):
            raise ProtocolError(f"part entry must be string, got {type(item).__name__}")
        canonical = PART_ALIASES.get(item, item)
        if canonical not in VALID_PARTS:
            raise ProtocolError(f"invalid part: {item!r}")
        if canonical not in parts:
            parts.append(canonical)

    force = raw.get("force")
    if force is not None:
        if not isinstance(force, str) or force not in VALID_FORCES:
            raise ProtocolError(f"invalid force: {force!r}")

    duration_ms = raw.get("duration_ms", 0)
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0:
        raise ProtocolError("duration_ms must be a non-negative integer")

    combo_raw = raw.get("combo", [])
    if combo_raw is None:
        combo_raw = []
    if not isinstance(combo_raw, list):
        raise ProtocolError("combo must be a list")
    combo: list[str] = []
    for item in combo_raw:
        if not isinstance(item, str) or item not in VALID_COMBOS:
            raise ProtocolError(f"invalid combo: {item!r}")
        if item not in combo:
            combo.append(item)

    confidence = raw.get("confidence", 1.0)
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ProtocolError("confidence must be a number in [0, 1]")
    confidence_f = float(confidence)
    if not (0.0 <= confidence_f <= 1.0):
        raise ProtocolError("confidence must be in [0, 1]")

    imu = raw.get("imu")
    if imu is not None and not isinstance(imu, dict):
        raise ProtocolError("imu must be an object or null")

    replayed = bool(raw.get("replayed", False))

    normalized: dict[str, Any] = {
        "v": 2,
        "source_v": version,
        "device": device,
        "boot_id": boot_id,
        "seq": seq,
        "action_id": action_id,
        "phase": phase,
        "t_ms": t_ms,
        "event": event,
        "parts": parts,
        "force": force,
        "duration_ms": duration_ms,
        "combo": combo,
        "imu": imu,
        "confidence": round(confidence_f, 4),
    }
    if replayed:
        normalized["replayed"] = True
    if "peak_n" in raw and isinstance(raw["peak_n"], (int, float)) and not isinstance(raw["peak_n"], bool):
        normalized["peak_n"] = float(raw["peak_n"])
    if "baseline" in raw and isinstance(raw["baseline"], list):
        normalized["baseline"] = raw["baseline"]
    return normalized
