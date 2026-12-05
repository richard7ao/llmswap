"""When an account is due a warm-up ping."""

from __future__ import annotations

from datetime import datetime, timezone

from llmswap.config import AccountWarm, WarmConfig
from llmswap.model import AccountView, UsageReading, Window
from llmswap.warm import plan

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
T = NOW.timestamp()


def view(*, five=None, week=None, fetched=None, **kw) -> AccountView:
    windows = []
    if five is not False:
        windows.append(five or Window("5h", 0.0, None, 18000))
    if week:
        windows.append(week)
    return AccountView("codex", "1", "a@x.io", usage=UsageReading(tuple(windows), fetched_at=fetched if fetched is not None else T - 5), **kw)


CFG = WarmConfig(enabled=True)
ON = AccountWarm()


def test_cold_window_is_due():
    assert plan.decide(view(), ON, CFG, NOW).ping


def test_window_that_has_reset_is_cold_again():
    assert plan.decide(view(five=Window("5h", 80.0, T - 30, 18000)), ON, CFG, NOW).ping


def test_running_window_waits_for_its_reset():
    d = plan.decide(view(five=Window("5h", 10.0, T + 600, 18000)), ON, CFG, NOW)
    assert not d.ping and d.look_again_at == T + 600


def test_unlisted_or_disabled_accounts_are_never_pinged():
    assert not plan.decide(view(), None, CFG, NOW).ping
    assert not plan.decide(view(), AccountWarm(enabled=False), CFG, NOW).ping
    assert not plan.decide(view(disabled=True), ON, CFG, NOW).ping
    assert not plan.decide(view(kind="api_key"), ON, CFG, NOW).ping


def test_no_windows_at_all_means_no_reading_so_no_ping():
    assert not plan.decide(view(five=False), ON, CFG, NOW).ping


def test_full_weekly_window_is_skipped():
    d = plan.decide(view(week=Window("7d", 100.0, T + 86400, 604800)), ON, CFG, NOW)
    assert not d.ping and d.reason == "weekly limit reached"


def test_quiet_hours_hold_the_ping_until_they_end():
    cfg = WarmConfig(enabled=True, quiet_start="11:00", quiet_end="13:00")
    d = plan.decide(view(), ON, cfg, NOW)
    assert not d.ping and d.look_again_at == NOW.replace(hour=13).timestamp()


def test_quiet_hours_wrapping_midnight():
    cfg = WarmConfig(enabled=True, quiet_start="23:00", quiet_end="07:00")
    late = NOW.replace(hour=23, minute=30)
    assert plan.in_quiet_hours(cfg, late).day == 6
    assert plan.in_quiet_hours(cfg, NOW.replace(hour=3)).day == 5
    assert plan.in_quiet_hours(cfg, NOW) is None


def test_earliest_time_of_day():
    d = plan.decide(view(), AccountWarm(earliest="13:00"), CFG, NOW)
    assert not d.ping and d.reason == "before 13:00"


def test_a_reading_older_than_our_own_ping_does_not_trigger_another():
    d = plan.decide(view(fetched=T - 600), ON, CFG, NOW, last_warm=T - 300)
    assert not d.ping and d.look_again_at == T - 300 + 5 * 3600


def test_a_fresh_reading_still_cold_after_our_ping_waits_out_the_spacing_then_retries():
    soon = plan.decide(view(fetched=T - 1), ON, CFG, NOW, last_warm=T - 300)
    assert not soon.ping and soon.reason == "pinged a moment ago"
    assert plan.decide(view(fetched=T - 1), ON, CFG, NOW, last_warm=T - 3 * 3600).ping


def test_failures_back_off_with_growing_delay():
    assert plan.backoff_s(1) == 300 and plan.backoff_s(2) == 600 and plan.backoff_s(20) == 7200
    d = plan.decide(view(), ON, CFG, NOW, fail_count=2, last_attempt=T - 100)
    assert not d.ping and d.look_again_at == T - 100 + 600
    assert plan.decide(view(), ON, CFG, NOW, fail_count=2, last_attempt=T - 700).ping


def test_missing_five_hour_window_is_cold_for_claude_but_a_planless_window_for_codex():
    week = Window("7d", 4.0, T + 86400, 604800)
    claude = view(five=False, week=week)
    claude = AccountView("claude", "1", "a@x.io", usage=claude.usage)
    assert plan.decide(claude, ON, CFG, NOW).ping
    d = plan.decide(view(five=False, week=week), ON, CFG, NOW)
    assert not d.ping and "no 5-hour window" in d.reason
