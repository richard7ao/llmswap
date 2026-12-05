"""Durable per-account usage readings and the rule for when to re-read.

A reading is kept across runs so a dashboard that repaints often, a cron tick
and ``llmswap list`` all share one measurement. A window whose reset time has
passed is no longer trusted (it reads as 0% via ``Window.effective_pct``) and
makes the reading due immediately, so a reset is noticed without waiting.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from claude_swap.fsutil import atomic_write_text
from claude_swap.locking import FileLock

from llmswap.model import UsageReading

MIN_INTERVAL_S = 90.0  # a healthy reading is reused this long
ERROR_BACKOFF_S = 300.0  # after a failed read, leave the endpoint alone this long
RESET_RECHECK_S = 20.0  # once a window has passed, re-read at most this often


class UsageCache:
    def __init__(self, base: Path) -> None:
        self.path = base / "usage.json"

    def _locked(self) -> FileLock:
        """A fresh lock per call: threads of one process and other processes both exclude each other."""
        return FileLock(self.path.with_name("usage.lock"), timeout=10.0)

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get(self, number: str) -> UsageReading | None:
        row = self._load().get(str(number))
        return UsageReading.from_json(row["reading"]) if row else None

    def put(self, number: str, reading: UsageReading, *, attempted_at: float | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            data = self._load()
            data[str(number)] = {
                "reading": reading.to_json(),
                "attempted_at": attempted_at or time.time(),
            }
            atomic_write_text(self.path, json.dumps(data, indent=2))

    def forget(self, number: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            data = self._load()
            if data.pop(str(number), None) is not None:
                atomic_write_text(self.path, json.dumps(data, indent=2))

    def due(self, number: str, now: float | None = None) -> bool:
        """True when a fresh network read is allowed for ``number``."""
        now = time.time() if now is None else now
        row = self._load().get(str(number))
        if not row:
            return True
        reading = UsageReading.from_json(row["reading"])
        age = now - float(row.get("attempted_at", 0))
        if reading.error:
            return age >= ERROR_BACKOFF_S
        if any(w.passed(now) for w in reading.windows):
            return age >= RESET_RECHECK_S
        return age >= MIN_INTERVAL_S
