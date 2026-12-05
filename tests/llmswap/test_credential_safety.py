"""The credential edge cases: nothing a user has only one copy of may be lost."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from llmswap.model import Identity
from llmswap.providers import codex as codex_mod
from llmswap.providers.base import ProviderError
from llmswap.providers.codex import CodexProvider

from tests.llmswap.conftest import codex_auth, write_codex_login


@pytest.fixture
def codex():
    return CodexProvider()


def live():
    return codex_mod.codex_home()


def two_accounts(codex):
    write_codex_login(live(), "a@x.io", "a"); codex.add()
    write_codex_login(live(), "b@x.io", "b"); codex.add()
    codex.switch("1")


# B1 ---------------------------------------------------------------------
@pytest.mark.parametrize("body", ["{not json", '{"auth_mode": "chatgpt", "tokens": {"access_token": "x", "refresh_token": "only-copy"}}'])
def test_an_unreadable_live_login_is_never_overwritten(codex, body):
    two_accounts(codex)
    (live() / "auth.json").write_text(body)
    with pytest.raises(ProviderError, match="cannot be read"):
        codex.switch("2")
    assert (live() / "auth.json").read_text() == body


def test_an_unreadable_live_login_that_a_slot_already_holds_may_be_replaced(codex):
    two_accounts(codex)
    (live() / "auth.json").write_text("{broken")
    (codex.store.home("1") / "auth.json").write_text("{broken")
    assert codex.switch("2").email == "b@x.io"


# B2 ---------------------------------------------------------------------
def test_switch_refuses_an_account_a_session_is_running_as(codex):
    two_accounts(codex)
    held = codex.store.lease("2")
    assert held.acquire(timeout=0)
    try:
        with pytest.raises(ProviderError, match="in use by a running"):
            codex.switch("2")
        assert json.loads((live() / "auth.json").read_text())["tokens"]["account_id"] == "a"
    finally:
        held.release()
    assert codex.switch("2").active


def test_run_holds_the_lease_while_the_cli_lives(codex, monkeypatch):
    two_accounts(codex)
    seen = {}

    def fake_call(argv, env):
        lease = codex.store.lease("2")
        seen["free_during_run"] = lease.acquire(timeout=0)
        if seen["free_during_run"]:
            lease.release()
        return 0

    monkeypatch.setattr(subprocess, "call", fake_call)
    with pytest.raises(SystemExit) as exc:
        codex.run("2", ["exec", "x"])
    assert exc.value.code == 0 and seen["free_during_run"] is False
    lease = codex.store.lease("2")
    assert lease.acquire(timeout=0)  # released afterwards
    lease.release()


def test_warm_and_usage_skip_an_account_in_use(codex, monkeypatch):
    two_accounts(codex)
    held = codex.store.lease("2")
    held.acquire(timeout=0)
    try:
        assert codex.warm("2", prompt="p").detail == "account is in use by a running session"
        called = []
        monkeypatch.setattr(codex_mod, "rpc_rate_limits", lambda h: called.append(h) or {})
        codex.refresh_usage(["2"], force=True)
        assert not called and codex.accounts()[1].usage.error == "in use"
    finally:
        held.release()


def test_capture_keeps_the_newer_copy(codex):
    write_codex_login(live(), "a@x.io", "a", refresh="fresh"); codex.add()
    write_codex_login(live(), "b@x.io", "b"); codex.add()
    codex.switch("1")
    # The live copy is older than the slot's (slot refreshed by a `run` session).
    slot = codex.store.home("1") / "auth.json"
    data = json.loads(slot.read_text()); data["tokens"]["refresh_token"] = "newest"; data["last_refresh"] = "2026-12-06T00:00:00Z"
    slot.write_text(json.dumps(data))
    codex.switch("2")
    assert json.loads(slot.read_text())["tokens"]["refresh_token"] == "newest"


# B3 ---------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["keyring", "auto"])
def test_keyring_store_is_refused_with_the_fix(codex, mode):
    live().mkdir(parents=True)
    (live() / "config.toml").write_text(f'cli_auth_credentials_store = "{mode}"\n')
    with pytest.raises(ProviderError, match='Set it to "file"'):
        codex.add()
    with pytest.raises(ProviderError, match="keyring"):
        codex.switch("1")


# S1 ---------------------------------------------------------------------
def test_remove_moves_the_slot_aside_instead_of_deleting_it(codex):
    two_accounts(codex)
    codex.remove("2")
    assert [v.number for v in codex.accounts()] == ["1"]
    kept = list((codex.store.base / "removed").glob("2-*/home/auth.json"))
    assert len(kept) == 1 and json.loads(kept[0].read_text())["tokens"]["account_id"] == "b"


# S2 ---------------------------------------------------------------------
def test_a_half_written_login_is_not_copied_into_a_slot(codex, monkeypatch):
    write_codex_login(live(), "a@x.io", "a"); codex.add()
    good = (codex.store.home("1") / "auth.json").read_text()
    monkeypatch.setattr(time, "sleep", lambda s: None)
    (live() / "auth.json").write_text('{"tokens": {"id_tok')
    with pytest.raises(ProviderError, match="mid-write"):
        codex._copy_auth(live(), codex.store.home("1"))
    assert (codex.store.home("1") / "auth.json").read_text() == good


# S4 ---------------------------------------------------------------------
def test_one_email_in_two_workspaces_is_two_accounts():
    personal = Identity(email="me@x.io", account_id="ws-personal")
    team = Identity(email="me@x.io", account_id="ws-team")
    assert not personal.same_account(team)
    assert personal.same_account(Identity(email="me@x.io", account_id="ws-personal"))
    assert not personal.same_account(Identity(email="me@x.io"))
    assert Identity(email="me@x.io").same_account(Identity(email="me@x.io"))


def test_two_workspaces_of_one_email_get_two_slots(codex):
    write_codex_login(live(), "me@x.io", "ws-personal"); codex.add()
    write_codex_login(live(), "me@x.io", "ws-team"); codex.add()
    assert [v.number for v in codex.accounts()] == ["1", "2"]


# S6 ---------------------------------------------------------------------
def test_a_window_nobody_started_reads_as_cold():
    now = 1_000_000.0
    payload = {"rate_limit": {"primary_window": {"used_percent": 0, "limit_window_seconds": 18000, "reset_at": now + 18000}, "secondary_window": {"used_percent": 3, "limit_window_seconds": 604800, "reset_at": now + 100000}}}
    five, week = codex_mod.windows_from_payload(payload, now=now)[0]
    assert five.resets_at is None and not five.running(now)
    assert week.resets_at == now + 100000


# B5 ---------------------------------------------------------------------
def test_concurrent_usage_writes_all_survive(tmp_path):
    import threading

    from llmswap.model import UsageReading
    from llmswap.usage_cache import UsageCache

    for _ in range(50):
        base = tmp_path / f"c{_}"
        cache = UsageCache(base)
        workers = [threading.Thread(target=cache.put, args=(str(n), UsageReading())) for n in range(8)]
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        assert {str(n) for n in range(8)} == set(cache._load())


def test_removing_an_account_in_use_is_refused(codex):
    two_accounts(codex)
    lease = codex.store.lease("2")
    assert lease.acquire(timeout=0)
    try:
        with pytest.raises(ProviderError, match="in use"):
            codex.remove("2")
    finally:
        lease.release()
    assert codex.store.home("2").exists()
    codex.remove("2")


def test_running_sessions_counts_processes_and_survives_a_missing_tool(codex, monkeypatch):
    class R:
        stdout = "123\n456\n"

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    assert codex.running_sessions() == 2

    def boom(*a, **k):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", boom)
    assert codex.running_sessions() == 0
