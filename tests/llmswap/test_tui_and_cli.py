"""The dashboard and the command line, driven headlessly over fake providers."""

from __future__ import annotations

import json
import time

import pytest

from llmswap import cli, tui
from llmswap.model import AccountView, UsageReading, Window
from llmswap.providers import registry
from llmswap.providers.base import WarmOutcome


def views():
    soon = time.time() + 3600
    return [
        AccountView("codex", "1", "a@x.io", plan="pro", active=True,
                    usage=UsageReading((Window("5h", 42.0, soon, 18000), Window("7d", 10.0, soon * 2, 604800)), fetched_at=time.time())),
        AccountView("codex", "2", "b@x.io", usage=UsageReading((Window("5h", 0.0, None, 18000),))),
    ]


class Spy:
    switched = []
    pinged = []


@pytest.fixture
def fake_world(monkeypatch):
    Spy.switched, Spy.pinged = [], []

    class P:
        id, display, binary = "codex", "Codex", "codex"
        capabilities = frozenset({"switch", "usage", "warm", "run"})

        def installed(self):
            return True

        def accounts(self, refresh=False):
            return views()

        def switch(self, ref=None):
            Spy.switched.append(ref)
            return views()[1]

        def running_sessions(self):
            return 0

        def warm(self, ref, prompt, model=None):
            Spy.pinged.append(ref)
            return WarmOutcome(True)

    p = P()
    monkeypatch.setattr(registry, "all_providers", lambda: [p])
    monkeypatch.setattr(registry, "get", lambda pid: p)
    monkeypatch.setattr(registry, "provider_ids", lambda: ["codex"])
    return p


@pytest.mark.asyncio
async def test_dashboard_lists_accounts_and_switches_the_highlighted_one(fake_world):
    app = tui.build_app()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause(0.5)
        ol = app.query_one("#accounts")
        assert [o.id for o in ol.options if o.id] == ["codex:1", "codex:2"]
        ol.highlighted = 2
        await pilot.press("s")
        await pilot.pause(0.3)
        assert Spy.switched == []  # the picker opens first; nothing switches yet
        await pilot.press("down", "enter")
        await pilot.pause(0.5)
        assert Spy.switched == ["2"]


@pytest.mark.asyncio
async def test_picker_ends_with_add_account_and_escape_changes_nothing(fake_world, monkeypatch):
    added = []
    monkeypatch.setattr(tui, "add_account", lambda app, provider: added.append(provider))
    app = tui.build_app()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause(0.5)
        app.query_one("#accounts").highlighted = 2
        await pilot.press("s")
        await pilot.pause(0.3)
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert Spy.switched == [] and added == []
        await pilot.press("s")
        await pilot.pause(0.3)
        await pilot.press("down", "down", "enter")  # past the two accounts: "+ Add account"
        await pilot.pause(0.3)
        assert added == ["codex"] and Spy.switched == []


@pytest.mark.asyncio
async def test_dashboard_w_toggles_warm_up_for_the_account(fake_world):
    from llmswap import config

    app = tui.build_app()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause(0.5)
        app.query_one("#accounts").highlighted = 2
        await pilot.press("w")
        await pilot.pause(0.3)
        assert "codex:2" in config.load_warm().accounts
        await pilot.press("w")
        await pilot.pause(0.3)
        assert "codex:2" not in config.load_warm().accounts


def test_list_json_is_a_stable_contract(fake_world, capsys):
    assert cli._dispatch(["list", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["version"] == 1
    (prov,) = body["providers"]
    assert set(prov) >= {"id", "display", "installed", "capabilities", "accounts"}
    acct = prov["accounts"][0]
    assert set(acct) >= {"provider", "number", "email", "plan", "alias", "active", "disabled", "kind", "usage", "note"}
    assert acct["usage"]["windows"][0]["key"] == "5h"


def test_list_plain_text_when_piped(fake_world, capsys):
    cli._dispatch(["list"])
    out = capsys.readouterr().out
    assert "Codex" in out and "a@x.io" in out and "42%" in out and "idle (starts on first use)" in out


def test_switch_command_routes_provider_prefixed_refs(fake_world, capsys):
    assert cli._dispatch(["switch", "codex:2"]) == 0
    assert Spy.switched == ["2"]


def test_unknown_provider_ref_is_an_error(fake_world, capsys):
    with pytest.raises(cli.ProviderError):
        cli.split_ref("nope:1")


def test_warm_add_enable_flow_writes_config_and_installs_schedule(fake_world, monkeypatch, capsys):
    from llmswap.warm import schedule
    from llmswap import config

    installed = []
    monkeypatch.setattr(schedule, "install", lambda minutes: installed.append(minutes) or "launchd")
    assert cli._dispatch(["warm", "add", "codex:1"]) == 0
    assert cli._dispatch(["warm", "quiet", "23:00", "07:00"]) == 0
    assert cli._dispatch(["warm", "enable", "--interval", "10"]) == 1  # terms not accepted
    assert cli._dispatch(["warm", "enable", "--interval", "10", "--i-accept-provider-terms"]) == 0
    cfg = config.load_warm()
    assert cfg.enabled and cfg.terms_accepted and cfg.interval_minutes == 10 and "codex:1" in cfg.accounts
    assert (cfg.quiet_start, cfg.quiet_end) == ("23:00", "07:00")
    assert installed == [10]


def test_warm_enable_needs_accounts_first(fake_world, capsys):
    assert cli._dispatch(["warm", "enable"]) == 1


def test_menu_bar_model_and_title():
    from llmswap import menubar

    now = time.time()
    rows = [("codex", "Codex", views(), True), ("gemini", "Gemini CLI", [], False)]
    assert menubar.title_for(rows, now) == "◑ 42%"
    items = menubar.menu_model(rows, now)
    # the recommendation is the action: one line, not a sentence followed by a button
    assert items[1].action == ("switch", "codex", "2") and items[1].accent and "most room" in items[1].title
    acct = items[2]
    assert "● 1  a@x.io" in acct.title
    bars = items[3:5]  # the account's two windows sit under it, as in the dashboard
    assert all(b.mono and not b.enabled and "━" in b.title and "resets" in b.title for b in bars)
    assert bars[0].title.strip().startswith("5h") and bars[0].pct == 42.0
    assert len(bars[0].title) == len(bars[1].title) or bars[0].title.index("%") == bars[1].title.index("%")  # fixed columns
    assert [c.action for c in acct.children if c.action] == [("switch", "codex", "1"), ("ping", "codex", "1")]
    assert not acct.children[0].enabled  # the active account cannot be switched to
    assert menubar.title_for([], now) == "llmswap"


def test_menu_bar_service_plist_runs_foreground_under_keepalive():
    import plistlib

    from llmswap import menubar

    plist = plistlib.loads(menubar.service_plist())
    assert plist["Label"] == "com.llmswap.menubar" and plist["ProgramArguments"][-2:] == ["menubar", "--foreground"]
    assert plist["KeepAlive"] == {"SuccessfulExit": False}


def test_warm_add_all_leaves_claude_out_and_gemini_is_rejected(monkeypatch, capsys):
    from llmswap import config

    class P:
        def __init__(self, pid, caps):
            self.id, self.display, self.binary, self.capabilities = pid, pid, pid, frozenset(caps)

        def installed(self):
            return True

        def accounts(self, refresh=False):
            return [AccountView(self.id, "1", "a@x.io")]

    ps = {"claude": P("claude", {"warm", "usage"}), "codex": P("codex", {"warm", "usage"}), "gemini": P("gemini", {"run"})}
    monkeypatch.setattr(registry, "all_providers", lambda: list(ps.values()))
    monkeypatch.setattr(registry, "get", lambda pid: ps[pid])
    monkeypatch.setattr(registry, "provider_ids", lambda: list(ps))
    assert cli._dispatch(["warm", "add", "--all"]) == 0
    assert set(config.load_warm().accounts) == {"codex:1"}
    assert cli._dispatch(["warm", "add", "gemini:1"]) == 1


def test_add_with_nothing_installed_says_so_and_fails(monkeypatch, capsys):
    monkeypatch.setattr(registry, "all_providers", lambda: [])
    assert cli._dispatch(["add"]) == 1
    assert "no supported CLI found" in capsys.readouterr().err


def test_enable_stays_off_when_the_scheduler_refuses(monkeypatch, capsys):
    from llmswap import cli, config
    from llmswap.warm import schedule

    cfg = config.load_warm()
    cfg.accounts = {"codex:1": config.AccountWarm()}
    config.save_warm(cfg)

    def refuse(minutes):
        raise RuntimeError("launchctl bootstrap failed")

    monkeypatch.setattr(schedule, "install", refuse)
    assert cli._dispatch(["warm", "enable", "--i-accept-provider-terms"]) == 1
    assert "Warm-up stays off" in capsys.readouterr().err
    assert config.load_warm().enabled is False


def test_menu_bar_title_is_the_active_five_hour_percent_and_falls_back_to_the_worst_window():
    from llmswap import menubar

    now = time.time()
    weekly_only = AccountView("codex", "1", "a@x.io", active=True, usage=UsageReading((Window("7d", 30.0, now + 9e5, 604800),)))
    assert menubar.title_for([("codex", "Codex", [weekly_only], True)], now) == "◔ 30%"
    hot = AccountView("codex", "1", "a@x.io", active=True, usage=UsageReading((Window("5h", 95.0, now + 900, 18000), Window("7d", 10.0, now + 9e5, 604800))))
    assert menubar.title_for([("codex", "Codex", [hot], True)], now) == "● 95%"


def test_open_dashboard_builds_a_terminal_command_without_opening_one(monkeypatch):
    from llmswap import menubar

    monkeypatch.setattr(menubar, "_program", lambda: ["/opt/my tools/llmswap"])
    argv = menubar.dashboard_command()
    assert argv[0] == "osascript" and 'do script "\'/opt/my tools/llmswap\'"' in argv[2]
    ran = []
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    menubar.open_dashboard()
    assert ran == [argv]
