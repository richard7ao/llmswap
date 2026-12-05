"""Gemini: private homes with file storage forced; the keychain default is left alone."""

from __future__ import annotations

import json

import pytest

from llmswap.providers.base import ProviderError
from llmswap.providers.gemini import GeminiProvider


def seed_login(home, email):
    d = home / ".gemini"
    d.mkdir(parents=True)
    (d / "google_accounts.json").write_text(json.dumps({"active": email, "old": []}))
    (d / "gemini-credentials.json").write_text("iv:tag:ciphertext")


def test_identity_comes_from_google_accounts(tmp_path):
    p = GeminiProvider()
    assert p.read_identity(tmp_path) is None
    seed_login(tmp_path, "g@example.com")
    assert p.read_identity(tmp_path).email == "g@example.com"


def test_add_and_switch_are_refused_with_a_way_forward():
    p = GeminiProvider()
    with pytest.raises(ProviderError, match="keychain"):
        p.add()
    with pytest.raises(ProviderError, match="llmswap run gemini"):
        p.switch("1")


def test_run_always_uses_the_private_home_with_file_storage(monkeypatch, tmp_path):
    p = GeminiProvider()
    monkeypatch.setattr(GeminiProvider, "installed", lambda self: True)
    scratch = tmp_path / "s"
    seed_login(scratch, "g@example.com")
    rec = p._store_login(scratch, p.read_identity(scratch), None)
    spec = p.run_spec(rec.number, ["-p", "hi"])
    assert spec.env["GEMINI_CLI_HOME"] == str(p.store.home(rec.number))
    assert spec.env["GEMINI_FORCE_FILE_STORAGE"] == "true"
    assert spec.argv == ["gemini", "-p", "hi"]
    assert (p.store.home(rec.number) / ".gemini" / "gemini-credentials.json").exists()
