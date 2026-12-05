"""Claude: llmswap maps claude-swap's accounts onto the provider interface."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from llmswap.providers import claude as claude_mod
from llmswap.providers.claude import ClaudeProvider


def iso(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def test_usage_dict_becomes_five_hour_and_weekly_windows():
    usage = {"five_hour": {"utilization": 12.5, "resets_at": iso(600)}, "seven_day": {"utilization": None, "resets_at": None}, "extra": 1}
    five, week = claude_mod.windows_from_usage(usage)
    assert (five.key, five.used_pct, five.seconds) == ("5h", 12.5, 18000)
    assert 500 < five.resets_at - time.time() < 700
    assert (week.key, week.used_pct, week.resets_at) == ("7d", None, None)
    assert claude_mod.windows_from_usage(None) == ()


def test_stored_last_good_shape_uses_pct():
    """The shape claude-swap 1.4.0 stores on a live account: ``pct``, plus scoped windows we ignore."""
    usage = {
        "seven_day": {"pct": 87.0, "resets_at": iso(3600), "countdown": "1h", "clock": "x"},
        "scoped": [{"name": "Fable", "pct": 8.0, "resets_at": iso(3600)}],
    }
    (week,) = claude_mod.windows_from_usage(usage)
    assert (week.key, week.used_pct) == ("7d", 87.0)


def test_saved_account_shows_up_through_the_provider(temp_home, mock_claude_config, mock_credentials_file):
    p = ClaudeProvider()
    view = p.add()
    assert view.email == "test@example.com" and view.active and view.number == "1"
    (listed,) = p.accounts()
    assert listed.ref == "claude:1"
    assert "test-token" not in json.dumps(listed.to_json())


def test_warm_pings_through_a_session_profile_for_an_idle_account(temp_home, mock_claude_config, mock_credentials_file, monkeypatch):
    p = ClaudeProvider()
    p.add()
    other = {"oauthAccount": {"emailAddress": "other@example.com", "accountUuid": "u2"}}
    (temp_home / ".claude.json").write_text(json.dumps(other))
    (temp_home / ".claude" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "t2", "refreshToken": "r2", "expiresAt": 9999999999999}}))
    p.add()
    calls = {}

    class FakeSessions:
        def __init__(self, sw): pass
        def setup_session(self, ident, share):
            return temp_home / "profile-1", "1", "test@example.com"

    def fake_run(argv, **kw):
        calls.update(argv=argv, env=kw["env"])
        class R: returncode = 0
        return R()

    monkeypatch.setattr("claude_swap.session.SessionManager", FakeSessions)
    monkeypatch.setattr(claude_mod.subprocess, "run", fake_run)
    out = p.warm("1", prompt="ping")
    assert out.ok
    assert calls["argv"][:3] == ["claude", "-p", "ping"] and "haiku" in calls["argv"]
    assert calls["env"]["CLAUDE_CONFIG_DIR"] == str(temp_home / "profile-1")
