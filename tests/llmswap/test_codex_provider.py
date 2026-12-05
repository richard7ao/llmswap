"""Codex: identity, saving, switching without losing a rotated token, running."""

from __future__ import annotations

import json
import os
import time

import pytest

from llmswap.providers import codex as codex_mod
from llmswap.providers.base import ProviderError, UsageError
from llmswap.providers.codex import CodexProvider

from tests.llmswap.conftest import write_codex_login


@pytest.fixture
def codex(tmp_path):
    return CodexProvider()


def live() -> "os.PathLike":
    return codex_mod.codex_home()


def test_add_reads_identity_without_leaking_tokens(codex):
    write_codex_login(live(), "a@example.com", "acct-a", plan="pro")
    view = codex.add()
    assert (view.number, view.email, view.plan, view.active) == ("1", "a@example.com", "pro", True)
    assert "refresh" not in json.dumps(view.to_json())


def test_add_same_account_reuses_the_slot(codex):
    write_codex_login(live(), "a@example.com", "acct-a", refresh="old")
    codex.add()
    write_codex_login(live(), "a@example.com", "acct-a", refresh="new")
    codex.add()
    assert [v.number for v in codex.accounts()] == ["1"]
    saved = json.loads((codex.store.home("1") / "auth.json").read_text())
    assert saved["tokens"]["refresh_token"] == "new"


def test_switch_captures_the_rotated_token_before_replacing_it(codex):
    write_codex_login(live(), "a@example.com", "acct-a", refresh="a-1")
    codex.add()
    write_codex_login(live(), "b@example.com", "acct-b", refresh="b-1")
    codex.add()
    codex.switch("1")
    # Codex refreshes account A's token in the live home.
    write_codex_login(live(), "a@example.com", "acct-a", refresh="a-2")
    view = codex.switch("2")
    assert view.email == "b@example.com" and view.active
    assert json.loads((live() / "auth.json").read_text())["tokens"]["account_id"] == "acct-b"
    kept = json.loads((codex.store.home("1") / "auth.json").read_text())
    assert kept["tokens"]["refresh_token"] == "a-2"


def test_switch_refuses_to_overwrite_an_unsaved_login(codex):
    write_codex_login(live(), "a@example.com", "acct-a")
    codex.add()
    write_codex_login(live(), "stranger@example.com", "acct-x", refresh="only-copy")
    with pytest.raises(ProviderError, match="has not saved"):
        codex.switch("1")
    assert json.loads((live() / "auth.json").read_text())["tokens"]["refresh_token"] == "only-copy"


def test_switch_without_argument_rotates_and_skips_disabled(codex):
    for n, (email, acct) in enumerate([("a@x.io", "a"), ("b@x.io", "b"), ("c@x.io", "c")]):
        write_codex_login(live(), email, acct)
        codex.add()
    codex.switch("1")
    codex.set_disabled("2", True)
    assert codex.switch().email == "c@x.io"
    assert codex.switch().email == "a@x.io"


def test_run_uses_a_private_home_for_an_idle_account_and_plain_for_the_active_one(codex):
    write_codex_login(live(), "a@example.com", "acct-a")
    codex.add()
    write_codex_login(live(), "b@example.com", "acct-b")
    codex.add()
    (live() / "config.toml").write_text('model = "x"\n')
    codex.switch("2")
    plain = codex.run_spec("2", ["exec", "hi"])
    assert plain.env == {} and plain.argv == ["codex", "exec", "hi"]
    private = codex.run_spec("1", [])
    assert private.env["CODEX_HOME"] == str(codex.store.home("1"))
    assert "cli_auth_credentials_store=\"file\"" in " ".join(private.argv)
    assert (codex.store.home("1") / "config.toml").exists()  # shared config is linked in


def test_usage_payload_becomes_windows():
    payload = {
        "plan_type": "pro",
        "rate_limit": {
            "primary_window": {"used_percent": 42, "limit_window_seconds": 18000, "reset_after_seconds": 100, "reset_at": 1_800_000_000},
            "secondary_window": {"used_percent": 7, "limit_window_seconds": 604800, "reset_after_seconds": 100, "reset_at": 1_800_100_000},
        },
    }
    windows, plan = codex_mod.windows_from_payload(payload)
    assert plan == "pro"
    assert [(w.key, w.used_pct, w.resets_at) for w in windows] == [
        ("5h", 42.0, 1_800_000_000.0),
        ("7d", 7.0, 1_800_100_000.0),
    ]


def test_rpc_snapshot_becomes_windows():
    result = {"rateLimits": {"primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 5}, "secondary": None}}
    (w,) = codex_mod.windows_from_rpc(result)
    assert (w.key, w.used_pct, w.seconds) == ("5h", 10.0, 18000)


def test_usage_reads_the_active_account_from_the_live_home_and_keeps_the_last_reading_on_error(codex, monkeypatch):
    write_codex_login(live(), "a@example.com", "acct-a")
    codex.add()
    seen = {}

    def fake_get(url, headers, **kw):
        seen.update(url=url, headers=headers)
        return {"plan_type": "plus", "rate_limit": {"primary_window": {"used_percent": 30, "limit_window_seconds": 18000, "reset_at": time.time() + 600}}}

    monkeypatch.setattr(codex_mod, "get_json", fake_get)
    codex.refresh_usage(force=True)
    assert seen["url"] == "https://chatgpt.com/backend-api/wham/usage"
    assert seen["headers"]["ChatGPT-Account-Id"] == "acct-a"
    (view,) = codex.accounts()
    assert view.usage.window("5h").used_pct == 30.0

    def boom(url, headers, **kw):
        raise codex_mod.HttpFailure(500)

    monkeypatch.setattr(codex_mod, "get_json", boom)
    codex.refresh_usage(force=True)
    (view,) = codex.accounts()
    assert view.usage.error == "http 500" and view.usage.window("5h").used_pct == 30.0


def test_expired_token_on_the_active_account_is_reported_not_refreshed(codex, monkeypatch):
    write_codex_login(live(), "a@example.com", "acct-a", exp_in=-10)
    codex.add()
    called = []
    monkeypatch.setattr(codex_mod, "rpc_rate_limits", lambda home: called.append(home) or {})
    codex.refresh_usage(force=True)
    assert codex.accounts()[0].usage.error == "token expired" and not called


def test_expired_token_on_an_idle_account_is_read_through_codex_itself(codex, monkeypatch):
    write_codex_login(live(), "a@example.com", "acct-a")
    codex.add()
    write_codex_login(live(), "b@example.com", "acct-b", exp_in=-10)
    codex.add()
    codex.switch("1")
    homes = []

    def fake_rpc(home):
        homes.append(home)
        return {"rateLimits": {"primary": {"usedPercent": 55, "windowDurationMins": 300, "resetsAt": time.time() + 99}}}

    monkeypatch.setattr(codex_mod, "rpc_rate_limits", fake_rpc)
    codex.refresh_usage(["2"], force=True)
    assert homes == [codex.store.home("2")]
    assert codex.accounts()[1].usage.window("5h").used_pct == 55.0


def test_api_key_login_is_kept_but_has_no_usage(codex):
    live().mkdir(parents=True)
    (live() / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "sk-secret", "tokens": None}))
    view = codex.add()
    assert view.kind == "api_key" and "sk-secret" not in json.dumps(view.to_json())
