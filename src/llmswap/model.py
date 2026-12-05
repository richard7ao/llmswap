"""The provider-neutral shapes every surface renders.

A provider turns whatever its CLI exposes into these. Surfaces (CLI, TUI,
menu bar, warm-up) never see a provider's raw payload.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

FIVE_HOUR_S = 5 * 3600
WEEK_S = 7 * 24 * 3600


@dataclass(frozen=True)
class Window:
    """One rate-limit window of one account.

    ``used_pct`` is 0-100 or None when the provider reports a window without a
    figure. ``resets_at`` is epoch seconds or None when no window is running
    (a cold window: the next request starts one).
    """

    key: str  # "5h", "7d", or e.g. "daily", "300m"
    used_pct: float | None = None
    resets_at: float | None = None
    seconds: int | None = None
    label: str = ""

    @staticmethod
    def key_for_seconds(seconds: int | None) -> str:
        if seconds is None:
            return "window"
        if abs(seconds - FIVE_HOUR_S) <= 60:
            return "5h"
        if abs(seconds - WEEK_S) <= 3600:
            return "7d"
        if seconds % 86400 == 0:
            return f"{seconds // 86400}d"
        if seconds % 3600 == 0:
            return f"{seconds // 3600}h"
        return f"{max(1, seconds // 60)}m"

    def passed(self, now: float | None = None) -> bool:
        """True when the window this reading described has already reset."""
        now = time.time() if now is None else now
        return self.resets_at is not None and self.resets_at <= now

    def running(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return self.resets_at is not None and self.resets_at > now

    def effective_pct(self, now: float | None = None) -> float | None:
        """Used percent now: a window that has reset reads as 0."""
        if self.passed(now):
            return 0.0
        return self.used_pct

    def to_json(self) -> dict:
        return {
            "key": self.key,
            "used_pct": self.used_pct,
            "resets_at": self.resets_at,
            "seconds": self.seconds,
            "label": self.label,
        }

    @classmethod
    def from_json(cls, data: dict) -> "Window":
        return cls(
            key=str(data.get("key", "window")),
            used_pct=data.get("used_pct"),
            resets_at=data.get("resets_at"),
            seconds=data.get("seconds"),
            label=str(data.get("label", "")),
        )


@dataclass(frozen=True)
class Identity:
    """Who a stored login belongs to. Never holds a token."""

    email: str = ""
    account_id: str = ""
    plan: str = ""
    kind: str = "oauth"  # "oauth" | "api_key"

    def same_account(self, other: "Identity") -> bool:
        """Whether two logins are one account.

        When either side names an account (workspace) id, both must, and they
        must match: one email can sit in two workspaces (personal and Team) that
        are different accounts with different quotas. The email decides only
        when neither side has an id.
        """
        if self.account_id or other.account_id:
            return self.account_id == other.account_id
        return bool(self.email) and self.email == other.email


@dataclass(frozen=True)
class UsageReading:
    """The last usage measurement for one account.

    ``error`` is a short code ("token expired", "http 429", "unsupported"),
    never a message that could carry a token.
    """

    windows: tuple[Window, ...] = ()
    fetched_at: float | None = None
    error: str | None = None

    def window(self, key: str) -> Window | None:
        return next((w for w in self.windows if w.key == key), None)

    def worst_pct(self, now: float | None = None) -> float | None:
        vals = [p for w in self.windows if (p := w.effective_pct(now)) is not None]
        return max(vals) if vals else None

    def to_json(self) -> dict:
        return {
            "windows": [w.to_json() for w in self.windows],
            "fetched_at": self.fetched_at,
            "error": self.error,
        }

    @classmethod
    def from_json(cls, data: dict) -> "UsageReading":
        return cls(
            windows=tuple(Window.from_json(w) for w in data.get("windows", [])),
            fetched_at=data.get("fetched_at"),
            error=data.get("error"),
        )


@dataclass(frozen=True)
class AccountView:
    """One account as a surface shows it."""

    provider: str
    number: str
    email: str = ""
    plan: str = ""
    alias: str = ""
    active: bool = False
    disabled: bool = False
    kind: str = "oauth"
    usage: UsageReading = field(default_factory=UsageReading)
    note: str = ""  # short state such as "re-login needed"

    @property
    def ref(self) -> str:
        return f"{self.provider}:{self.number}"

    @property
    def label(self) -> str:
        return self.alias or self.email or f"account {self.number}"

    def to_json(self) -> dict:
        return {
            "provider": self.provider,
            "number": self.number,
            "email": self.email,
            "plan": self.plan,
            "alias": self.alias,
            "active": self.active,
            "disabled": self.disabled,
            "kind": self.kind,
            "usage": self.usage.to_json(),
            "note": self.note,
        }
