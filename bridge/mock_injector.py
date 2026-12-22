"""Mock event generator for testing the host bridge and DSH consumer without hardware."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any


def build_mock_scenarios(device: str = "doll-whale-01") -> list[str]:
    """Return a comprehensive sequence of JSONL lines (normal + exclusion + dirty cases)."""
    boot1 = "7f3c21a9d38f4b82"
    boot2 = "9a10e4c8b2d10002"

    frames: list[dict[str, Any] | str] = [
        # 1. Heartbeat (logged, never triggers host)
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 1,
            "phase": "heartbeat",
            "t_ms": 1000,
            "event": "heartbeat",
            "parts": [],
            "force": None,
            "duration_ms": 0,
            "combo": [],
            "imu": None,
            "confidence": 1.0,
        },
        # 2. Light back slap
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 2,
            "action_id": "a1",
            "phase": "final",
            "t_ms": 2200,
            "event": "slap",
            "parts": ["back"],
            "force": "light",
            "duration_ms": 75,
            "combo": [],
            "imu": {"g_peak": 1.8, "shake_hz": None, "orientation": "upright"},
            "confidence": 0.91,
        },
        # 3. Pinch face onset + final sharing action_id (must trigger host only once)
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 3,
            "action_id": "a2",
            "phase": "onset",
            "t_ms": 3400,
            "event": "squeeze",
            "parts": ["cheek_l", "cheek_r"],
            "force": "mid",
            "duration_ms": 120,
            "combo": ["pinch_face"],
            "imu": None,
            "confidence": 0.88,
        },
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 4,
            "action_id": "a2",
            "phase": "final",
            "t_ms": 4270,
            "event": "squeeze",
            "parts": ["cheek_l", "cheek_r"],
            "force": "mid",
            "duration_ms": 870,
            "combo": ["pinch_face"],
            "imu": None,
            "confidence": 0.95,
        },
        # 4. Duplicate transport seq (must be dropped)
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 4,
            "action_id": "a2",
            "phase": "final",
            "t_ms": 4270,
            "event": "squeeze",
            "parts": ["cheek_l", "cheek_r"],
            "force": "mid",
            "duration_ms": 870,
            "combo": ["pinch_face"],
            "imu": None,
            "confidence": 0.95,
        },
        # 5. Single-cheek rest (exclusion: must NOT carry pinch_face)
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 5,
            "action_id": "a3",
            "phase": "final",
            "t_ms": 5600,
            "event": "squeeze",
            "parts": ["cheek_l"],
            "force": "light",
            "duration_ms": 700,
            "combo": [],
            "imu": None,
            "confidence": 0.85,
        },
        # 6. Low confidence dirty frame (logged, host_trigger=False)
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 6,
            "action_id": "a4",
            "phase": "final",
            "t_ms": 6400,
            "event": "tap",
            "parts": ["head_top"],
            "force": "light",
            "duration_ms": 60,
            "combo": [],
            "imu": None,
            "confidence": 0.1,
        },
        # 7. Stale replayed event after reconnect (logged, stale=True, host_trigger=False)
        {
            "v": 2,
            "device": device,
            "boot_id": boot1,
            "seq": 7,
            "action_id": "a5",
            "phase": "final",
            "t_ms": 6500,
            "event": "slap",
            "parts": ["belly"],
            "force": "hard",
            "duration_ms": 90,
            "combo": [],
            "imu": None,
            "confidence": 0.9,
            "replayed": True,
        },
        # 8. Malformed JSON & schema error (both dropped)
        "{not-valid-json",
        json.dumps({"v": 2, "device": device, "boot_id": boot1, "seq": 8, "event": "unknown_evt"}),
        # 9. Device reboot with new boot_id reusing seq=1 (must be accepted!)
        {
            "v": 2,
            "device": device,
            "boot_id": boot2,
            "seq": 1,
            "action_id": "b1",
            "phase": "final",
            "t_ms": 1500,
            "event": "hold",
            "parts": ["back", "belly"],
            "force": "light",
            "duration_ms": 2200,
            "combo": ["hug"],
            "imu": None,
            "confidence": 0.93,
        },
    ]

    lines: list[str] = []
    for item in frames:
        if isinstance(item, str):
            lines.append(item)
        else:
            lines.append(json.dumps(item, ensure_ascii=False))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Emit mock whale-doll JSONL events to stdout")
    parser.add_argument("--device", default="doll-whale-01", help="Device identifier")
    args = parser.parse_args(argv)

    for line in build_mock_scenarios(device=args.device):
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
