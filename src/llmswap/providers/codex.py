"""OpenAI Codex CLI.

Evidence (Codex CLI 0.174.0 and the ``openai/codex`` source of 5 Dec 2026):

* The home is ``$CODEX_HOME`` or ``~/.codex``. With the default
  ``cli_auth_credentials_store = "file"`` the login is ``<home>/auth.json``
  (``AuthDotJson``: ``auth_mode``, ``OPENAI_API_KEY``, ``tokens{id_token,
  access_token, refresh_token, account_id}``, ``last_refresh``). ``keyring`` and
  ``auto`` keep it in the OS keyring instead, which llmswap cannot swap; such a
  login is reported with a hint.
* The id token's claims carry the email and, under
  ``https://api.openai.com/auth``, ``chatgpt_plan_type`` and
  ``chatgpt_account_id``.
* Usage is ``GET https://chatgpt.com/backend-api/wham/usage`` with the access
  token as bearer and ``ChatGPT-Account-Id``. ``rate_limit.primary_window`` and
  ``secondary_window`` hold ``used_percent``, ``limit_window_seconds`` and
  ``reset_at`` (epoch seconds); the window is 5 h or 7 d by its length.
* ``codex app-server`` (stdio JSON lines) answers ``account/rateLimits/read``
  with the same numbers, and refreshes and saves the login itself. That is how
  an idle account with an expired access token is read: Codex rotates its own
  refresh token, llmswap never does.
* ``codex logout`` revokes the refresh token on the server, so llmswap never
  runs it.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import subprocess
import threading
import time
import tomllib
from datetime import datetime
from pathlib import Path

from llmswap import __version__
from llmswap.httpjson import HttpFailure, get_json
from llmswap.jwt import claims
from llmswap.model import Identity, Window
from llmswap.providers.base import ProfileProvider, UsageError

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
EXPIRY_SKEW_S = 120


def codex_home() -> Path:
    env = os.environ.get("CODEX_HOME")
    return Path(env) if env else Path.home() / ".codex"


def _read_auth(home: Path) -> dict | None:
    try:
        data = json.loads((home / "auth.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


COLD_SLACK_S = 90


def _window(used, seconds, reset_at, now: float) -> Window:
    """A window as the account's usage shows it.

    Codex reports a window nobody has started as 0% used with a reset a full
    window away (ccswap documents the same reading). That is a cold window: no
    ``resets_at``, so the next request is what starts it.
    """
    cold = (
        used == 0
        and seconds
        and reset_at
        and reset_at - now >= seconds - COLD_SLACK_S
    )
    return Window(
        key=Window.key_for_seconds(seconds),
        used_pct=float(used) if used is not None else None,
        resets_at=None if cold or not reset_at else float(reset_at),
        seconds=seconds,
    )


def windows_from_payload(payload: dict, now: float | None = None) -> tuple[list[Window], str | None]:
    """Turn a ``wham/usage`` payload into windows and the plan label."""
    now = time.time() if now is None else now
    out: list[Window] = []
    limit = payload.get("rate_limit") or {}
    for name in ("primary_window", "secondary_window"):
        w = limit.get(name)
        if not isinstance(w, dict):
            continue
        out.append(_window(w.get("used_percent"), w.get("limit_window_seconds"), w.get("reset_at"), now))
    return out, payload.get("plan_type")


def windows_from_rpc(result: dict, now: float | None = None) -> list[Window]:
    now = time.time() if now is None else now
    snap = result.get("rateLimits") or {}
    by_id = result.get("rateLimitsByLimitId") or {}
    snap = by_id.get("codex") or snap
    out = []
    for name in ("primary", "secondary"):
        w = snap.get(name)
        if not isinstance(w, dict):
            continue
        mins = w.get("windowDurationMins")
        out.append(_window(w.get("usedPercent"), mins * 60 if mins else None, w.get("resetsAt"), now))
    return out


def rpc_rate_limits(home: Path, *, timeout: float = 25.0) -> dict:
    """Ask a short-lived ``codex app-server`` for ``account/rateLimits/read``."""
    env = dict(os.environ, CODEX_HOME=str(home))
    try:
        proc = subprocess.Popen(
            ["codex", "-c", 'cli_auth_credentials_store="file"', "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
        )
    except OSError:
        raise UsageError("codex not installed") from None

    def send(obj: dict) -> None:
        assert proc.stdin
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:  # a thread, because pipes cannot be select()ed on Windows
        assert proc.stdout
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()

    def read_until(msg_id: int) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise UsageError("read failed") from None
            if line is None:
                raise UsageError("read failed")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == msg_id:
                return msg

    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "llmswap", "title": "llmswap", "version": __version__}}})
        read_until(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        reply = read_until(2)
    finally:
        proc.kill()
        proc.wait(timeout=5)
    if "error" in reply:
        raise UsageError("token expired")
    return reply.get("result") or {}


class CodexProvider(ProfileProvider):
    id = "codex"
    display = "Codex"
    binary = "codex"
    capabilities = frozenset({"switch", "run", "usage", "warm"})
    home_env = "CODEX_HOME"
    override_env = ("OPENAI_API_KEY", "CODEX_API_KEY")
    auth_files = ("auth.json",)
    shared_entries = ("config.toml", "AGENTS.md", "AGENTS.override.md", "rules", "prompts", "skills")

    def live_home(self) -> Path:
        return codex_home()

    def read_identity(self, home: Path) -> Identity | None:
        auth = _read_auth(home)
        if not auth:
            return None
        tokens = auth.get("tokens")
        if isinstance(tokens, dict) and tokens.get("id_token"):
            c = claims(tokens["id_token"])
            auth_claims = c.get("https://api.openai.com/auth") or {}
            profile = c.get("https://api.openai.com/profile") or {}
            return Identity(
                email=str(c.get("email") or profile.get("email") or ""),
                account_id=str(tokens.get("account_id") or auth_claims.get("chatgpt_account_id") or ""),
                plan=str(auth_claims.get("chatgpt_plan_type") or ""),
                kind="oauth",
            )
        key = auth.get("OPENAI_API_KEY")
        if key:
            digest = hashlib.sha256(str(key).encode()).hexdigest()[:12]
            return Identity(email="", account_id=f"key-{digest}", plan="api key", kind="api_key")
        return None

    def store_problem(self) -> str | None:
        """Codex keeps its login in the OS keyring when `config.toml` says so; llmswap swaps files."""
        try:
            cfg = tomllib.loads((self.live_home() / "config.toml").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        mode = cfg.get("cli_auth_credentials_store")
        if mode in ("keyring", "auto"):
            return (
                f'Codex is set to keep its login in the OS keyring (cli_auth_credentials_store = "{mode}" in '
                f'{self.live_home() / "config.toml"}), so there is no auth.json for llmswap to save or swap. '
                'Set it to "file", run `codex login` again, then retry.'
            )
        return None

    def freshness(self, home: Path) -> float:
        auth = _read_auth(home) or {}
        stamp = auth.get("last_refresh")
        if isinstance(stamp, str):
            try:
                return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        return super().freshness(home)

    def login_argv(self, *, device: bool) -> list[str]:
        argv = ["codex", "-c", 'cli_auth_credentials_store="file"', "login"]
        if device:
            argv.append("--device-auth")
        return argv

    def run_spec(self, ref, args):
        spec = super().run_spec(ref, args)
        if spec.env:  # a private home: force the file store so nothing lands in the keyring
            spec.argv[1:1] = ["-c", 'cli_auth_credentials_store="file"']
        return spec

    def fetch_windows(self, home: Path, *, may_refresh: bool):
        auth = _read_auth(home)
        tokens = (auth or {}).get("tokens")
        if not isinstance(tokens, dict) or not tokens.get("access_token"):
            raise UsageError("no usage for api key" if (auth or {}).get("OPENAI_API_KEY") else "not signed in")
        exp = claims(tokens["access_token"]).get("exp")
        fresh = isinstance(exp, (int, float)) and exp > time.time() + EXPIRY_SKEW_S
        if fresh:
            headers = {"Authorization": f"Bearer {tokens['access_token']}"}
            if tokens.get("account_id"):
                headers["ChatGPT-Account-Id"] = str(tokens["account_id"])
            try:
                windows, plan = windows_from_payload(get_json(USAGE_URL, headers))
                return windows, plan
            except HttpFailure as exc:
                if exc.status not in (401, 403):
                    raise UsageError(f"http {exc.status}" if exc.status else "network") from None
        if not may_refresh:
            raise UsageError("token expired")
        return windows_from_rpc(rpc_rate_limits(home)), None

    def warm_argv(self, prompt: str, model: str | None) -> list[str]:
        argv = [
            "codex", "-c", 'cli_auth_credentials_store="file"',
            "-c", 'model_reasoning_effort="low"',
            "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "--color", "never",
        ]
        if model:
            argv += ["-m", model]
        return [*argv, prompt]
