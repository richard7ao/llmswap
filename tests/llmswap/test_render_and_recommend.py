"""The dashboard's shared rows and the one-line recommendation."""

from __future__ import annotations

import time

from llmswap import render
from llmswap.model import AccountView, UsageReading, Window
from llmswap.recommend import recommend

NOW = 1_000_000.0


def acct(number, pct5, pct7=10.0, active=False, **kw):
    wins = (Window("5h", pct5, NOW + 3600, 18000), Window("7d", pct7, NOW + 86400, 604800))
    return AccountView("claude", str(number), f"u{number}@x.io", active=active, usage=UsageReading(wins), **kw)


def test_recommends_the_account_with_most_room_and_names_the_limiting_window():
    rec = recommend([acct(1, 63, active=True), acct(2, 12, 22, alias="work"), acct(3, 40)], NOW)
    assert rec.view.number == "2"
    assert rec.text == "Use 2 · work — most room (22% used this week)"


def test_no_recommendation_without_a_choice():
    assert recommend([acct(1, 10, active=True)], NOW) is None
    assert recommend([acct(1, 10, active=True), acct(2, 5, disabled=True)], NOW) is None
    assert recommend([acct(1, 100, active=True), acct(2, 100)], NOW) is None
    errored = AccountView("claude", "2", "b@x.io", usage=UsageReading((), error="token expired"))
    assert recommend([acct(1, 10, active=True), errored], NOW) is None


def test_a_tie_goes_to_the_active_account():
    assert recommend([acct(1, 20, active=True), acct(2, 20)], NOW).view.number == "1"


def test_window_rows_share_fixed_columns_so_resets_line_up():
    rows = [
        render.window_row(Window("5h", 5.0, NOW + 60, 18000), NOW).plain,
        render.window_row(Window("7d", 100.0, NOW + 5 * 86400, 604800), NOW).plain,
    ]
    assert rows[0].index("resets") == rows[1].index("resets")
    assert rows[0].index("%") == rows[1].index("%")


def test_idle_window_has_no_fill_and_says_idle():
    row = render.window_row(Window("5h", 0.0, None, 18000), NOW).plain
    assert "━" not in row and "idle" in row and "resets" not in row


def test_bars_are_neutral_until_70_then_yellow_then_red():
    assert [render.usage_style(p) for p in (10, 69.9, 70, 89.9, 90, 100)] == ["", "", "yellow", "yellow", "red", "red"]


def test_plain_list_gets_the_recommendation_line():
    out = render.render_plain([("Claude Code", [acct(1, 63, active=True), acct(2, 12)], True)], NOW)
    assert "  Use 2 · u2@x.io — most room (12% used in the 5h window)" in out
