"""Fixtures for the llmswap tests: every home is a temporary directory."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def llmswap_env(tmp_path, monkeypatch):
    """llmswap's root and every provider home point into the test's own tmp dir."""
    root = tmp_path / "llmswap-root"
    monkeypatch.setenv("LLMSWAP_HOME", str(root))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("GEMINI_CLI_HOME", str(tmp_path / "gemini-home"))
    for var in ("OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return root


def jwt(claims: dict) -> str:
    def enc(obj) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


def codex_auth(email: str, account_id: str, plan: str = "plus", *, refresh: str = "r1", exp_in: int = 3600) -> dict:
    return {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": jwt({
                "email": email,
                "https://api.openai.com/auth": {"chatgpt_plan_type": plan, "chatgpt_account_id": account_id},
            }),
            "access_token": jwt({"exp": int(time.time()) + exp_in}),
            "refresh_token": refresh,
            "account_id": account_id,
        },
        "last_refresh": "2026-12-05T00:00:00Z",
    }


def write_codex_login(home: Path, email: str, account_id: str, **kw) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(json.dumps(codex_auth(email, account_id, **kw)))
