"""Rotate to another account before the active one hits a limit.

Claude Code keeps claude-swap's auto-switch engine (``claude_swap.autoswitch``),
which knows its Keychain, session and cooldown rules. Every other switchable
provider uses the simple rule here: when the active account's fullest window
reaches the threshold, move to the account with the most headroom, skipping
disabled accounts, API-key accounts and any account that is itself at the
threshold. A cooldown stops two accounts bouncing.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

from claude_swap.fsutil import atomic_write_text

from llmswap.model import AccountView
from llmswap.providers.base import ProfileProvider, Provider

DEFAULT_THRESHOLD = 90.0
DEFAULT_COOLDOWN_S = 300.0


@dataclass(frozen=True)
class TickResult:
    provider: str
    action: str  # "idle" | "switched" | "would-switch" | "skipped"
    detail: str = ""
    target: str | None = None


def pick_target(
    views: list[AccountView], *, threshold: float, now: float | None = None
) -> AccountView | None:
    """The best account to move to, or None when none has room."""
    now = time.time() if now is None else now
    best: tuple[tuple[int, float, int], AccountView] | None = None
    for v in views:
        if v.active or v.disabled or v.kind != "oauth":
            continue
        worst = v.usage.worst_pct(now)
        if worst is not None and worst >= threshold:
            continue
        # Known headroom beats unknown; among known, the emptiest wins.
        key = (0 if worst is not None else 1, worst if worst is not None else 0.0, int(v.number))
        if best is None or key < best[0]:
            best = (key, v)
    return best[1] if best else None


def _state_path(provider: Provider):
    from llmswap import paths

    return paths.provider_dir(provider.id) / "auto_state.json"


def _last_switch(provider: Provider) -> float:
    try:
        return float(json.loads(_state_path(provider).read_text())["last_switch"])
    except (OSError, ValueError, KeyError):
        return 0.0


def _record_switch(provider: Provider, now: float) -> None:
    path = _state_path(provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"last_switch": now}))


def tick(
    provider: Provider,
    *,
    threshold: float = DEFAULT_THRESHOLD,
    cooldown_s: float = DEFAULT_COOLDOWN_S,
    dry_run: bool = False,
    now: float | None = None,
) -> TickResult:
    now = time.time() if now is None else now
    if not isinstance(provider, ProfileProvider) or "switch" not in provider.capabilities:
        return TickResult(provider.id, "skipped", "this provider rotates through its own engine or cannot switch")
    provider.refresh_usage()
    views = provider.accounts()
    active = next((v for v in views if v.active), None)
    if active is None:
        return TickResult(provider.id, "skipped", "the default login is not a saved account")
    worst = active.usage.worst_pct(now)
    if worst is None:
        return TickResult(provider.id, "idle", f"no usage reading for {active.label}")
    if worst < threshold:
        return TickResult(provider.id, "idle", f"{active.label} is at {worst:.0f}%")
    target = pick_target(views, threshold=threshold, now=now)
    if target is None:
        return TickResult(provider.id, "skipped", f"{active.label} is at {worst:.0f}% and no other account has room")
    if now - _last_switch(provider) < cooldown_s:
        return TickResult(provider.id, "skipped", "cooling down after the last switch")
    if dry_run:
        return TickResult(provider.id, "would-switch", f"{active.label} at {worst:.0f}%", target.number)
    provider.switch(target.number)
    _record_switch(provider, now)
    return TickResult(provider.id, "switched", f"{active.label} at {worst:.0f}%", target.number)
