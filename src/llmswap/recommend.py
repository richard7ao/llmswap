"""Which account to use right now: the one with the most room.

A pure read of usage readings, shared by the dashboard, ``llmswap list`` and
the menu bar so they all name the same account. Rotation has its own rule
(``rotate.pick_target``); this one answers "who has the most room", including
the account already in use.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from llmswap.model import AccountView


@dataclass(frozen=True)
class Recommendation:
    view: AccountView
    window: str  # the key of the fullest window, the one that limits the account
    pct: float

    @property
    def text(self) -> str:
        return f"Use {self.view.number} · {self.view.label} — most room ({self.pct:.0f}% of {self.window})"


def recommend(views: list[AccountView], now: float | None = None) -> Recommendation | None:
    """The account with the lowest fullest-window usage, or None.

    Needs two or more accounts with a usage reading: with one there is nothing
    to choose. Disabled, API-key and errored accounts and accounts at their
    limit are not candidates. Ties go to the active account, then the lowest number.
    """
    now = time.time() if now is None else now
    ranked: list[tuple[float, bool, int, AccountView, str]] = []
    for v in views:
        if v.disabled or v.kind != "oauth" or v.usage.error:
            continue
        known = [(p, w.key) for w in v.usage.windows if (p := w.effective_pct(now)) is not None]
        if not known:
            continue
        pct, key = max(known)
        if pct >= 100:
            continue
        ranked.append((pct, not v.active, int(v.number) if v.number.isdigit() else 0, v, key))
    if len(ranked) < 2:
        return None
    pct, _, _, view, key = min(ranked, key=lambda r: r[:3])
    return Recommendation(view, key, pct)
