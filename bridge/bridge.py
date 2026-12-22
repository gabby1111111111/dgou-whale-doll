"""Host bridge: validates, deduplicates, rate-limits, and appends whale-doll events to JSONL."""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any, Callable, Iterable, TextIO

from .protocol import ProtocolError, normalize_and_validate


@dataclass
class BridgeConfig:
    out_path: Path | None = None
    max_events_per_sec: int = 5
    min_confidence_for_trigger: float = 0.5
    stale_after_ms: int = 5000
    max_clock_rollback_ms: int = 1000
    dedup_cache_size: int = 2048


@dataclass
class BridgeStats:
    received_lines: int = 0
    ignored_comments: int = 0
    written: int = 0
    host_triggered: int = 0
    dropped_invalid_json: int = 0
    dropped_protocol_error: int = 0
    dropped_duplicate_seq: int = 0
    suppressed_action_dedup: int = 0
    suppressed_stale: int = 0
    suppressed_low_confidence: int = 0
    suppressed_rate_limit: int = 0
    suppressed_heartbeat: int = 0
    errors: list[str] = field(default_factory=list)


class _BoundedSet:
    """Insertion-ordered bounded set for memory-safe deduplication."""

    def __init__(self, maxlen: int) -> None:
        self._maxlen = max(1, maxlen)
        self._order: deque[Any] = deque()
        self._items: set[Any] = set()

    def __contains__(self, item: Any) -> bool:
        return item in self._items

    def add(self, item: Any) -> None:
        if item in self._items:
            return
        if len(self._order) >= self._maxlen:
            oldest = self._order.popleft()
            self._items.discard(oldest)
        self._order.append(item)
        self._items.add(item)


class WhaleDollBridge:
    """Processes incoming JSONL frames and appends normalized records to events.jsonl."""

    def __init__(
        self,
        config: BridgeConfig | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.config = config or BridgeConfig()
        self._now = now_fn or time.time
        self.stats = BridgeStats()
        self._seen_seq = _BoundedSet(self.config.dedup_cache_size)
        self._triggered_actions = _BoundedSet(self.config.dedup_cache_size)
        # Track (last_device_t_ms, last_host_time_s) per (device, boot_id)
        self._boot_clocks: dict[tuple[str, str], tuple[int, float]] = {}
        # Sliding 1-second window of host timestamps per device
        self._device_rate_windows: dict[str, deque[float]] = {}

    def process_line(self, line: str) -> dict[str, Any] | None:
        """Process a single raw text line. Returns the written record or None if dropped."""
        text = line.strip()
        if not text:
            return None
        if text.startswith("#"):
            self.stats.ignored_comments += 1
            return None

        self.stats.received_lines += 1

        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            self.stats.dropped_invalid_json += 1
            self.stats.errors.append(f"invalid_json: {exc.msg}")
            return None

        try:
            frame = normalize_and_validate(raw)
        except ProtocolError as exc:
            self.stats.dropped_protocol_error += 1
            self.stats.errors.append(f"protocol_error: {exc}")
            return None

        return self.process_frame(frame)

    def process_frame(self, frame: dict[str, Any]) -> dict[str, Any] | None:
        """Process an already validated canonical v2 frame."""
        now_s = self._now()
        device = frame["device"]
        boot_id = frame["boot_id"]
        seq = frame["seq"]
        t_ms = frame["t_ms"]
        event = frame["event"]
        action_id = frame.get("action_id")

        # 1. Transport deduplication: (device, boot_id, seq)
        seq_key = (device, boot_id, seq)
        if seq_key in self._seen_seq:
            self.stats.dropped_duplicate_seq += 1
            return None
        self._seen_seq.add(seq_key)

        # 2. Stale / reconnect / clock-rollback check
        boot_key = (device, boot_id)
        stale = bool(frame.get("replayed", False))
        stale_reason: str | None = "replayed_flag" if stale else None

        if boot_key in self._boot_clocks:
            last_t_ms, last_host_s = self._boot_clocks[boot_key]
            if t_ms + self.config.max_clock_rollback_ms < last_t_ms:
                stale = True
                stale_reason = "clock_rollback"
            else:
                # Compare device delta vs host delta to detect buffered replay after disconnect
                host_delta_ms = int((now_s - last_host_s) * 1000)
                dev_delta_ms = t_ms - last_t_ms
                lag_ms = host_delta_ms - dev_delta_ms
                if lag_ms > self.config.stale_after_ms:
                    stale = True
                    stale_reason = "reconnect_backlog"
                if t_ms >= last_t_ms:
                    self._boot_clocks[boot_key] = (t_ms, now_s)
        else:
            self._boot_clocks[boot_key] = (t_ms, now_s)

        # 3. Determine whether this record should trigger the host session
        host_trigger = True
        suppress_reason: str | None = None

        if event == "heartbeat" or frame.get("phase") == "heartbeat":
            host_trigger = False
            suppress_reason = "heartbeat"
            self.stats.suppressed_heartbeat += 1
        elif stale:
            host_trigger = False
            suppress_reason = stale_reason or "stale"
            self.stats.suppressed_stale += 1
        elif frame["confidence"] < self.config.min_confidence_for_trigger:
            host_trigger = False
            suppress_reason = "low_confidence"
            self.stats.suppressed_low_confidence += 1

        # 4. Action-level deduplication: (device, boot_id, action_id)
        if host_trigger and action_id is not None:
            action_key = (device, boot_id, action_id)
            if action_key in self._triggered_actions:
                host_trigger = False
                suppress_reason = "action_already_triggered"
                self.stats.suppressed_action_dedup += 1

        # 5. Per-device rate limiting (<= max_events_per_sec)
        rate_limited = False
        if host_trigger:
            window = self._device_rate_windows.setdefault(device, deque())
            cutoff = now_s - 1.0
            while window and window[0] <= cutoff:
                window.popleft()
            if len(window) >= self.config.max_events_per_sec:
                host_trigger = False
                rate_limited = True
                suppress_reason = "rate_limited"
                self.stats.suppressed_rate_limit += 1
            else:
                window.append(now_s)

        if host_trigger and action_id is not None:
            self._triggered_actions.add((device, boot_id, action_id))

        recv_ts = datetime.fromtimestamp(now_s, tz=timezone.utc).isoformat(
            timespec="milliseconds"
        )
        record = dict(frame)
        record["recv_ts"] = recv_ts
        record["stale"] = stale
        record["rate_limited"] = rate_limited
        record["host_trigger"] = host_trigger
        if suppress_reason is not None:
            record["suppress_reason"] = suppress_reason

        self.stats.written += 1
        if host_trigger:
            self.stats.host_triggered += 1

        if self.config.out_path is not None:
            self._append_jsonl(self.config.out_path, record)

        return record

    def process_stream(self, lines: Iterable[str]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for line in lines:
            rec = self.process_line(line)
            if rec is not None:
                results.append(rec)
        return results

    @staticmethod
    def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _iter_serial_lines(port: str, baud: int) -> Iterable[str]:
    try:
        import serial  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "pyserial is required for --serial mode. Install via: pip install pyserial"
        ) from exc

    with serial.Serial(port, baud, timeout=1.0) as sp:
        while True:
            raw = sp.readline()
            if not raw:
                continue
            yield raw.decode("utf-8", errors="replace")


def main(argv: list[str] | None = None, stdin: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="dgou-whale-doll host bridge (Serial/Stdin JSONL -> events.jsonl)"
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--stdin", action="store_true", help="Read JSONL lines from stdin")
    src.add_argument("--file", type=Path, help="Read JSONL lines from a local file")
    src.add_argument("--serial", type=str, help="Serial port (e.g. COM5 or /dev/ttyACM0)")
    parser.add_argument("--baud", type=int, default=115200, help="Serial baud rate")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("events.jsonl"),
        help="Output JSONL queue file path",
    )
    parser.add_argument("--max-rate", type=int, default=5, help="Max host triggers/sec")
    parser.add_argument("--quiet", action="store_true", help="Suppress summary output")
    args = parser.parse_args(argv)

    bridge = WhaleDollBridge(
        BridgeConfig(out_path=args.out, max_events_per_sec=args.max_rate)
    )

    if args.stdin:
        stream: Iterable[str] = stdin or sys.stdin
        bridge.process_stream(stream)
    elif args.file:
        with args.file.open("r", encoding="utf-8") as fh:
            bridge.process_stream(fh)
    else:
        try:
            bridge.process_stream(_iter_serial_lines(args.serial, args.baud))
        except KeyboardInterrupt:
            pass

    if not args.quiet:
        s = bridge.stats
        print(
            f"[bridge] lines={s.received_lines} written={s.written} "
            f"triggered={s.host_triggered} dup_seq={s.dropped_duplicate_seq} "
            f"action_dedup={s.suppressed_action_dedup} stale={s.suppressed_stale} "
            f"low_conf={s.suppressed_low_confidence} rate_lim={s.suppressed_rate_limit} "
            f"invalid={s.dropped_invalid_json + s.dropped_protocol_error} -> {args.out}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
