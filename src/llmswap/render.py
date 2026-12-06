"""Text layout of the account list: bars on a terminal, plain text when piped."""

from __future__ import annotations

import io
import shutil
import sys
import time

from rich.console import Console
from rich.text import Text

from claude_swap import printer

from llmswap.model import AccountView, Window
from llmswap.recommend import recommend


def countdown(seconds: float) -> str:
    seconds = max(0, int(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def window_text(w: Window, now: float) -> str:
    pct = w.effective_pct(now)
    figure = "?" if pct is None else f"{pct:.0f}%"
    if w.resets_at is None:
        tail = "idle (starts on first use)"
    elif w.passed(now):
        tail = "reset"
    else:
        tail = f"resets in {countdown(w.resets_at - now)}"
    return f"{w.key:>4}  {figure:>4}  {tail}"


def header(v: AccountView) -> str:
    bits = [v.number, v.alias or v.email or "(no email)"]
    if v.alias and v.email:
        bits.append(f"<{v.email}>")
    if v.plan:
        bits.append(f"[{v.plan}]")
    if v.active:
        bits.append("* active")
    if v.disabled:
        bits.append("(disabled)")
    return "  ".join(bits)


def render_plain(groups: list[tuple[str, list[AccountView], bool]], now: float | None = None) -> str:
    now = time.time() if now is None else now
    lines: list[str] = []
    for display, views, installed in groups:
        suffix = "" if installed else "  (not installed)"
        lines.append(f"{display}{suffix}")
        if not views:
            lines.append("  no accounts saved")
        rec = recommend(views, now)
        if rec:
            lines.append("  " + rec.text)
        for v in views:
            lines.append("  " + header(v))
            for w in v.usage.windows:
                lines.append("      " + window_text(w, now))
            if v.note and not v.usage.windows:
                lines.append(f"      {v.note}")
            elif v.note and v.usage.error:
                lines.append(f"      ! {v.note}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# One accent for what to act on (the active mark, the recommendation, key
# letters). Usage colour means "act now": neutral below 70%, yellow from 70%,
# red from 90%. ANSI names, so the colours follow the terminal's theme.
ACCENT = "cyan"
WARN_PCT = 70.0
CRIT_PCT = 90.0
BAR_W = 24
FILL, TRACK = "━", "─"


def usage_style(pct: float | None) -> str:
    if pct is None:
        return "dim"
    if pct >= CRIT_PCT:
        return "red"
    if pct >= WARN_PCT:
        return "yellow"
    return ""


def bar(pct: float | None, width: int = BAR_W) -> Text:
    """A heavy fill on a dim track; no fill when there is no reading."""
    filled = 0 if pct is None else min(width, max(0, round(pct / 100 * width)))
    if pct is not None and pct > 0 and filled == 0:
        filled = 1
    out = Text()
    out.append(FILL * filled, style=usage_style(pct))
    out.append(TRACK * (width - filled), style="dim")
    return out


def bar_str(pct: float | None, width: int) -> str:
    """The same bar as plain text, for surfaces that cannot colour (menu bar items)."""
    return bar(pct, width).plain


def window_row(w: Window, now: float, label_w: int = 3, bar_w: int = BAR_W) -> Text:
    """``5h  ━━━━────  63%  resets 1h 41m``: label, bar, percent and reset in fixed columns."""
    pct = w.effective_pct(now)
    out = Text()
    out.append(f"{w.key:<{label_w}} ", style="dim")
    idle = w.resets_at is None
    out.append_text(bar(None if idle else pct, bar_w))
    figure = "idle" if idle else ("?" if pct is None else f"{pct:.0f}%")
    out.append(f"  {figure:>4}", style="dim" if idle else usage_style(pct))
    if not idle:
        out.append("  " + ("reset" if w.passed(now) else f"resets {countdown(w.resets_at - now)}"), style="dim")
    return out


def account_text(v: AccountView, now: float, bar_w: int = BAR_W, warm: bool = False) -> Text:
    """One account as Rich text: a header line, then a row per window."""
    out = Text()
    out.append("  ")
    out.append("●" if v.active else "○", style=ACCENT if v.active else "dim")
    out.append(f" {v.number}  ")
    out.append(v.alias or v.email or "(no email)", style="bold" if v.active else "")
    if v.alias and v.email:
        out.append(f"  {v.email}", style="dim")
    if v.plan:
        out.append(f"  {v.plan}", style="dim")
    if v.disabled:
        out.append("  disabled", style="dim")
    if warm:
        out.append("  ↻ warm", style="dim")
    out.append("\n")
    label_w = max([3, *(len(w.key) for w in v.usage.windows)])
    for w in v.usage.windows:
        out.append("       ")
        out.append_text(window_row(w, now, label_w, bar_w))
        out.append("\n")
    if v.note and (v.usage.error or not v.usage.windows):
        out.append(f"       {'! ' if v.usage.error else ''}{v.note}\n", style="yellow" if v.usage.error else "dim")
    elif not v.usage.windows:
        out.append("       no usage reported\n", style="dim")
    return out


def provider_head(display: str, installed: bool, views: list[AccountView], now: float) -> Text:
    """The provider name, then the one-line recommendation when there is a choice."""
    out = Text(display, style="bold")
    if not installed:
        out.append("  (not installed)", style="dim")
    out.append("\n")
    rec = recommend(views, now)
    if rec:
        out.append(f"  {rec.text}\n", style=ACCENT)
    return out


def render_rich(groups: list[tuple[str, list[AccountView], bool]], now: float | None = None) -> str:
    now = time.time() if now is None else now
    out = Text()
    width = min(shutil.get_terminal_size((100, 24)).columns, 110)
    bar_w = max(12, min(BAR_W, width - 40))
    for display, views, installed in groups:
        out.append_text(provider_head(display, installed, views, now))
        if not views:
            out.append("  no accounts saved\n", style="dim")
        for v in views:
            out.append("\n")
            out.append_text(account_text(v, now, bar_w))
        out.append("\n\n")
    buf = io.StringIO()
    Console(file=buf, force_terminal=printer.colors_enabled(), width=width, color_system="truecolor" if printer.colors_enabled() else None, highlight=False).print(out, end="")
    return buf.getvalue().rstrip() + "\n"


def render(groups, now: float | None = None) -> str:
    if sys.stdout.isatty():
        return render_rich(groups, now)
    return render_plain(groups, now)
