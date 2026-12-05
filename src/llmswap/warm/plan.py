"""When is an account due a warm-up ping? Pure decisions, no I/O.

A 5-hour window starts on an account's first request and ends exactly five
hours later. An account is *cold* when it has no running 5-hour window: it
never started one, or the one it had has reset. Warming a cold account starts
its window now, so it also ends sooner and the next one can start sooner.

``decide`` takes the reading, the settings, the clock and what the last ping
left behind, and returns whether to ping or why not, plus the earliest time
worth looking again. The scheduler ticks every few minutes regardless; this
function is what makes most ticks do nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from llmswap.config import AccountWarm, WarmConfig, parse_hhmm
from llmswap.model import FIVE_HOUR_S, AccountView, Window

MIN_SPACING_S = 20 * 60  # never ping one account twice within this
WEEKLY_FULL_PCT = 99.0
BACKOFF_BASE_S = 5 * 60
BACKOFF_MAX_S = 2 * 3600


@dataclass(frozen=True)
class Decision:
    ping: bool
    reason: str
    look_again_at: float | None = None  # epoch; None when nothing is pending


def in_quiet_hours(cfg: WarmConfig, now: datetime) -> datetime | None:
    """The end of the quiet period ``now`` falls in, or None when it does not."""
    if not (cfg.quiet_start and cfg.quiet_end):
        return None
    s_h, s_m = parse_hhmm(cfg.quiet_start)
    e_h, e_m = parse_hhmm(cfg.quiet_end)
    start = now.replace(hour=s_h, minute=s_m, second=0, microsecond=0)
    end = now.replace(hour=e_h, minute=e_m, second=0, microsecond=0)
    if start == end:
        return None
    if start < end:
        return end if start <= now < end else None
    # Wraps midnight: quiet from `start` today to `end` tomorrow, or from
    # `start` yesterday to `end` today.
    if now >= start:
        return end + timedelta(days=1)
    if now < end:
        return end
    return None


def backoff_s(fail_count: int) -> float:
    if fail_count <= 0:
        return 0.0
    return min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** (fail_count - 1))


def decide(
    view: AccountView,
    account: AccountWarm | None,
    cfg: WarmConfig,
    now: datetime,
    *,
    last_warm: float | None = None,
    fail_count: int = 0,
    last_attempt: float | None = None,
) -> Decision:
    t = now.timestamp()
    if account is None or not account.enabled:
        return Decision(False, "warm-up not enabled for this account")
    if view.disabled:
        return Decision(False, "account is disabled")
    if view.kind != "oauth":
        return Decision(False, "api key accounts have no window")
    window = view.usage.window("5h")
    weekly = view.usage.window("7d")
    if window is None:
        if weekly is None:
            return Decision(False, "no usage windows reported for this account")
        if view.provider != "claude":
            # Codex reports a window it has not started as 0% used, so an absent
            # 5-hour window is a plan without one (measured 5 Dec 2026: a Codex
            # business plan returned a single 604800 s window and no other).
            return Decision(False, "this plan has no 5-hour window to warm")
        # Claude omits the 5-hour window while none is running. With a weekly
        # window present the reading itself is sound, so none is running.
        window = Window("5h", 0.0, None, FIVE_HOUR_S)
    if weekly is not None and weekly.running(t) and (weekly.used_pct or 0) >= WEEKLY_FULL_PCT:
        return Decision(False, "weekly limit reached", weekly.resets_at)
    if window.running(t):
        return Decision(False, "window already running", window.resets_at)

    fetched = view.usage.fetched_at
    if (
        last_warm is not None
        and t < last_warm + FIVE_HOUR_S
        and (fetched is None or fetched <= last_warm)
    ):
        # The reading predates our own ping, so it cannot show the window
        # that ping started.
        return Decision(False, "window started by our last ping", last_warm + FIVE_HOUR_S)

    # Cold from here on.
    quiet_end = in_quiet_hours(cfg, now)
    if quiet_end is not None:
        return Decision(False, "quiet hours", quiet_end.timestamp())
    if account.earliest:
        e_h, e_m = parse_hhmm(account.earliest)
        earliest = now.replace(hour=e_h, minute=e_m, second=0, microsecond=0)
        if now < earliest:
            return Decision(False, f"before {account.earliest}", earliest.timestamp())
    if last_warm is not None and t - last_warm < MIN_SPACING_S:
        return Decision(False, "pinged a moment ago", last_warm + MIN_SPACING_S)
    if fail_count and last_attempt is not None:
        retry_at = last_attempt + backoff_s(fail_count)
        if t < retry_at:
            return Decision(False, "retrying after a failure", retry_at)
    return Decision(True, "window is cold")
