"""Slot storage for providers that keep one private home per account.

Layout under ``<root>/<provider>/``::

    sequence.json          slot roster: identity, alias, flags, active slot
    slots/<n>/home/        the account's private home for the provider CLI
    usage.json             last usage reading per slot (see usage_cache.py)
    .lock                  one lock for roster changes and credential swaps

The slot's home is the canonical copy of its login. A live login copied into
the provider's default home is a working copy that is captured back into the
slot before anything overwrites it (see ``providers/base.py``).
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from claude_swap.fsutil import atomic_write_text
from claude_swap.locking import FileLock

from llmswap import paths
from llmswap.model import Identity


@dataclass
class SlotRecord:
    number: str
    email: str = ""
    account_id: str = ""
    plan: str = ""
    kind: str = "oauth"
    alias: str = ""
    disabled: bool = False
    added_at: float = field(default_factory=time.time)

    @property
    def identity(self) -> Identity:
        return Identity(
            email=self.email, account_id=self.account_id, plan=self.plan, kind=self.kind
        )


class SlotStore:
    def __init__(self, provider_id: str, base: Path | None = None) -> None:
        self.base = base or paths.provider_dir(provider_id)

    # -- layout ---------------------------------------------------------
    @property
    def sequence_path(self) -> Path:
        return self.base / "sequence.json"

    def slot_dir(self, number: str) -> Path:
        return self.base / "slots" / str(number)

    def home(self, number: str) -> Path:
        return self.slot_dir(number) / "home"

    def lock(self, timeout: float = 15.0) -> FileLock:
        return FileLock(self.base / ".lock", timeout=timeout)

    def lease(self, number: str, timeout: float = 0.0) -> FileLock:
        """The right to use a slot's private home.

        One login has one refresh token that rotates, so two processes must not
        run on the same slot's home at once. A ``llmswap run`` session holds the
        lease for its whole life; a switch, a ping or a usage read that would
        touch the slot's login takes it too, and gives up (``LockError``) when
        it is held instead of racing.
        """
        # Outside the slot's folder: a removal moves that folder, and Windows
        # will not move a folder that holds a locked file.
        return FileLock(self.base / "leases" / f"{number}.lease", timeout=timeout)

    # -- roster ---------------------------------------------------------
    def load(self) -> dict:
        try:
            data = json.loads(self.sequence_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("version", 1)
        data.setdefault("accounts", {})
        data.setdefault("active", None)
        return data

    def save(self, data: dict) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.sequence_path, json.dumps(data, indent=2, sort_keys=True))

    def records(self) -> list[SlotRecord]:
        data = self.load()
        out = []
        for num, rec in data["accounts"].items():
            out.append(SlotRecord(number=num, **{k: v for k, v in rec.items() if k in _FIELDS}))
        return sorted(out, key=lambda r: int(r.number))

    def get(self, number: str) -> SlotRecord | None:
        return next((r for r in self.records() if r.number == str(number)), None)

    def put(self, rec: SlotRecord) -> None:
        data = self.load()
        body = asdict(rec)
        body.pop("number")
        data["accounts"][rec.number] = body
        self.save(data)

    def next_number(self) -> str:
        used = [int(r.number) for r in self.records()]
        return str(max(used, default=0) + 1)

    def drop(self, number: str) -> None:
        data = self.load()
        data["accounts"].pop(str(number), None)
        if data.get("active") == str(number):
            data["active"] = None
        self.save(data)
        # A login made with `llmswap login` exists only in its slot, so a removal
        # moves it aside instead of deleting it.
        src = self.slot_dir(number)
        if src.exists():
            dest = self.base / "removed" / f"{number}-{int(time.time())}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))

    def set_active(self, number: str | None) -> None:
        data = self.load()
        data["active"] = number
        self.save(data)

    def active(self) -> str | None:
        return self.load().get("active")


_FIELDS = {"email", "account_id", "plan", "kind", "alias", "disabled", "added_at"}
