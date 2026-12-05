"""The ``llmswap`` command line.

    llmswap                          dashboard on a terminal, the list when piped
    llmswap list [-r] [--json]       every provider's accounts and usage
    llmswap <provider> <command>     add, login, remove, switch, run, alias, ...
    llmswap switch <provider[:acct]> make an account the default login
    llmswap run <provider:acct>      run the CLI as an account, this terminal only
    llmswap auto [--once]            rotate before a limit
    llmswap warm ...                 start 5-hour windows early, on a schedule

``llmswap claude ...`` hands everything to claude-swap's full command set.
This module parses and prints; account logic lives in ``providers/``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

from llmswap import __version__
from llmswap.model import AccountView
from llmswap.providers import registry
from llmswap.providers.base import Provider, ProviderError, resolve_ref

JSON_VERSION = 1


def _err(msg: str) -> int:
    print(f"llmswap: {msg}", file=sys.stderr)
    return 1


def split_ref(text: str, default_provider: str | None = None) -> tuple[str, str | None]:
    """``codex:2`` -> (codex, 2); ``codex`` -> (codex, None); ``2`` -> (default, 2)."""
    if ":" in text:
        prov, _, ref = text.partition(":")
        if prov in registry.provider_ids():
            return prov, ref or None
    if text in registry.provider_ids():
        return text, None
    if default_provider:
        return default_provider, text
    raise ProviderError(f"{text!r} is not a provider; use e.g. codex:2 (providers: {', '.join(registry.provider_ids())})")


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------
def _groups(providers: list[Provider], refresh: bool, everything: bool):
    groups = []
    for p in providers:
        installed = p.installed()
        views = p.accounts(refresh=refresh) if (installed or p.id != "claude") else []
        if not (installed or views or everything):
            continue
        groups.append((p, installed, views))
    return groups


def cmd_list(args: argparse.Namespace) -> int:
    from llmswap import render

    providers = [registry.get(i) for i in args.providers] if args.providers else registry.all_providers()
    groups = _groups(providers, args.refresh, everything=bool(args.providers))
    if args.json:
        body = {
            "version": JSON_VERSION,
            "generated_at": time.time(),
            "providers": [
                {
                    "id": p.id,
                    "display": p.display,
                    "installed": installed,
                    "capabilities": sorted(p.capabilities),
                    "accounts": [v.to_json() for v in views],
                }
                for p, installed, views in groups
            ],
        }
        print(json.dumps(body, indent=2))
        return 0
    if not groups:
        print("No supported coding CLI found. Install Claude Code, Codex or Gemini CLI, then run `llmswap add`.")
        return 0
    print(render.render([(p.display, views, installed) for p, installed, views in groups]), end="")
    return 0


def cmd_providers(args: argparse.Namespace) -> int:
    for p in registry.all_providers():
        mark = "installed" if p.installed() else "not installed"
        print(f"{p.id:<10} {p.display:<14} {mark:<14} {', '.join(sorted(p.capabilities))}")
    return 0


# ---------------------------------------------------------------------------
# per-provider commands
# ---------------------------------------------------------------------------
def _announce(v: AccountView, verb: str) -> None:
    who = v.email or v.alias or f"account {v.number}"
    print(f"{verb} {registry.get(v.provider).display} account {v.number}: {who}" + (f" [{v.plan}]" if v.plan else ""))


def provider_command(provider: Provider, verb: str, rest: list[str]) -> int:
    p = provider
    parser = argparse.ArgumentParser(prog=f"llmswap {p.id} {verb}")
    if verb == "add":
        parser.add_argument("--slot")
        a = parser.parse_args(rest)
        _announce(p.add(slot=a.slot), "Saved")
    elif verb == "login":
        parser.add_argument("--slot")
        parser.add_argument("--device", action="store_true", help="device-code sign-in (no local browser callback)")
        a = parser.parse_args(rest)
        hint = getattr(p, "login_hint", None)
        if hint:
            print(hint)
        _announce(p.login(slot=a.slot, device=a.device), "Signed in and saved")
    elif verb in ("remove", "rm"):
        parser.add_argument("account")
        a = parser.parse_args(rest)
        p.remove(a.account)
        print(f"Removed {p.display} account {a.account}")
    elif verb == "switch":
        parser.add_argument("account", nargs="?")
        a = parser.parse_args(rest)
        v = p.switch(a.account)
        _announce(v, "Now using")
        n = p.running_sessions()
        if n:
            print(
                f"Warning: {n} `{p.binary}` process(es) are running. A session on the default login keeps the old "
                "login in memory and can write it back over this switch: restart it.",
                file=sys.stderr,
            )
        elif p.id == "codex":
            print("Restart any running Codex session to pick up the new login.")
    elif verb == "run":
        if "--" in rest:
            i = rest.index("--")
            head, tail = rest[:i], rest[i + 1:]
        else:
            head, tail = rest[:1], rest[1:]
        if not head:
            return _err(f"usage: llmswap {p.id} run <account> [-- args for {p.binary}]")
        p.run(head[0], tail)
    elif verb == "alias":
        parser.add_argument("account")
        parser.add_argument("alias")
        a = parser.parse_args(rest)
        p.set_alias(a.account, a.alias)
    elif verb in ("disable", "enable"):
        parser.add_argument("account")
        a = parser.parse_args(rest)
        p.set_disabled(a.account, verb == "disable")
    elif verb in ("list", "ls", "usage", "status"):
        parser.add_argument("--json", action="store_true")
        a = parser.parse_args(rest)
        ns = argparse.Namespace(providers=[p.id], refresh=verb in ("usage", "status"), json=a.json)
        return cmd_list(ns)
    elif verb == "warm":
        parser.add_argument("account")
        a = parser.parse_args(rest)
        from llmswap.config import load_warm

        v = p.find(a.account)
        out = p.warm(v.number, prompt=load_warm().prompt)
        print("pinged" if out.ok else f"ping failed: {out.detail}")
        return 0 if out.ok else 1
    else:
        return _err(f"unknown command {verb!r} for {p.id}. Try: add, login, remove, switch, run, alias, enable, disable, list, usage, warm")
    return 0


def cmd_provider(args: argparse.Namespace) -> int:
    p = registry.get(args.provider)
    if p.id == "claude":
        return claude_passthrough(args.rest_all)
    if not args.rest_all:
        return provider_command(p, "list", [])
    return provider_command(p, args.rest_all[0], args.rest_all[1:])


def claude_passthrough(argv: list[str]) -> int:
    """Run claude-swap's own CLI with ``argv``; it has the full Claude feature set."""
    from claude_swap import cli as cswap

    sys.argv = ["llmswap claude", *argv]
    cswap.main()
    return 0


def cmd_switch(args: argparse.Namespace) -> int:
    pid, ref = split_ref(args.target)
    return provider_command(registry.get(pid), "switch", [ref] if ref else [])


def cmd_run(args: argparse.Namespace) -> int:
    pid, ref = split_ref(args.target)
    if ref is None:
        return _err("name the account, e.g. llmswap run codex:2")
    tail = args.rest[1:] if args.rest[:1] == ["--"] else args.rest
    return provider_command(registry.get(pid), "run", [ref, "--", *tail])


def cmd_add(args: argparse.Namespace) -> int:
    """Save every installed provider's current login."""
    targets = [registry.get(args.provider)] if args.provider else [p for p in registry.all_providers() if p.installed()]
    if not targets:
        return _err("no supported CLI found (claude, codex, gemini). Install one and sign in first.")
    saved = 0
    for p in targets:
        try:
            _announce(p.add(), "Saved")
            saved += 1
        except ProviderError as exc:
            if args.provider:
                return _err(str(exc))
            print(f"{p.display}: {exc}", file=sys.stderr)
    return 0 if saved else 1


# ---------------------------------------------------------------------------
# auto
# ---------------------------------------------------------------------------
def cmd_auto(args: argparse.Namespace) -> int:
    from llmswap import rotate

    def once() -> None:
        for p in registry.all_providers():
            if not p.installed():
                continue
            if p.id == "claude":
                if args.dry_run:
                    continue
                try:
                    from claude_swap import cli as cswap

                    cswap._auto_command(["--once"])
                except SystemExit:
                    pass
                continue
            res = rotate.tick(p, threshold=args.threshold, dry_run=args.dry_run)
            if res.action in ("switched", "would-switch"):
                print(f"{p.display}: {res.action} to account {res.target} ({res.detail})")
            elif not args.quiet:
                print(f"{p.display}: {res.detail or res.action}")

    if args.once:
        once()
        return 0
    print(f"Watching every {args.interval}s; Ctrl+C to stop.")
    try:
        while True:
            once()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


# ---------------------------------------------------------------------------
# warm
# ---------------------------------------------------------------------------
TERMS = """\
Warm-up sends real requests with your own logins, on a schedule, with no one at the keyboard.

  Anthropic's Consumer Terms (https://www.anthropic.com/legal/consumer-terms), section on what
  you may not do: "Except when you are accessing our Services via an Anthropic API Key or where
  we otherwise explicitly permit it, to access the Services through automated or non-human means,
  whether through a bot, script, or otherwise."
  A scheduled `claude -p` on a Pro or Max login can fall under that. Claude accounts on
  Team or Enterprise terms, or with permission from Anthropic, are your own call.

  OpenAI's Terms of Use (https://openai.com/policies/terms-of-use/) bar "automatically or
  programmatically extracting data or Output" and sharing or making your account available to others.

Turning this on is your decision and your risk: llmswap does not check your plan's terms for you.
Only use accounts you own."""


def _confirm_terms(accepted_flag: bool) -> bool:
    print(TERMS)
    if accepted_flag:
        return True
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("\nRe-run with --i-accept-provider-terms to confirm you have read this.", file=sys.stderr)
        return False
    return input("\nType 'yes' to confirm you have read this and want warm-up on: ").strip().lower() == "yes"


def _clock(epoch: float | None) -> str:
    return "-" if epoch is None else datetime.fromtimestamp(epoch).astimezone().strftime("%a %H:%M")


def _canon(ref_text: str) -> str:
    pid, ref = split_ref(ref_text)
    if ref is None:
        raise ProviderError(f"name the account, e.g. {pid}:2")
    p = registry.get(pid)
    v = resolve_ref(p.accounts(), ref)
    if v is None:
        raise ProviderError(f"no {p.display} account matches {ref!r}")
    return f"{pid}:{v.number}"


def cmd_warm(args: argparse.Namespace) -> int:
    from llmswap import config
    from llmswap.warm import plan, runner, schedule

    cfg = config.load_warm()
    act = args.warm_cmd
    if act in (None, "status"):
        return _warm_status(cfg)
    if act == "tick":
        lines = runner.tick(dry_run=args.dry_run, force_enabled=args.dry_run)
        if not args.quiet:
            for ln in lines:
                print(f"{ln.ref}: {ln.action} - {ln.detail}")
        return 0 if all(l.action != "failed" for l in lines) else 1
    if act == "add":
        refs = [_canon(r) for r in args.accounts]
        if args.all:
            # Claude is left out of --all on purpose: Anthropic's terms are the
            # strictest (see `llmswap warm enable`), so each Claude account is a
            # deliberate, named choice.
            refs = [f"{p.id}:{v.number}" for p in registry.all_providers()
                    if p.id != "claude" and "warm" in p.capabilities and p.installed()
                    for v in p.accounts() if v.kind == "oauth"]
        for ref in refs:
            if "warm" not in registry.get(ref.partition(":")[0]).capabilities:
                return _err(f"{ref.partition(':')[0]} has no 5-hour window to warm")
            cfg.accounts[ref] = config.AccountWarm(model=args.model, earliest=args.earliest)
        config.save_warm(cfg)
        print("Warm-up accounts: " + (", ".join(sorted(cfg.accounts)) or "none"))
        if not cfg.enabled:
            print("Warm-up is off. Turn it on with `llmswap warm enable`.")
        return 0
    if act == "remove":
        for r in args.accounts:
            cfg.accounts.pop(_canon(r), None)
        config.save_warm(cfg)
        return 0
    if act == "quiet":
        if args.off:
            cfg.quiet_start = cfg.quiet_end = None
        else:
            config.parse_hhmm(args.start)
            config.parse_hhmm(args.end)
            cfg.quiet_start, cfg.quiet_end = args.start, args.end
        config.save_warm(cfg)
        return 0
    if act == "enable":
        if not cfg.accounts:
            return _err("choose accounts first: llmswap warm add codex:1 claude:1 (or --all)")
        if not cfg.terms_accepted:
            if not _confirm_terms(args.i_accept_provider_terms):
                return 1
            cfg.terms_accepted = True
        if args.interval:
            cfg.interval_minutes = min(60, max(1, args.interval))
        if not args.no_schedule:
            # Install before saving "on", so a refused install never leaves
            # warm-up marked on with nothing running it.
            try:
                kind = schedule.install(cfg.interval_minutes)
            except Exception as exc:
                config.save_warm(cfg)  # keeps the terms answer and the interval
                return _err(
                    f"could not install the scheduler ({exc}). Warm-up stays off. "
                    "Run `llmswap warm enable` from a normal terminal, or use --no-schedule "
                    "and run `llmswap warm tick` from your own scheduler."
                )
            cfg.enabled = True
            config.save_warm(cfg)
            print(f"Warm-up on. Checking every {cfg.interval_minutes} min through {kind}.")
        else:
            cfg.enabled = True
            config.save_warm(cfg)
            print("Warm-up on. Run `llmswap warm tick` from your own scheduler.")
        return 0
    if act == "disable":
        cfg.enabled = False
        config.save_warm(cfg)
        if not args.keep_schedule:
            schedule.uninstall()
        print("Warm-up off.")
        return 0
    if act == "now":
        pid, ref = split_ref(args.account)
        p = registry.get(pid)
        v = p.find(ref or "")
        out = p.warm(v.number, prompt=cfg.prompt)
        print("pinged" if out.ok else f"ping failed: {out.detail}")
        return 0 if out.ok else 1
    return _err(f"unknown warm command {act!r}")


def _warm_status(cfg) -> int:
    from llmswap.warm import plan, runner, schedule

    on = "on" if cfg.enabled else "off"
    sched = "installed" if schedule.installed() else "not installed"
    print(f"Warm-up: {on}; scheduler {sched}; every {cfg.interval_minutes} min")
    if cfg.quiet_start and cfg.quiet_end:
        print(f"Quiet hours: {cfg.quiet_start}-{cfg.quiet_end}")
    if not cfg.accounts:
        print("No accounts chosen. Add some with: llmswap warm add codex:1 claude:1")
        return 0
    state = runner.load_state()
    now = datetime.now().astimezone()
    for ref, account in sorted(cfg.accounts.items()):
        pid, _, num = ref.partition(":")
        try:
            p = registry.get(pid)
            v = resolve_ref(p.accounts(), num)
        except ProviderError:
            v = None
        if v is None:
            print(f"  {ref}: account not found")
            continue
        rec = state.get(ref, {})
        d = plan.decide(v, account, cfg, now, last_warm=rec.get("last_warm"),
                        fail_count=int(rec.get("fail_count", 0)), last_attempt=rec.get("last_attempt"))
        nxt = "due now" if d.ping else f"{d.reason}" + (f", next look {_clock(d.look_again_at)}" if d.look_again_at else "")
        print(f"  {ref} {v.email or ''}: {nxt}; last ping {_clock(rec.get('last_warm'))}")
    return 0


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="llmswap",
        description="One account switcher for Claude Code, Codex and Gemini CLI.",
        epilog="Per-provider commands: llmswap <provider> add|login|switch|run|remove|alias|enable|disable|usage",
    )
    ap.add_argument("--version", action="version", version=f"llmswap {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("list", aliases=["ls", "status"], help="accounts and usage for every provider")
    s.add_argument("providers", nargs="*")
    s.add_argument("-r", "--refresh", action="store_true", help="read usage from the network now")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("providers", help="which providers llmswap supports and what each can do")
    s.set_defaults(fn=cmd_providers)

    s = sub.add_parser("add", help="save the login each CLI is signed in with now")
    s.add_argument("provider", nargs="?")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("switch", help="make an account the default login: llmswap switch codex:2")
    s.add_argument("target")
    s.set_defaults(fn=cmd_switch)

    s = sub.add_parser("run", help="run a CLI as an account in this terminal: llmswap run codex:2 -- args")
    s.add_argument("target")
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("auto", help="rotate to another account before the active one hits a limit")
    s.add_argument("--once", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--threshold", type=float, default=90.0)
    s.add_argument("--interval", type=int, default=60)
    s.add_argument("--quiet", action="store_true")
    s.set_defaults(fn=cmd_auto)

    w = sub.add_parser("warm", help="start each account's 5-hour window early, on a schedule")
    w.set_defaults(fn=cmd_warm, warm_cmd=None, dry_run=False, quiet=False)
    ws = w.add_subparsers(dest="warm_cmd")
    ws.add_parser("status")
    t = ws.add_parser("tick", help="one pass; this is what the scheduler runs")
    t.add_argument("--dry-run", action="store_true")
    t.add_argument("--quiet", action="store_true")
    t = ws.add_parser("add", help="choose accounts to warm: codex:1 claude:2")
    t.add_argument("accounts", nargs="*")
    t.add_argument("--all", action="store_true")
    t.add_argument("--model")
    t.add_argument("--earliest", help="HH:MM, never start a window before this time")
    t = ws.add_parser("remove")
    t.add_argument("accounts", nargs="+")
    t = ws.add_parser("quiet", help="no pings between START and END, e.g. quiet 23:00 07:00")
    t.add_argument("start", nargs="?")
    t.add_argument("end", nargs="?")
    t.add_argument("--off", action="store_true")
    t = ws.add_parser("enable", help="turn warm-up on and install the scheduler")
    t.add_argument("--i-accept-provider-terms", action="store_true", help="confirm you have read your providers' terms (asked once)")
    t.add_argument("--interval", type=int)
    t.add_argument("--no-schedule", action="store_true")
    t = ws.add_parser("disable", help="turn warm-up off and remove the scheduler")
    t.add_argument("--keep-schedule", action="store_true")
    t = ws.add_parser("now", help="ping one account right now")
    t.add_argument("account")

    sub.add_parser("tui", help="the dashboard").set_defaults(fn=lambda a: cmd_tui())
    s = sub.add_parser("menubar", help="macOS menu bar, kept running by launchd")
    s.add_argument("--foreground", action="store_true", help="draw it in this process (what launchd runs)")
    s.add_argument("--uninstall", action="store_true", help="stop it and remove the launchd job")
    s.set_defaults(fn=cmd_menubar)
    return ap


def cmd_tui() -> int:
    from llmswap import tui

    return tui.run()


def cmd_menubar(args: argparse.Namespace) -> int:
    from llmswap import menubar

    return menubar.run([f for f, on in (("--foreground", args.foreground), ("--uninstall", args.uninstall)) if on])


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        sys.exit(_dispatch(argv))
    except ProviderError as exc:
        sys.exit(_err(str(exc)))
    except KeyboardInterrupt:
        sys.exit(130)


def _dispatch(argv: list[str]) -> int:
    if argv and argv[0] in registry.provider_ids():
        return cmd_provider(argparse.Namespace(provider=argv[0], rest_all=argv[1:]))
    if not argv:
        if sys.stdout.isatty() and sys.stdin.isatty():
            return cmd_tui()
        argv = ["list"]
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 0
    return args.fn(args)


if __name__ == "__main__":
    main()
