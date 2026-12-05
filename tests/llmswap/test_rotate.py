"""Rotation: when to leave the active account and where to go."""

from __future__ import annotations

import time

from llmswap import rotate
from llmswap.model import AccountView, UsageReading, Window
from llmswap.providers import codex as codex_mod
from llmswap.providers.codex import CodexProvider

from tests.llmswap.conftest import write_codex_login


def acct(n, pct, *, active=False, disabled=False, kind="oauth", week=None):
    wins = []
    if pct is not None:
        wins.append(Window("5h", pct, time.time() + 1000, 18000))
    if week is not None:
        wins.append(Window("7d", week, time.time() + 90000, 604800))
    return AccountView("codex", str(n), f"{n}@x.io", active=active, disabled=disabled, kind=kind, usage=UsageReading(tuple(wins)))


def test_picks_the_emptiest_account_and_skips_full_disabled_and_api_key_ones():
    views = [acct(1, 95, active=True), acct(2, 50), acct(3, 10, disabled=True), acct(4, 5, kind="api_key"), acct(5, 20), acct(6, 100)]
    assert rotate.pick_target(views, threshold=90).number == "5"


def test_the_fullest_window_decides_not_the_five_hour_one():
    views = [acct(1, 95, active=True), acct(2, 10, week=97), acct(3, 40, week=30)]
    assert rotate.pick_target(views, threshold=90).number == "3"


def test_known_headroom_beats_unknown_but_unknown_beats_nothing():
    views = [acct(1, 95, active=True), acct(2, None), acct(3, 60)]
    assert rotate.pick_target(views, threshold=90).number == "3"
    assert rotate.pick_target([acct(1, 95, active=True), acct(2, None)], threshold=90).number == "2"
    assert rotate.pick_target([acct(1, 95, active=True), acct(2, 99)], threshold=90) is None


def test_a_window_that_has_reset_counts_as_empty():
    stale = AccountView("codex", "2", "2@x.io", usage=UsageReading((Window("5h", 99.0, time.time() - 5, 18000),)))
    assert rotate.pick_target([acct(1, 95, active=True), stale], threshold=90).number == "2"


def test_tick_switches_the_default_login_once_then_cools_down(monkeypatch):
    p = CodexProvider()
    live = codex_mod.codex_home()
    write_codex_login(live, "a@x.io", "a"); p.add()
    write_codex_login(live, "b@x.io", "b"); p.add()
    p.switch("1")

    def fake_get(url, headers, **kw):
        used = 95 if headers["ChatGPT-Account-Id"] == "a" else 5
        return {"rate_limit": {"primary_window": {"used_percent": used, "limit_window_seconds": 18000, "reset_at": time.time() + 900}}}

    monkeypatch.setattr(codex_mod, "get_json", fake_get)
    dry = rotate.tick(p, threshold=90, dry_run=True)
    assert (dry.action, dry.target) == ("would-switch", "2")
    assert p.active_number() == "1"
    done = rotate.tick(p, threshold=90)
    assert (done.action, done.target) == ("switched", "2") and p.active_number() == "2"
    again = rotate.tick(p, threshold=90)  # the new account is fine; nothing to do
    assert again.action == "idle"
