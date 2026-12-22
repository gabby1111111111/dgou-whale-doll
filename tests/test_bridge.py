"""Unit tests for protocol v2 validation, deduplication, reconnect staleness, and rate limiting."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest

from bridge.bridge import BridgeConfig, WhaleDollBridge, main as bridge_main
from bridge.mock_injector import build_mock_scenarios
from bridge.protocol import ProtocolError, normalize_and_validate


def _make_v2_frame(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "v": 2,
        "device": "doll-whale-01",
        "boot_id": "7f3c21a9d38f4b82",
        "seq": 1,
        "action_id": "a1",
        "phase": "final",
        "t_ms": 1000,
        "event": "slap",
        "parts": ["back"],
        "force": "mid",
        "duration_ms": 80,
        "combo": [],
        "imu": None,
        "confidence": 0.9,
    }
    base.update(overrides)
    return base


class ProtocolTests(unittest.TestCase):
    def test_v2_canonical_frame_passes(self) -> None:
        rec = normalize_and_validate(_make_v2_frame())
        self.assertEqual(rec["v"], 2)
        self.assertEqual(rec["parts"], ["back"])
        self.assertEqual(rec["phase"], "final")

    def test_v1_backward_compat_normalizes_part_aliases_and_ts(self) -> None:
        v1 = {
            "v": 1,
            "seq": 10241,
            "device": "doll-whale-01",
            "ts": 1797046812345,
            "event": "slap",
            "parts": ["right_cheek"],
            "force": "mid",
            "peak_n": 3.2,
            "duration_ms": 80,
            "combo": [],
            "confidence": 0.86,
        }
        rec = normalize_and_validate(v1)
        self.assertEqual(rec["v"], 2)
        self.assertEqual(rec["source_v"], 1)
        self.assertEqual(rec["boot_id"], "legacy-v1")
        self.assertEqual(rec["parts"], ["cheek_r"])
        self.assertEqual(rec["t_ms"], 1797046812345)

    def test_dirty_frames_rejected(self) -> None:
        with self.assertRaises(ProtocolError):
            normalize_and_validate(_make_v2_frame(v=99))
        with self.assertRaises(ProtocolError):
            normalize_and_validate(_make_v2_frame(boot_id=""))
        with self.assertRaises(ProtocolError):
            normalize_and_validate(_make_v2_frame(event="punch"))
        with self.assertRaises(ProtocolError):
            normalize_and_validate(_make_v2_frame(parts=["tail"]))
        with self.assertRaises(ProtocolError):
            normalize_and_validate(_make_v2_frame(confidence=1.5))


class BridgeTests(unittest.TestCase):
    def test_duplicate_seq_dropped_but_new_boot_id_accepted(self) -> None:
        clock = [1000.0]
        bridge = WhaleDollBridge(now_fn=lambda: clock[0])

        r1 = bridge.process_frame(normalize_and_validate(_make_v2_frame(seq=42, action_id="a17")))
        r2 = bridge.process_frame(normalize_and_validate(_make_v2_frame(seq=42, action_id="a17")))
        r3 = bridge.process_frame(
            normalize_and_validate(_make_v2_frame(boot_id="new-boot-02", seq=42, action_id="b1"))
        )

        self.assertIsNotNone(r1)
        self.assertIsNone(r2)
        self.assertIsNotNone(r3)
        self.assertTrue(r3["host_trigger"])
        self.assertEqual(bridge.stats.dropped_duplicate_seq, 1)

    def test_pinch_face_onset_and_final_share_action_id_trigger_once(self) -> None:
        clock = [2000.0]
        bridge = WhaleDollBridge(now_fn=lambda: clock[0])

        onset = bridge.process_frame(
            normalize_and_validate(
                _make_v2_frame(
                    seq=10,
                    action_id="pinch-1",
                    phase="onset",
                    t_ms=10000,
                    event="squeeze",
                    parts=["cheek_l", "cheek_r"],
                    combo=["pinch_face"],
                )
            )
        )
        clock[0] += 0.8
        final = bridge.process_frame(
            normalize_and_validate(
                _make_v2_frame(
                    seq=11,
                    action_id="pinch-1",
                    phase="final",
                    t_ms=10800,
                    event="squeeze",
                    parts=["cheek_l", "cheek_r"],
                    duration_ms=870,
                    combo=["pinch_face"],
                )
            )
        )

        self.assertIsNotNone(onset)
        self.assertIsNotNone(final)
        self.assertTrue(onset["host_trigger"])
        self.assertFalse(final["host_trigger"])
        self.assertEqual(final["suppress_reason"], "action_already_triggered")
        self.assertEqual(bridge.stats.host_triggered, 1)

    def test_three_repeated_slaps_preserved(self) -> None:
        clock = [3000.0]
        bridge = WhaleDollBridge(now_fn=lambda: clock[0])

        triggered = 0
        for idx in range(3):
            clock[0] += 0.25
            rec = bridge.process_frame(
                normalize_and_validate(
                    _make_v2_frame(
                        seq=idx + 1,
                        action_id=f"slap-{idx + 1}",
                        t_ms=1000 + idx * 250,
                        event="slap",
                    )
                )
            )
            assert rec is not None
            if rec["host_trigger"]:
                triggered += 1
        self.assertEqual(triggered, 3)

    def test_stale_reconnect_backlog_and_clock_rollback_do_not_trigger(self) -> None:
        clock = [4000.0]
        bridge = WhaleDollBridge(BridgeConfig(stale_after_ms=5000), now_fn=lambda: clock[0])

        first = bridge.process_frame(normalize_and_validate(_make_v2_frame(seq=1, t_ms=5000)))
        self.assertTrue(first["host_trigger"])

        # Simulate 30s disconnect, then device replays an event that occurred at t_ms=5500
        clock[0] += 30.0
        backlog = bridge.process_frame(
            normalize_and_validate(_make_v2_frame(seq=2, action_id="a2", t_ms=5500))
        )
        assert backlog is not None
        self.assertTrue(backlog["stale"])
        self.assertFalse(backlog["host_trigger"])
        self.assertEqual(backlog["suppress_reason"], "reconnect_backlog")

        # Clock rollback
        rollback = bridge.process_frame(
            normalize_and_validate(_make_v2_frame(seq=3, action_id="a3", t_ms=1000))
        )
        assert rollback is not None
        self.assertTrue(rollback["stale"])
        self.assertFalse(rollback["host_trigger"])
        self.assertEqual(rollback["suppress_reason"], "clock_rollback")

    def test_rate_limit_caps_event_storm_at_five_per_sec(self) -> None:
        clock = [5000.0]
        bridge = WhaleDollBridge(BridgeConfig(max_events_per_sec=5), now_fn=lambda: clock[0])

        results = []
        for idx in range(7):
            clock[0] += 0.05
            rec = bridge.process_frame(
                normalize_and_validate(
                    _make_v2_frame(seq=idx + 1, action_id=f"burst-{idx}", t_ms=1000 + idx * 50)
                )
            )
            assert rec is not None
            results.append(rec)

        self.assertEqual(sum(1 for r in results if r["host_trigger"]), 5)
        self.assertEqual(sum(1 for r in results if r["rate_limited"]), 2)

    def test_firmware_comment_lines_ignored_without_error(self) -> None:
        bridge = WhaleDollBridge()
        res = bridge.process_line("# Chip: ESP32-S3 Rev 0")
        self.assertIsNone(res)
        self.assertEqual(bridge.stats.ignored_comments, 1)
        self.assertEqual(bridge.stats.dropped_invalid_json, 0)

    def test_mock_injector_end_to_end_cli(self) -> None:
        mock_lines = build_mock_scenarios()
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "events.jsonl"
            rc = bridge_main(
                ["--stdin", "--out", str(out_file), "--quiet"],
                stdin=io.StringIO("\n".join(mock_lines) + "\n"),
            )
            self.assertEqual(rc, 0)
            written = [
                json.loads(line)
                for line in out_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            # 11 lines total: 2 malformed dropped, 1 dup seq dropped -> 8 written
            self.assertEqual(len(written), 8)
            triggered = [r for r in written if r["host_trigger"]]
            # Triggered: back slap, pinch_face onset, single cheek squeeze, post-reboot hug
            self.assertEqual(len(triggered), 4)
            self.assertEqual([r["event"] for r in triggered], ["slap", "squeeze", "squeeze", "hold"])


if __name__ == "__main__":
    unittest.main()
