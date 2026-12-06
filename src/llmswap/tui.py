"""The unified dashboard: every provider's accounts and usage in one screen.

Keys: r refresh usage, s open the account picker for the highlighted provider
(arrows and enter switch the default login; "+ Add account" runs its login),
p ping (warm) the highlighted account now, w add or remove it from the warm-up
list, q quit.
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


def tight(text):
    text.rstrip()
    return text


def add_account(app, provider: str) -> None:
    """Run ``llmswap <provider> login`` in the terminal the dashboard sits on, then reload."""
    import subprocess
    import sys

    with app.suspend():
        subprocess.run([sys.executable, "-m", "llmswap", provider, "login"], check=False)
    app.say(f"{provider}: login finished")
    app.load(refresh=False)


def build_app():
    from rich.text import Text
    from textual import work
    from textual.app import App, ComposeResult
    from textual.widgets import Footer, OptionList, Static
    from textual.widgets.option_list import Option

    from textual.binding import Binding
    from textual.screen import ModalScreen

    from llmswap import config, render

    class Picker(ModalScreen):
        """Google-style account list for one provider; dismisses with ("switch", number) or ("add", None)."""

        BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("q", "cancel", "Cancel", show=False)]
        CSS = """
        Picker { align: center middle; background: #141414 70%; }
        #picker { width: 72; height: auto; max-height: 24; border: round #3a3a3a; background: #141414; padding: 0 1; }
        #picker-title { height: 1; color: #8a8a8a; }
        #choices { height: auto; max-height: 18; background: #141414; border: none; }
        #choices > .option-list--option-highlighted { background: #262626; }
        """

        def __init__(self, display: str, views: list[AccountView]) -> None:
            super().__init__()
            self.display_name, self.views = display, views

        def compose(self) -> ComposeResult:
            from textual.containers import Vertical

            with Vertical(id="picker"):
                yield Static(f"Switch {self.display_name} to", id="picker-title")
                yield OptionList(id="choices")

        def on_mount(self) -> None:
            ol = self.query_one("#choices", OptionList)
            now = time.time()
            for v in self.views:
                row = Text()
                row.append("●" if v.active else "○", style=render.ACCENT if v.active else "dim")
                row.append(f" {v.number}  ")
                row.append(v.label, style="bold" if v.active else "")
                if v.alias and v.email:
                    row.append(f"  {v.email}", style="dim")
                if v.plan:
                    row.append(f"  {v.plan}", style="dim")
                for w in v.usage.windows[:2]:
                    pct = w.effective_pct(now)
                    figure = "idle" if w.resets_at is None else "?" if pct is None else f"{pct:.0f}%"
                    row.append(f"   {w.key} {figure}", style="dim" if w.resets_at is None else render.usage_style(pct) or "dim")
                ol.add_option(Option(row, id=v.number))
            ol.add_option(Option(Text("+ Add account", style=render.ACCENT), id="+add"))
            ol.highlighted = next((i for i, v in enumerate(self.views) if v.active), 0)
            ol.focus()

        def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
            event.stop()
            self.dismiss(("add", None) if event.option.id == "+add" else ("switch", event.option.id))

        def action_cancel(self) -> None:
            self.dismiss(None)

    class LlmswapApp(App):
        TITLE = "llmswap"
        CSS = """
        Screen { background: #141414; }
        #status { height: 1; padding: 0 1; color: #8a8a8a; }
        #accounts { background: #141414; border: none; height: 1fr; }
        #accounts > .option-list--option-highlighted { background: #262626; text-style: none; }
        Footer { background: #141414; }
        Footer FooterKey { background: #141414; color: #8a8a8a; }
        Footer FooterKey .footer-key--key { background: #141414; color: cyan; text-style: bold; }
        """
        BINDINGS = [
            ("r", "refresh", "Refresh"),
            ("s", "switch", "Switch"),
            ("p", "ping", "Ping"),
            ("w", "warm", "Warm-up"),
            ("q", "quit", "Quit"),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.rows: list = []
            self.by_option: dict[str, AccountView] = {}

        def compose(self) -> ComposeResult:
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
            warm = config.load_warm()
            for pid, display, views, installed in rows:
                ol.add_option(Option(tight(render.provider_head(display, installed, views, now)), disabled=True))
                if not views:
                    ol.add_option(Option(Text("  no accounts saved", style="dim"), disabled=True))
                for v in views:
                    opt_id = f"{v.provider}:{v.number}"
                    on = opt_id in warm.accounts and warm.accounts[opt_id].enabled
                    self.by_option[opt_id] = v
                    ol.add_option(Option(tight(Text("\n").append_text(render.account_text(v, now, warm=on))), id=opt_id))
                ol.add_option(Option(Text(""), disabled=True))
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
            p = registry.get(v.provider)
            if "switch" not in p.capabilities:
                self.say(f"{v.provider} cannot switch the default login; use `llmswap run {v.ref}`")
                return
            views = next((vs for pid, _d, vs, _i in self.rows if pid == v.provider), [v])
            self.push_screen(Picker(p.display, views), lambda choice: self.picked(v.provider, choice))

        def picked(self, provider: str, choice) -> None:
            if not choice:
                return
            kind, number = choice
            if kind == "add":
                add_account(self, provider)
                return
            p = registry.get(provider)
            self.say(f"switching to {provider} {number}...")

            def go() -> str:
                p.switch(number)
                return f"now using {provider}:{number}" + (" (restart Codex sessions)" if provider == "codex" else "")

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
