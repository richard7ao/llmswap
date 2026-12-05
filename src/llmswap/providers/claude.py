"""Claude Code, through claude-swap's own machinery.

Everything claude-swap does stays in the ``claude_swap`` package (slots, the
Keychain, locks shared with Claude Code, usage polling, auto-switch, session
mode). This adapter only maps it onto the provider interface. Claude accounts
live in claude-swap's backup root, so an existing claude-swap install's
accounts show up here unchanged.

Usage windows are the ``five_hour`` and ``seven_day`` entries of a stored
``UsageEntry.last_good``: ``pct`` 0-100 and an ISO ``resets_at`` (seen in claude-swap
1.4.0 on a live account). ``utilization`` is accepted too, the key of Anthropic's raw
usage response.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
from datetime import datetime

from llmswap.model import AccountView, UsageReading, Window
from llmswap.providers.base import Provider, ProviderError, RunSpec, WarmOutcome, resolve_ref

_WINDOWS = (("five_hour", "5h", 18000), ("seven_day", "7d", 604800))


def _iso_epoch(value) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def windows_from_usage(usage: dict | None) -> tuple[Window, ...]:
    if not isinstance(usage, dict):
        return ()
    out = []
    for key, short, seconds in _WINDOWS:
        w = usage.get(key)
        if not isinstance(w, dict):
            continue
        util = w.get("pct", w.get("utilization"))
        out.append(
            Window(
                key=short,
                used_pct=float(util) if util is not None else None,
                resets_at=_iso_epoch(w.get("resets_at")),
                seconds=seconds,
            )
        )
    return tuple(out)


class ClaudeProvider(Provider):
    id = "claude"
    display = "Claude Code"
    binary = "claude"
    capabilities = frozenset({"switch", "run", "usage", "warm"})

    def _switcher(self):
        from claude_swap.switcher import ClaudeAccountSwitcher

        return ClaudeAccountSwitcher()

    def _snapshot(self, *, refresh: bool):
        from claude_swap.snapshot_source import SnapshotSource

        return SnapshotSource(self._switcher()).take(store_only=not refresh)

    def accounts(self, *, refresh: bool = False) -> list[AccountView]:
        try:
            snap = self._snapshot(refresh=refresh)
        except Exception:
            return []
        out = []
        for acc in snap.accounts:
            usage = acc.usage
            note = usage.sentinel or ""
            reading = UsageReading(
                windows=windows_from_usage(usage.last_good),
                fetched_at=usage.fetched_at,
                error=usage.sentinel or usage.last_error,
            )
            from claude_swap import subscription

            plan = subscription.plan_label(acc.subscription_plan) or ""
            out.append(
                AccountView(
                    provider=self.id,
                    number=str(acc.number),
                    email=acc.email,
                    plan=plan or acc.org_name,
                    alias=acc.alias,
                    active=acc.is_active,
                    disabled=acc.disabled,
                    kind=acc.kind,
                    usage=reading,
                    note=note,
                )
            )
        return out

    def refresh_usage(self, refs=None, *, force: bool = False) -> None:
        with contextlib.suppress(Exception):
            self._snapshot(refresh=True)

    def _quiet(self, fn, *args, **kwargs):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                return fn(*args, **kwargs)
            except SystemExit as exc:
                raise ProviderError(buf.getvalue().strip() or "claude-swap refused") from exc
            except ProviderError:
                raise
            except Exception as exc:
                raise ProviderError(str(exc) or exc.__class__.__name__) from exc

    def add(self, *, slot: str | None = None) -> AccountView:
        self._quiet(self._switcher().add_account, int(slot) if slot else None, True)
        views = self.accounts()
        return next((v for v in views if v.active), views[-1])

    def login(self, *, slot: str | None = None, device: bool = False) -> AccountView:
        self._quiet(self._switcher().login_account, slot)
        views = self.accounts()
        return views[-1]

    def remove(self, ref: str) -> None:
        self._quiet(self._switcher().remove_account, ref, True)

    def switch(self, ref: str | None = None) -> AccountView:
        sw = self._switcher()
        self._quiet(sw.switch_to, ref) if ref else self._quiet(sw.switch)
        return next((v for v in self.accounts() if v.active), None) or self.accounts()[0]

    def run_spec(self, ref: str, args: list[str]) -> RunSpec:
        raise ProviderError("claude runs through claude-swap's session mode; use run()")

    def run(self, ref: str, args: list[str]) -> None:
        from claude_swap import cli

        cli._run_command([ref, "--", *args] if args else [ref])

    def set_alias(self, ref: str, alias: str) -> None:
        self._quiet(self._switcher().set_alias, ref, alias)

    def set_disabled(self, ref: str, disabled: bool) -> None:
        self._quiet(self._switcher().set_account_disabled, ref, disabled)

    def warm(self, ref: str, *, prompt: str, model: str | None = None) -> WarmOutcome:
        """Ping as ``ref`` through a session profile, so the live login stays put."""
        from claude_swap.session import SessionManager

        sw = self._switcher()
        view = resolve_ref(self.accounts(), ref)
        if view is None:
            return WarmOutcome(False, "account not found")
        if view.kind == "api_key":
            return WarmOutcome(False, "api key account has no window")
        env = dict(os.environ)
        env.pop("ANTHROPIC_API_KEY", None)
        if not view.active:
            try:
                session_dir, _, _ = self._quiet(SessionManager(sw).setup_session, view.number, False)
            except ProviderError as exc:
                return WarmOutcome(False, str(exc)[:120])
            env["CLAUDE_CONFIG_DIR"] = str(session_dir)
        argv = [
            "claude", "-p", prompt, "--model", model or "haiku", "--output-format", "text",
            "--no-session-persistence", "--disable-slash-commands",
        ]
        scratch = tempfile.mkdtemp(prefix="llmswap-warm-")
        try:
            proc = subprocess.run(
                argv, env=env, cwd=scratch, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
            )
        except FileNotFoundError:
            return WarmOutcome(False, "`claude` not found")
        except subprocess.TimeoutExpired:
            return WarmOutcome(False, "timed out", ambiguous=True)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        return WarmOutcome(proc.returncode == 0, "ok" if proc.returncode == 0 else f"exit {proc.returncode}")
