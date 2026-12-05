"""Install ``llmswap warm tick`` under the platform's own scheduler.

* macOS: a LaunchAgent with ``StartInterval`` (the plist helpers are
  claude-swap's ``launch_agent``, which already solves launchd's quirks).
* Linux: a systemd user timer; cron when systemd user units are unavailable.
* Windows: a Task Scheduler task created with ``schtasks``.

Each backend is split into a pure function that builds what gets written or
run, and a thin function that does it, so the content is testable without
touching a real scheduler.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from claude_swap import launch_agent as la
from claude_swap.fsutil import atomic_write_bytes, atomic_write_text

from llmswap import paths
from llmswap.providers.base import ProviderError

LABEL = "com.llmswap.warmup"
UNIT = "llmswap-warm"
CRON_MARK = "# llmswap-warm"
TASK_NAME = "llmswap-warm"


#: Variables that decide which store and which home a run reads. A scheduled job
#: starts with almost no environment, so the ones set when it was installed are
#: written into it; otherwise the tick would read a different store than the
#: user's commands do.
FORWARDED_ENV = (
    "LLMSWAP_HOME", "CODEX_HOME", "GEMINI_CLI_HOME", "CLAUDE_CONFIG_DIR",
    "CLAUDE_SECURESTORAGE_CONFIG_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
)


def forwarded_env() -> dict[str, str]:
    return {k: os.environ[k] for k in FORWARDED_ENV if os.environ.get(k)}


def program(*, windowless: bool = False) -> list[str]:
    """The argv that runs llmswap: the console script, else this interpreter.

    ``windowless`` (Windows) prefers the GUI-subsystem launcher so a scheduled run
    does not flash a console window.
    """
    if windowless and sys.platform == "win32":
        gui = shutil.which("llmswap-w")
        if gui:
            return [gui]
        pyw = Path(sys.executable).with_name("pythonw.exe")
        if pyw.exists():
            return [str(pyw), "-m", "llmswap"]
    which = shutil.which("llmswap")
    if which:
        return [str(Path(os.path.abspath(which)))]
    cand = Path(os.path.abspath(sys.argv[0])) if sys.argv and sys.argv[0] else None
    if cand and cand.name.startswith("llmswap") and cand.is_file():
        return [str(cand)]
    return [sys.executable, "-m", "llmswap"]


def search_path(prog: list[str] | None = None) -> str:
    """PATH for the scheduled job: the installing shell's, so `claude` and `codex`
    are found wherever npm, brew or a version manager put them."""
    base = la._path_env(prog or program()).split(os.pathsep)
    mine = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    seen: list[str] = []
    for d in [*mine, *base]:
        if d not in seen:
            seen.append(d)
    return os.pathsep.join(seen)


def tick_argv(prog: list[str] | None = None) -> list[str]:
    return [*(prog or program()), "warm", "tick", "--quiet"]


def backend() -> str:
    if sys.platform == "darwin":
        return "launchd"
    if sys.platform == "win32":
        return "schtasks"
    if shutil.which("systemctl") and _systemd_user_ok():
        return "systemd"
    if shutil.which("crontab"):
        return "cron"
    raise ProviderError("no scheduler found: need launchd, systemd --user, cron or Task Scheduler")


def _systemd_user_ok() -> bool:
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


# -- launchd ---------------------------------------------------------------
def launchd_plist(interval_minutes: int, prog: list[str] | None = None) -> bytes:
    prog = prog or program()
    log = paths.logs_dir() / "warmup-scheduler.log"
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": tick_argv(prog),
            "StartInterval": max(60, interval_minutes * 60),
            "RunAtLoad": True,
            "ProcessType": "Background",
            "EnvironmentVariables": {"PATH": search_path(prog), **forwarded_env()},
            "StandardOutPath": str(log),
            "StandardErrorPath": str(log),
        }
    )


# -- systemd ---------------------------------------------------------------
def systemd_units(interval_minutes: int, prog: list[str] | None = None) -> tuple[str, str]:
    argv = " ".join(_quote(a.replace("%", "%%")) for a in tick_argv(prog))
    env = {"PATH": search_path(prog), **forwarded_env()}
    env_lines = "".join(f'Environment="{k}={v.replace("%", "%%")}"\n' for k, v in env.items())
    service = (
        "[Unit]\nDescription=llmswap warm-up tick\n\n"
        f"[Service]\nType=oneshot\n{env_lines}ExecStart={argv}\n"
    )
    timer = (
        "[Unit]\nDescription=llmswap warm-up schedule\n\n"
        f"[Timer]\nOnBootSec=2min\nOnUnitActiveSec={interval_minutes}min\nAccuracySec=30s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


def _quote(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg


def systemd_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".config"
    return root / "systemd" / "user"


# -- cron ------------------------------------------------------------------
def cron_step(minutes: int) -> int:
    """The largest divisor of 60 not above ``minutes``: cron's ``*/n`` restarts each
    hour, so any other step leaves an uneven gap at the top of the hour."""
    return max(d for d in (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60) if d <= max(1, minutes))


def _cron_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''").replace("%", "\\%") + "'"


def cron_line(interval_minutes: int, prog: list[str] | None = None) -> str:
    step = cron_step(interval_minutes)
    minute = f"*/{step}" if step < 60 else "0"
    env = {"PATH": search_path(prog), **forwarded_env()}
    assigns = " ".join(f"{k}={_cron_quote(v)}" for k, v in env.items())
    argv = " ".join(_cron_quote(a) for a in tick_argv(prog))
    return f"{minute} * * * * {assigns} {argv} {CRON_MARK}"


def merge_crontab(existing: str, line: str | None) -> str:
    kept = [l for l in existing.splitlines() if CRON_MARK not in l]
    if line:
        kept.append(line)
    return "\n".join(kept).strip("\n") + "\n" if kept else ""


# -- Task Scheduler --------------------------------------------------------
def schtasks_create_args(interval_minutes: int, prog: list[str] | None = None) -> list[str]:
    argv = tick_argv(prog or program(windowless=True))
    cmd = subprocess.list2cmdline(argv)
    env = forwarded_env()
    if env:  # only now is a shell needed (and a console window with it)
        sets = " && ".join(f'set "{k}={v}"' for k, v in env.items())
        cmd = f'cmd /c "{sets} && {cmd}"'
    return ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", str(interval_minutes), "/TN", TASK_NAME, "/TR", cmd]


# -- public ----------------------------------------------------------------
def _run(args: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, input=input_text, capture_output=True, text=True, timeout=30)


def install(interval_minutes: int, prog: list[str] | None = None) -> str:
    """Install the schedule; returns the backend used."""
    kind = backend()
    paths.logs_dir().mkdir(parents=True, exist_ok=True)
    if kind == "launchd":
        target = la.plist_path(LABEL)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, launchd_plist(interval_minutes, prog))
        la._reload(target, LABEL, None)
    elif kind == "systemd":
        d = systemd_dir()
        d.mkdir(parents=True, exist_ok=True)
        service, timer = systemd_units(interval_minutes, prog)
        atomic_write_text(d / f"{UNIT}.service", service, mode=0o644)
        atomic_write_text(d / f"{UNIT}.timer", timer, mode=0o644)
        for args in (["daemon-reload"], ["enable", "--now", f"{UNIT}.timer"]):
            proc = _run(["systemctl", "--user", *args])
            if proc.returncode != 0:
                raise ProviderError(f"systemctl {args[0]} failed: {proc.stderr.strip()[:200]}")
    elif kind == "cron":
        current = _run(["crontab", "-l"])
        existing = current.stdout if current.returncode == 0 else ""
        proc = _run(["crontab", "-"], input_text=merge_crontab(existing, cron_line(interval_minutes, prog)))
        if proc.returncode != 0:
            raise ProviderError(f"crontab failed: {proc.stderr.strip()[:200]}")
    else:
        proc = _run(schtasks_create_args(interval_minutes, prog))
        if proc.returncode != 0:
            raise ProviderError(f"schtasks failed: {(proc.stderr or proc.stdout).strip()[:200]}")
    return kind


def uninstall() -> str | None:
    """Remove the schedule; returns the backend it was removed from."""
    kind = backend()
    if kind == "launchd":
        target = la.plist_path(LABEL)
        if la.is_loaded(LABEL):
            la._launchctl("bootout", la.service_target(LABEL))
        if target.exists():
            target.unlink()
    elif kind == "systemd":
        _run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"])
        for suffix in ("service", "timer"):
            (systemd_dir() / f"{UNIT}.{suffix}").unlink(missing_ok=True)
        _run(["systemctl", "--user", "daemon-reload"])
    elif kind == "cron":
        current = _run(["crontab", "-l"])
        if current.returncode == 0:
            _run(["crontab", "-"], input_text=merge_crontab(current.stdout, None))
    else:
        _run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME])
    return kind


def installed() -> bool:
    try:
        kind = backend()
    except ProviderError:
        return False
    if kind == "launchd":
        return la.plist_path(LABEL).exists() and la.is_loaded(LABEL)
    if kind == "systemd":
        return (systemd_dir() / f"{UNIT}.timer").exists()
    if kind == "cron":
        current = _run(["crontab", "-l"])
        return current.returncode == 0 and CRON_MARK in current.stdout
    return _run(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0
