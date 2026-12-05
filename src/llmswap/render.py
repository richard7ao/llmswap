"""Text layout of the account list: bars on a terminal, plain text when piped."""

from __future__ import annotations

import io
import shutil
import sys
import time

from rich.console import Console
from rich.text import Text

from claude_swap import printer
from claude_swap.usage_bars import Palette, bar_cells

from llmswap.model import AccountView, Window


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


def account_text(v: AccountView, now: float, bar_w: int = 24, pal: Palette = Palette.DARK) -> Text:
    """One account as Rich text: a header line, then a bar per window."""
    out = Text()
    out.append("  ")
    out.append(v.number, style=f"bold {pal.accent}")
    out.append("  " + (v.alias or v.email or "(no email)"), style="bold" if v.active else "")
    if v.alias and v.email:
        out.append(f"  <{v.email}>", style=pal.muted)
    if v.plan:
        out.append(f"  [{v.plan}]", style=pal.info)
    if v.active:
        out.append("  ● active", style=pal.sev_ok)
    if v.disabled:
        out.append("  (disabled)", style=pal.muted)
    out.append("\n")
    for w in v.usage.windows:
        pct = w.effective_pct(now)
        out.append(f"     {w.key:>4}  ", style=pal.muted)
        out.append_text(bar_cells(pct, bar_w, palette=pal))
        out.append(f" {'?' if pct is None else f'{pct:.0f}%':>4}", style=pal.severity(pct))
        tail = "idle" if w.resets_at is None else ("reset" if w.passed(now) else f"resets in {countdown(w.resets_at - now)}")
        out.append(f"  {tail}\n", style=pal.muted)
    if v.note and (v.usage.error or not v.usage.windows):
        out.append(f"          {v.note}\n", style=pal.sev_warn if v.usage.error else pal.muted)
    return out


def render_rich(groups: list[tuple[str, list[AccountView], bool]], now: float | None = None) -> str:
    now = time.time() if now is None else now
    pal = Palette.DARK
    out = Text()
    width = min(shutil.get_terminal_size((100, 24)).columns, 110)
    bar_w = max(12, min(30, width - 50))
    for display, views, installed in groups:
        out.append(display, style=f"bold {pal.accent}")
        if not installed:
            out.append("  (not installed)", style=pal.muted)
        out.append("\n")
        if not views:
            out.append("  no accounts saved\n", style=pal.muted)
        for v in views:
            out.append_text(account_text(v, now, bar_w, pal))
        out.append("\n")
    buf = io.StringIO()
    Console(file=buf, force_terminal=printer.colors_enabled(), width=width, color_system="truecolor" if printer.colors_enabled() else None, highlight=False).print(out, end="")
    return buf.getvalue().rstrip() + "\n"


def render(groups, now: float | None = None) -> str:
    if sys.stdout.isatty():
        return render_rich(groups, now)
    return render_plain(groups, now)
