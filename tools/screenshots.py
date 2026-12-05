"""Regenerate docs/img/*.svg from made-up accounts (no real logins involved).

    uv run python tools/screenshots.py
"""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path

from rich.console import Console

from llmswap import render, tui
from llmswap.model import AccountView, UsageReading, Window
from llmswap.providers import registry

OUT = Path(__file__).resolve().parent.parent / "docs" / "img"
H = 3600


def win(key, pct, in_s, secs):
    return Window(key, pct, time.time() + in_s if in_s is not None else None, secs)


def demo_rows():
    now = time.time()
    fetched = now - 40
    five, week = 18000, 604800

    def acct(p, n, email, plan, w5, w7, active=False, alias="", disabled=False):
        wins = tuple(w for w in (w5, w7) if w)
        return AccountView(p, str(n), email, plan, alias, active, disabled, usage=UsageReading(wins, fetched_at=fetched))

    claude = [
        acct("claude", 1, "ana@studio.dev", "Max 5x", win("5h", 63, 1.7 * H, five), win("7d", 41, 3.2 * 86400, week), True),
        acct("claude", 2, "ana.work@acme.io", "Team", win("5h", 12, 4.1 * H, five), win("7d", 22, 5.0 * 86400, week), alias="work"),
        acct("claude", 3, "ana.spare@gmail.com", "Pro", Window("5h", 0.0, None, five), win("7d", 3, 6.1 * 86400, week)),
    ]
    codex = [
        acct("codex", 1, "ana@studio.dev", "pro", win("5h", 91, 0.6 * H, five), win("7d", 58, 2.4 * 86400, week), True),
        acct("codex", 2, "ana.work@acme.io", "plus", win("5h", 8, 3.3 * H, five), win("7d", 15, 4.8 * 86400, week)),
    ]
    gemini = [acct("gemini", 1, "ana@studio.dev", "", None, None)]
    return [("claude", "Claude Code", claude, True), ("codex", "Codex", codex, True), ("gemini", "Gemini CLI", gemini, True)]


def list_svg():
    rows = demo_rows()
    groups = [(d, v, i) for _p, d, v, i in rows]
    console = Console(record=True, width=92, file=io.StringIO(), force_terminal=True, color_system="truecolor")
    from claude_swap.usage_bars import Palette  # noqa: F401

    text = render.render_rich(groups)
    console.print(__import__("rich.text", fromlist=["Text"]).Text.from_ansi(text))
    (OUT / "list.svg").write_text(console.export_svg(title="llmswap list"))


async def dashboard_svg():
    rows = demo_rows()
    tui.collect = lambda refresh: rows
    from llmswap import config

    app = tui.build_app()
    async with app.run_test(size=(96, 44)) as pilot:
        await pilot.pause(0.6)
        app.query_one("#accounts").highlighted = 1
        await pilot.pause(0.2)
        (OUT / "dashboard.svg").write_text(app.export_screenshot(title="llmswap"))


if __name__ == "__main__":
    import os
    import tempfile

    os.environ["LLMSWAP_HOME"] = tempfile.mkdtemp()
    os.environ["HOME"] = tempfile.mkdtemp()
    OUT.mkdir(parents=True, exist_ok=True)
    list_svg()
    asyncio.run(dashboard_svg())
    print("wrote", OUT)
