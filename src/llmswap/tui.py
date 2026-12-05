"""The unified dashboard: every provider's accounts and usage in one screen.

Keys: r refresh usage, s switch the default login to the highlighted account,
p ping (warm) it now, w add or remove it from the warm-up list, q quit.
Blocking work (usage reads, switches, pings) runs in thread workers; the UI
loop only paints. Textual is imported inside ``run`` so the plain CLI never
pays for it.
"""

from __future__ import annotations

import time

from llmswap.model import AccountView
from llmswap.providers import registry
from llmswap.providers.base import ProviderError

REFRESH_EVERY_S = 60


def collect(refresh: bool) -> list[tuple[str, str, list[AccountView], bool]]:
    """``(provider id, display, views, installed)`` for every provider worth showing."""
    rows = []
    for p in registry.all_providers():
        installed = p.installed()
        try:
            views = p.accounts(refresh=refresh) if (installed or p.id != "claude") else []
        except Exception:
            views = []
        if installed or views:
            rows.append((p.id, p.display, views, installed))
    return rows


def build_app():
    from rich.text import Text
    from textual import work
    from textual.app import App, ComposeResult
    from textual.widgets import Footer, Header, OptionList, Static
    from textual.widgets.option_list import Option

    from llmswap import config, render
    from claude_swap.usage_bars import Palette

    class LlmswapApp(App):
        TITLE = "llmswap"
        CSS = """
        Screen { background: #141414; }
        #status { height: 1; padding: 0 1; color: #8a8a8a; }
        OptionList { background: #141414; border: none; }
        OptionList > .option-list--option-highlighted { background: #262626; }
        """
        BINDINGS = [
            ("r", "refresh", "Refresh"),
            ("s", "switch", "Switch"),
            ("p", "ping", "Ping now"),
            ("w", "warm", "Warm-up on/off"),
            ("q", "quit", "Quit"),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.rows: list = []
            self.by_option: dict[str, AccountView] = {}

        def compose(self) -> ComposeResult:
            yield Header()
            yield OptionList(id="accounts")
            yield Static("loading...", id="status")
            yield Footer()

        def on_mount(self) -> None:
            self.load(refresh=False)
            self.load(refresh=True)
            self.set_interval(REFRESH_EVERY_S, lambda: self.load(refresh=True))

        def say(self, message: str) -> None:
            self.query_one("#status", Static).update(message)

        @work(thread=True, exclusive=True, group="load")
        def load(self, refresh: bool) -> None:
            rows = collect(refresh)
            self.call_from_thread(self.show, rows, refresh)

        def show(self, rows, refreshed: bool) -> None:
            self.rows = rows
            ol = self.query_one("#accounts", OptionList)
            keep = ol.highlighted
            ol.clear_options()
            self.by_option.clear()
            now = time.time()
            pal = Palette.DARK
            warm = config.load_warm()
            for pid, display, views, installed in rows:
                head = Text(display, style=f"bold {pal.accent}")
                if not installed:
                    head.append("  (not installed)", style=pal.muted)
                ol.add_option(Option(head, disabled=True))
                if not views:
                    ol.add_option(Option(Text("  no accounts saved", style=pal.muted), disabled=True))
                for v in views:
                    text = render.account_text(v, now, 24, pal)
                    if f"{v.provider}:{v.number}" in warm.accounts and warm.accounts[f"{v.provider}:{v.number}"].enabled:
                        text.append("          warm-up: on\n", style=pal.info)
                    opt_id = f"{v.provider}:{v.number}"
                    self.by_option[opt_id] = v
                    ol.add_option(Option(text, id=opt_id))
            if keep is not None and keep < ol.option_count:
                ol.highlighted = keep
            self.say(("updated " if refreshed else "cached ") + time.strftime("%H:%M:%S") + "   ·   warm-up " + ("on" if warm.enabled else "off"))

        def selected(self) -> AccountView | None:
            ol = self.query_one("#accounts", OptionList)
            if ol.highlighted is None:
                return None
            opt = ol.get_option_at_index(ol.highlighted)
            return self.by_option.get(opt.id or "")

        def action_refresh(self) -> None:
            self.say("refreshing...")
            self.load(refresh=True)

        @work(thread=True, group="act")
        def do(self, label: str, fn) -> None:
            try:
                msg = fn()
            except ProviderError as exc:
                msg = f"{label} failed: {exc}"
            except Exception as exc:
                msg = f"{label} failed: {exc.__class__.__name__}"
            self.call_from_thread(self.say, msg)
            self.load(refresh=False)

        def action_switch(self) -> None:
            v = self.selected()
            if v is None:
                return
            if "switch" not in registry.get(v.provider).capabilities:
                self.say(f"{v.provider} cannot switch the default login; use `llmswap run {v.ref}`")
                return
            self.say(f"switching to {v.label}...")

            def go() -> str:
                registry.get(v.provider).switch(v.number)
                return f"now using {v.label}" + (" (restart Codex sessions)" if v.provider == "codex" else "")

            self.do("switch", go)

        def action_ping(self) -> None:
            v = self.selected()
            if v is None:
                return
            self.say(f"pinging {v.label}...")

            def go() -> str:
                out = registry.get(v.provider).warm(v.number, prompt=config.load_warm().prompt)
                return f"pinged {v.label}" if out.ok else f"ping failed: {out.detail}"

            self.do("ping", go)

        def action_warm(self) -> None:
            v = self.selected()
            if v is None:
                return
            cfg = config.load_warm()
            if v.ref in cfg.accounts:
                del cfg.accounts[v.ref]
                msg = f"{v.label}: warm-up removed"
            else:
                cfg.accounts[v.ref] = config.AccountWarm()
                msg = f"{v.label}: warm-up added" + ("" if cfg.enabled else " (run `llmswap warm enable` to start the schedule)")
            config.save_warm(cfg)
            self.say(msg)
            self.load(refresh=False)

    return LlmswapApp()


def run() -> int:
    app = build_app()
    app.run()
    return app.return_code or 0
