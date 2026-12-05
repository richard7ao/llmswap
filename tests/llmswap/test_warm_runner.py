"""One warm-up pass end to end against a fake provider."""

from __future__ import annotations

import time
from datetime import datetime

import pytest

from llmswap.config import AccountWarm, WarmConfig
from llmswap.model import AccountView, UsageReading, Window
from llmswap.providers import registry
from llmswap.providers.base import Provider, WarmOutcome
from llmswap.warm import runner


class FakeProvider(Provider):
    id = "fake"
    display = "Fake"
    binary = "sh"
    capabilities = frozenset({"usage", "warm"})

    def __init__(self):
        self.cold = True
        self.pings = []
        self.ok = True

    def accounts(self, *, refresh=False):
        w = Window("5h", 0.0, None if self.cold else time.time() + 18000, 18000)
        return [AccountView("fake", "1", "a@x.io", usage=UsageReading((w,), fetched_at=time.time()))]

    def warm(self, ref, *, prompt, model=None):
        self.pings.append((ref, prompt, model))
        if self.ok:
            self.cold = False
        return WarmOutcome(self.ok, "ok" if self.ok else "exit 1")

    def refresh_usage(self, refs=None, *, force=False):
        pass

    add = login = remove = switch = run_spec = run = set_alias = set_disabled = lambda *a, **k: None


@pytest.fixture
def fake(monkeypatch):
    p = FakeProvider()
    monkeypatch.setattr(registry, "get", lambda pid: p)
    return p


def cfg(**kw) -> WarmConfig:
    return WarmConfig(enabled=True, accounts={"fake:1": AccountWarm(model="mini")}, **kw)


def tick(fake, **kw):
    return runner.tick(cfg=kw.pop("cfg", cfg()), sleep=lambda s: None, **kw)


def test_disabled_config_does_nothing(fake):
    assert runner.tick(cfg=WarmConfig(enabled=False, accounts={"fake:1": AccountWarm()})) == []
    assert fake.pings == []


def test_cold_account_is_pinged_once_then_left_alone(fake):
    (line,) = tick(fake)
    assert line.action == "pinged" and fake.pings == [("1", "Reply with the single word: ok", "mini")]
    (line,) = tick(fake)
    assert line.action == "skipped" and len(fake.pings) == 1


def test_dry_run_sends_nothing(fake):
    (line,) = tick(fake, dry_run=True)
    assert line.action == "would-ping" and fake.pings == []


def test_failure_is_recorded_and_retried_later(fake):
    fake.ok = False
    (line,) = tick(fake)
    assert line.action == "failed"
    (line,) = tick(fake)
    assert line.action == "skipped" and "retrying" in line.detail
    assert runner.load_state()["fake:1"]["fail_count"] == 1
    assert len(fake.pings) == 1


def test_quiet_hours_block_the_ping(fake):
    now = datetime.now().astimezone().replace(hour=12, minute=0)
    (line,) = tick(fake, cfg=cfg(quiet_start="11:00", quiet_end="13:00"), now=now)
    assert line.action == "skipped" and line.detail == "quiet hours" and fake.pings == []


def test_second_pass_while_one_runs_returns_at_once(fake):
    from claude_swap.locking import FileLock
    from llmswap import paths

    held = FileLock(paths.root() / "warm.lock", timeout=0)
    assert held.acquire(timeout=0)
    try:
        (line,) = tick(fake)
        assert "another warm-up pass" in line.detail and fake.pings == []
    finally:
        held.release()


def test_a_stale_or_failed_reading_never_drives_a_ping(fake, monkeypatch):
    real = fake.accounts
    fake.accounts = lambda refresh=False: [AccountView("fake", "1", "a@x.io", usage=UsageReading((Window("5h", 0.0, None, 18000),), fetched_at=time.time() - 3600))]
    (line,) = tick(fake)
    assert line.action == "skipped" and "no fresh usage" in line.detail and fake.pings == []
    fake.accounts = lambda refresh=False: [AccountView("fake", "1", "a@x.io", usage=UsageReading((Window("5h", 0.0, None, 18000),), fetched_at=time.time(), error="http 500"))]
    (line,) = tick(fake)
    assert line.action == "skipped" and fake.pings == []


def test_a_timed_out_ping_keeps_the_guard_so_it_is_not_repeated(fake, monkeypatch):
    fake.warm = lambda ref, prompt, model=None: WarmOutcome(False, "timed out", ambiguous=True)
    (line,) = tick(fake)
    assert line.action == "failed"
    assert runner.load_state()["fake:1"]["last_warm"] > 0
