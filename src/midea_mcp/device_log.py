"""Append-only, privacy-safe device audit and state-change log."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_BEIJING = timezone(timedelta(hours=8), name="Asia/Shanghai")


class DeviceEventLog:
    """Persist and query newline-delimited device events."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def append(self, event: dict[str, Any]) -> None:
        """Append one complete JSON object without buffering credentials in logs."""
        now = datetime.now(tz=UTC)
        record = {
            **event,
            "timestamp_utc": now.isoformat().replace("+00:00", "Z"),
            "timestamp_beijing": now.astimezone(_BEIJING).isoformat(),
        }
        payload = (
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        with self._lock:
            descriptor = os.open(self.path, flags, 0o600)
            try:
                self._write_locked(descriptor, payload)
            finally:
                os.close(descriptor)

    def read(
        self,
        *,
        limit: int = 50,
        device_id: str | None = None,
        event_type: str | None = None,
        field: str | None = None,
    ) -> dict[str, Any]:
        """Return newest matching events first, tolerating a partial final line."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500")
        if field is not None and field not in {
            "power",
            "mode",
            "target_temperature",
            "current_temperature",
            "online",
        }:
            raise ValueError("unsupported device-log field filter")
        if not self.path.exists():
            return {"count": 0, "events": []}

        matches: list[dict[str, Any]] = []
        with self._lock, self.path.open("rb") as stream:
            for raw_line in self._lines_newest_first(stream):
                try:
                    item = json.loads(raw_line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if device_id is not None and item.get("device_id") != device_id:
                    continue
                if event_type is not None and item.get("event_type") != event_type:
                    continue
                if field is not None and not self._contains_field(item, field):
                    continue
                matches.append(item)
                if len(matches) == limit:
                    break
        return {"count": len(matches), "events": matches}

    @staticmethod
    def _contains_field(item: dict[str, Any], field: str) -> bool:
        changed = item.get("changed_fields") or []
        requested = item.get("requested") or {}
        state = item.get("state") or {}
        return field in changed or field in requested or field in state

    @staticmethod
    def _lines_newest_first(stream, chunk_size: int = 64 * 1024):
        """Yield lines from the end without loading an unbounded log into memory."""
        stream.seek(0, os.SEEK_END)
        position = stream.tell()
        remainder = b""
        while position:
            read_size = min(chunk_size, position)
            position -= read_size
            stream.seek(position)
            remainder = stream.read(read_size) + remainder
            lines = remainder.split(b"\n")
            remainder = lines[0]
            for line in reversed(lines[1:]):
                if line:
                    yield line
        if remainder:
            yield remainder

    @staticmethod
    def _write_locked(descriptor: int, payload: bytes) -> None:
        """Use a process lock on Linux and one append syscall for normal records."""
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows development only
            fcntl = None
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        try:
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
        finally:
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
