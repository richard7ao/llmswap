"""The macOS menu bar: every provider's usage one click away.

``menu_model`` turns the accounts into a plain tree and is tested without a
display. ``run_foreground`` draws it with rumps (the optional ``menubar``
extra). ``llmswap menubar`` keeps that process alive under launchd, reusing
claude-swap's launchd helpers.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from llmswap import paths
from llmswap.model import AccountView
from llmswap.providers.base import ProviderError
from llmswap.render import countdown

LABEL = "com.llmswap.menubar"
REFRESH_S = 60


@dataclass
class Item:
    title: str
    action: tuple[str, str, str] | None = None  # ("switch" | "ping", provider, number)
    children: list["Item"] = field(default_factory=list)
    enabled: bool = True


def title_for(rows: list[tuple[str, str, list[AccountView], bool]], now: float) -> str:
    """The status-item text: the fullest window of any active account."""
    worst = None
    for _pid, _name, views, _installed in rows:
        for v in views:
            if v.active:
                pct = v.usage.worst_pct(now)
                if pct is not None and (worst is None or pct > worst):
                    worst = pct
    return "llmswap" if worst is None else f"{worst:.0f}%"


def _summary(v: AccountView, now: float) -> str:
    bits = []
    for w in v.usage.windows:
        pct = w.effective_pct(now)
        bits.append(f"{w.key} {'?' if pct is None else f'{pct:.0f}%'}")
    return "  ".join(bits) or (v.note or "no usage")


def menu_model(rows: list[tuple[str, str, list[AccountView], bool]], now: float) -> list[Item]:
    out: list[Item] = []
    for pid, display, views, installed in rows:
        out.append(Item(display + ("" if installed else " (not installed)"), enabled=False))
        if not views:
            out.append(Item("   no accounts saved", enabled=False))
        for v in views:
            mark = "● " if v.active else "   "
            sub = [
                Item("   " + (f"{w.key}: " + (f"{p:.0f}% used" if (p := w.effective_pct(now)) is not None else "?")
                              + ("" if w.resets_at is None else f", resets in {countdown(w.resets_at - now)}" if not w.passed(now) else ", reset")),
                     enabled=False)
                for w in v.usage.windows
            ]
            if v.note and v.usage.error:
                sub.append(Item(f"   ! {v.note}", enabled=False))
            sub.append(Item("Switch to this account", ("switch", pid, v.number), enabled=not v.active))
            sub.append(Item("Ping now (start 5h window)", ("ping", pid, v.number)))
            out.append(Item(f"{mark}{v.number}  {v.label}   {_summary(v, now)}", children=sub))
    return out


# -- service ------------------------------------------------------------------
def _program() -> list[str]:
    which = shutil.which("llmswap")
    return [str(Path(os.path.abspath(which)))] if which else [sys.executable, "-m", "llmswap"]


def service_plist() -> bytes:
    from claude_swap import launch_agent as la

    prog = _program()
    out = paths.logs_dir() / "menubar.log"
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [*prog, "menubar", "--foreground"],
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ProcessType": "Interactive",
            "EnvironmentVariables": {"PATH": la._path_env(prog)},
            "StandardOutPath": str(out),
            "StandardErrorPath": str(out),
        }
    )


def install_service() -> Path:
    from claude_swap import launch_agent as la
    from claude_swap.fsutil import atomic_write_bytes

    if sys.platform != "darwin":
        raise ProviderError("the menu bar is macOS only")
    target = la.plist_path(LABEL)
    target.parent.mkdir(parents=True, exist_ok=True)
    paths.logs_dir().mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(target, service_plist())
    la._reload(target, LABEL, None)
    return target


def uninstall_service() -> None:
    from claude_swap import launch_agent as la

    if la.is_loaded(LABEL):
        la._launchctl("bootout", la.service_target(LABEL))
    la.plist_path(LABEL).unlink(missing_ok=True)


# -- the app --------------------------------------------------------------------
def run_foreground() -> int:
    try:
        import AppKit
        import rumps
    except ImportError:
        raise ProviderError("the menu bar needs rumps: uv tool install --force 'llmswap-cli[menubar]'") from None
    import threading

    from llmswap import tui
    from llmswap.providers import registry

    from claude_swap.menubar import ensure_notification_identity

    ensure_notification_identity()
    AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    class App(rumps.App):
        def __init__(self) -> None:
            super().__init__("llmswap", quit_button=None)
            self.rows: list = []
            self._busy = threading.Lock()
            self.timer = rumps.Timer(lambda _t: self.refresh(), REFRESH_S)
            self.timer.start()
            self.refresh(initial=True)

        def refresh(self, initial: bool = False) -> None:
            def work() -> None:
                if not self._busy.acquire(blocking=False):
                    return
                try:
                    self.rows = tui.collect(refresh=not initial)
                finally:
                    self._busy.release()
                self.rebuild()

            threading.Thread(target=work, daemon=True).start()

        def rebuild(self) -> None:
            now = time.time()
            self.title = title_for(self.rows, now)
            self.menu.clear()
            for item in menu_model(self.rows, now):
                self.menu.add(self._menu_item(item))
            self.menu.add(rumps.separator)
            self.menu.add(rumps.MenuItem("Refresh now", callback=lambda _s: self.refresh()))
            self.menu.add(rumps.MenuItem("Quit", callback=lambda _s: rumps.quit_application()))

        def _menu_item(self, item: Item):
            mi = rumps.MenuItem(item.title, callback=self._callback(item) if item.action else None)
            if not item.enabled:
                mi.set_callback(None)
            for child in item.children:
                mi.add(self._menu_item(child))
            return mi

        def _callback(self, item: Item):
            kind, pid, number = item.action

            def go(_sender) -> None:
                def work() -> None:
                    try:
                        p = registry.get(pid)
                        if kind == "switch":
                            p.switch(number)
                            rumps.notification("llmswap", "Switched", f"{p.display} account {number} is now the default.")
                        else:
                            from llmswap import config

                            out = p.warm(number, prompt=config.load_warm().prompt)
                            rumps.notification("llmswap", "Ping", "sent" if out.ok else f"failed: {out.detail}")
                    except ProviderError as exc:
                        rumps.notification("llmswap", "Could not do that", str(exc)[:120])
                    self.refresh()

                threading.Thread(target=work, daemon=True).start()

            return go

    App().run()
    return 0


def run(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[2:] if argv is None else argv)
    if "--foreground" in argv:
        return run_foreground()
    if "--uninstall" in argv:
        uninstall_service()
        print("Menu bar service removed.")
        return 0
    path = install_service()
    print(f"Menu bar running under launchd ({path}). It starts at login; `llmswap menubar --uninstall` removes it.")
    return 0
