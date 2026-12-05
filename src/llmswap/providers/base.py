"""The provider interface, and the generic implementation most providers share.

``Provider`` is what every surface (CLI, TUI, menu bar, warm-up, rotation)
talks to. ``ProfileProvider`` implements it for a CLI whose login lives in
files under one home directory chosen by an environment variable: each account
gets a private home, and the default login is switched by swapping the login
files. A provider then only supplies facts about its CLI (the variable, which
files are the login, how to read the identity and the usage) and the commands
to sign in and to ping.

Rules this module holds for every provider built on it:

* The slot's home is the canonical copy of a login. The default home holds a
  working copy that is captured back into the slot before another login
  replaces it, because refresh tokens rotate and the working copy is the
  newest one.
* A live login is written into a slot only when its identity matches that
  slot. Anything else would overwrite another account's only refresh token.
* A login in the default home that matches no slot is never overwritten.
* Two processes never use one slot's login at once: ``llmswap run`` holds the
  slot's lease for its whole life, and a switch, a ping or a usage read that
  would touch the slot takes the lease too or gives up.
* A login file that cannot be read is treated as a login that may be someone's
  only copy: it is not overwritten unless a saved slot holds identical bytes.
* Tokens are never printed or logged; only identities and short error codes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from claude_swap.fsutil import atomic_write_bytes

from llmswap.model import AccountView, Identity, UsageReading, Window
from llmswap.store import SlotRecord, SlotStore
from llmswap.usage_cache import UsageCache


class ProviderError(Exception):
    """A failure the user can act on; the message is safe to print."""


class UsageError(ProviderError):
    """A usage read failed. ``code`` is a short stable label, never a token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RunSpec:
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    unset: tuple[str, ...] = ()


@dataclass(frozen=True)
class WarmOutcome:
    """``ambiguous`` means the request may have reached the provider (a timeout), so
    the window may have started even though no success was seen."""

    ok: bool
    detail: str = ""
    ambiguous: bool = False


class Provider(ABC):
    id: str
    display: str
    binary: str
    #: Subset of {"switch", "run", "usage", "warm"}.
    capabilities: frozenset[str] = frozenset()

    def installed(self) -> bool:
        return shutil.which(self.binary) is not None

    @abstractmethod
    def accounts(self, *, refresh: bool = False) -> list[AccountView]: ...

    @abstractmethod
    def add(self, *, slot: str | None = None) -> AccountView:
        """Save the login the CLI is signed in with now."""

    @abstractmethod
    def login(self, *, slot: str | None = None, device: bool = False) -> AccountView:
        """Sign in to another account without disturbing the default login."""

    @abstractmethod
    def remove(self, ref: str) -> None: ...

    @abstractmethod
    def switch(self, ref: str | None = None) -> AccountView:
        """Make ``ref`` (or the next account) the default login."""

    def running_sessions(self) -> int:
        """Processes of this CLI that may hold the default login in memory (0 when unknown)."""
        return 0

    @abstractmethod
    def run_spec(self, ref: str, args: list[str]) -> RunSpec: ...

    @abstractmethod
    def run(self, ref: str, args: list[str]) -> None:
        """Run the CLI as ``ref`` in this terminal and exit with its status."""

    @abstractmethod
    def set_alias(self, ref: str, alias: str) -> None: ...

    @abstractmethod
    def set_disabled(self, ref: str, disabled: bool) -> None: ...

    @abstractmethod
    def warm(self, ref: str, *, prompt: str, model: str | None = None) -> WarmOutcome:
        """Send the smallest request through the CLI as ``ref``."""

    def refresh_usage(self, refs: list[str] | None = None, *, force: bool = False) -> None:
        """Read usage from the network for the accounts that are due."""

    def find(self, ref: str) -> AccountView:
        views = self.accounts()
        hit = resolve_ref(views, ref)
        if hit is None:
            raise ProviderError(f"no {self.display} account matches {ref!r}")
        return hit


def resolve_ref(views: list[AccountView], ref: str) -> AccountView | None:
    """Match a slot number, an alias or an email (case-insensitive)."""
    ref_l = ref.strip().lower()
    for v in views:
        if v.number == ref_l or (v.alias and v.alias.lower() == ref_l) or (
            v.email and v.email.lower() == ref_l
        ):
            return v
    return None


class ProfileProvider(Provider):
    """A provider whose login is files under a home chosen by an env variable."""

    home_env: str
    extra_env: dict[str, str] = {}
    #: Env variables that would override the file login; removed when running.
    override_env: tuple[str, ...] = ()
    #: Files (relative to a home) that together are the login.
    auth_files: tuple[str, ...] = ()
    #: Entries of the default home linked into a private home on ``run``.
    shared_entries: tuple[str, ...] = ()
    #: Whether the default login can be replaced by swapping ``auth_files``.
    switchable: bool = True

    def __init__(self, store: SlotStore | None = None) -> None:
        self.store = store or SlotStore(self.id)
        self.cache = UsageCache(self.store.base)

    # -- facts about the CLI (override these) ------------------------------
    @abstractmethod
    def live_home(self) -> Path: ...

    @abstractmethod
    def read_identity(self, home: Path) -> Identity | None: ...

    @abstractmethod
    def login_argv(self, *, device: bool) -> list[str]: ...

    def fetch_windows(
        self, home: Path, *, may_refresh: bool
    ) -> tuple[list[Window], str | None]:
        """Read ``(windows, plan)`` for the login in ``home``; raise UsageError."""
        raise UsageError("unsupported")

    @abstractmethod
    def warm_argv(self, prompt: str, model: str | None) -> list[str]: ...

    def store_problem(self) -> str | None:
        """Why the default login cannot be swapped as files, or None when it can."""
        return None

    def freshness(self, home: Path) -> float:
        """How recent the login in ``home`` is (bigger is newer). The newest copy wins
        when the live login is captured back into its slot."""
        times = [(home / rel).stat().st_mtime for rel in self.auth_files if (home / rel).exists()]
        return max(times, default=0.0)

    #: Login files whose bytes are not JSON (encrypted by the CLI itself).
    opaque_files: tuple[str, ...] = ()

    # -- helpers -----------------------------------------------------------
    def _env_for(self, home: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in self.override_env}
        env[self.home_env] = str(home)
        env.update(self.extra_env)
        return env

    def _auth_present(self, home: Path) -> bool:
        return all((home / rel).is_file() for rel in self.auth_files)

    def _copy_auth(self, src: Path, dst: Path) -> None:
        """Copy the login files, each parsed first and published atomically.

        The CLI may be writing a file as it is read; a truncated copy would
        replace a good one, so a file that does not parse is read once more
        and then refused.
        """
        blobs: dict[str, bytes] = {}
        for rel in self.auth_files:
            blobs[rel] = self._read_valid(src / rel, rel)
        for rel, data in blobs.items():
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(target, data, mode=0o600)

    def _read_valid(self, path: Path, rel: str) -> bytes:
        for attempt in (1, 2):
            data = path.read_bytes()
            if rel in self.opaque_files or not rel.endswith(".json"):
                return data
            try:
                json.loads(data)
                return data
            except ValueError:
                if attempt == 1:
                    time.sleep(0.4)
        raise ProviderError(f"{rel} is not readable right now (it may be mid-write); try again in a moment.")

    def _same_bytes(self, a: Path, b: Path) -> bool:
        try:
            return all((a / rel).read_bytes() == (b / rel).read_bytes() for rel in self.auth_files)
        except OSError:
            return False

    def _live_identity(self) -> Identity | None:
        try:
            return self.read_identity(self.live_home())
        except Exception:
            return None

    def active_number(self) -> str | None:
        live = self._live_identity()
        if live is None:
            return None
        for rec in self.store.records():
            if rec.identity.same_account(live):
                return rec.number
        return None

    def _resolve(self, ref: str) -> SlotRecord:
        ref_l = ref.strip().lower()
        for rec in self.store.records():
            if rec.number == ref_l or (rec.alias and rec.alias.lower() == ref_l) or (
                rec.email and rec.email.lower() == ref_l
            ):
                return rec
        raise ProviderError(f"no {self.display} account matches {ref!r}")

    def _view(self, rec: SlotRecord, active: str | None) -> AccountView:
        reading = self.cache.get(rec.number) or UsageReading()
        note = ""
        if reading.error:
            note = reading.error
        elif rec.kind == "api_key":
            note = "api key (no subscription usage)"
        return AccountView(
            provider=self.id,
            number=rec.number,
            email=rec.email,
            plan=rec.plan,
            alias=rec.alias,
            active=rec.number == active,
            disabled=rec.disabled,
            kind=rec.kind,
            usage=reading,
            note=note,
        )

    # -- Provider ----------------------------------------------------------
    def accounts(self, *, refresh: bool = False) -> list[AccountView]:
        if refresh:
            self.refresh_usage()
        active = self.active_number()
        return [self._view(r, active) for r in self.store.records()]

    def _store_login(self, src_home: Path, ident: Identity, slot: str | None) -> SlotRecord:
        with self.store.lock():
            rec = None
            if slot:
                rec = self._resolve(slot)
            else:
                rec = next(
                    (r for r in self.store.records() if r.identity.same_account(ident)),
                    None,
                )
            if rec is None:
                rec = SlotRecord(number=self.store.next_number())
            elif slot and not rec.identity.same_account(ident) and rec.email:
                raise ProviderError(
                    f"slot {rec.number} holds {rec.email}; this login is {ident.email or 'another account'}. "
                    "Add it without --slot, or remove the slot first."
                )
            self._copy_auth(src_home, self.store.home(rec.number))
            rec.email = ident.email or rec.email
            rec.account_id = ident.account_id or rec.account_id
            rec.plan = ident.plan or rec.plan
            rec.kind = ident.kind
            self.store.put(rec)
            return rec

    def add(self, *, slot: str | None = None) -> AccountView:
        live = self.live_home()
        problem = self.store_problem()
        if problem:
            raise ProviderError(problem)
        ident = self.read_identity(live)
        if ident is None or not self._auth_present(live):
            raise ProviderError(
                f"{self.display} is not signed in. Sign in with `{self.binary}` first, "
                f"or use `llmswap {self.id} login` to sign in to a new account."
            )
        rec = self._store_login(live, ident, slot)
        self.cache.forget(rec.number)
        return self._view(rec, self.active_number())

    def login(self, *, slot: str | None = None, device: bool = False) -> AccountView:
        if not self.installed():
            raise ProviderError(f"`{self.binary}` is not installed or not on PATH.")
        scratch_root = self.store.base / "signin"
        scratch_root.mkdir(parents=True, exist_ok=True)
        scratch = scratch_root / uuid.uuid4().hex[:12] / "home"
        scratch.mkdir(parents=True, mode=0o700)
        try:
            code = subprocess.call(
                self.login_argv(device=device), env=self._env_for(scratch)
            )
            ident = self.read_identity(scratch) if code == 0 else None
            if ident is None or not self._auth_present(scratch):
                raise ProviderError(f"{self.display} sign-in did not complete.")
            rec = self._store_login(scratch, ident, slot)
            live = self._live_identity()
            if live is not None and live.same_account(ident):
                # The default login is this account: give it the new login so
                # the two copies of one account do not drift apart.
                self._copy_auth(scratch, self.live_home())
            self.cache.forget(rec.number)
            return self._view(rec, self.active_number())
        finally:
            shutil.rmtree(scratch.parent, ignore_errors=True)

    def remove(self, ref: str) -> None:
        with self.store.lock():
            rec = self._resolve(ref)
            # A running session has this slot's home as its working login; moving
            # it away underneath would strand the session.
            lease = self.store.lease(rec.number)
            if not lease.acquire(timeout=0):
                self._busy(rec)
            try:
                self.store.drop(rec.number)
            finally:
                lease.release()
            self.cache.forget(rec.number)

    def running_sessions(self) -> int:
        """How many processes named like this CLI are running (0 when it cannot tell).

        A running CLI holds its login in memory and may write a refreshed token
        over the file a switch just replaced. It cannot tell whether the process
        uses the default login or a ``llmswap run`` slot, so the count is a hint.
        """
        try:
            if sys.platform == "win32":
                out = subprocess.run(
                    ["tasklist", "/FI", f"IMAGENAME eq {self.binary}.exe", "/NH"],
                    capture_output=True, text=True, timeout=5,
                ).stdout
                return out.lower().count(f"{self.binary}.exe")
            out = subprocess.run(["pgrep", "-x", self.binary], capture_output=True, text=True, timeout=5).stdout
            return len([ln for ln in out.split() if ln.isdigit() and int(ln) != os.getpid()])
        except (OSError, subprocess.SubprocessError):
            return 0

    def _capture_live(self) -> str | None:
        """Copy the live login back into the slot that owns it, if the live copy is the newer."""
        live = self._live_identity()
        if live is None:
            return None
        for rec in self.store.records():
            if rec.identity.same_account(live):
                slot_home = self.store.home(rec.number)
                if not self._auth_present(slot_home) or self.freshness(self.live_home()) >= self.freshness(slot_home):
                    self._copy_auth(self.live_home(), slot_home)
                return rec.number
        return None

    def switch(self, ref: str | None = None) -> AccountView:
        if not self.switchable:
            raise ProviderError(
                f"{self.display} keeps its default login where llmswap cannot swap it. "
                f"Use `llmswap run {self.id}:<account>` to run as an account."
            )
        problem = self.store_problem()
        if problem:
            raise ProviderError(problem)
        with self.store.lock():
            records = [r for r in self.store.records() if not r.disabled or ref]
            if not records:
                raise ProviderError(f"no {self.display} accounts saved. Run `llmswap {self.id} add`.")
            live = self._live_identity()
            owner = self.active_number()
            if owner is None and self._auth_present(self.live_home()):
                if live is not None:
                    raise ProviderError(
                        f"{self.display} is signed in as {live.email or 'an account'} that llmswap has not saved. "
                        f"Run `llmswap {self.id} add` first so this login is not lost."
                    )
                if not any(self._same_bytes(self.live_home(), self.store.home(r.number)) for r in self.store.records()):
                    raise ProviderError(
                        f"The {self.display} login file cannot be read, and no saved account holds a copy of it, "
                        "so it was left alone. Sign in again or restore it, then retry."
                    )
            if ref is None:
                nums = [r.number for r in records]
                after = nums.index(owner) + 1 if owner in nums else 0
                target = records[after % len(records)]
            else:
                target = self._resolve(ref)
            if owner == target.number:
                return self._view(target, owner)
            lease = self.store.lease(target.number)
            if not lease.acquire(timeout=0):
                self._busy(target)
            try:
                if owner is not None:
                    self._capture_live()
                slot_home = self.store.home(target.number)
                if not self._auth_present(slot_home):
                    raise ProviderError(f"slot {target.number} has no saved login; sign in again with `llmswap {self.id} login --slot {target.number}`.")
                self._copy_auth(slot_home, self.live_home())
                self.store.set_active(target.number)
            finally:
                lease.release()
            return self._view(target, target.number)

    def _busy(self, rec: SlotRecord):
        raise ProviderError(
            f"{self.display} account {rec.number} is in use by a running `llmswap run` session (or a ping). "
            "Close it first: two copies of one login would fight over its refresh token."
        )

    def _link_shared(self, home: Path) -> None:
        live = self.live_home()
        for name in self.shared_entries:
            src, dst = live / name, home / name
            if not src.exists() or dst.exists() or dst.is_symlink():
                continue
            try:
                dst.symlink_to(src, target_is_directory=src.is_dir())
            except OSError:
                if src.is_file():
                    shutil.copy2(src, dst)

    def run_spec(self, ref: str, args: list[str]) -> RunSpec:
        rec = self._resolve(ref)
        if rec.number == self.active_number():
            return RunSpec(argv=[self.binary, *args])
        home = self.store.home(rec.number)
        if not self._auth_present(home):
            raise ProviderError(f"slot {rec.number} has no saved login.")
        home.mkdir(parents=True, exist_ok=True)
        self._link_shared(home)
        return RunSpec(
            argv=[self.binary, *args],
            env={self.home_env: str(home), **self.extra_env},
            unset=self.override_env,
        )

    def run(self, ref: str, args: list[str]) -> None:
        """Run the CLI as ``ref`` and exit with its status.

        The CLI runs as a child so the slot's lease is held for as long as it
        lives. The default login's account runs plain, with no lease.
        """
        spec = self.run_spec(ref, args)
        env = {k: v for k, v in os.environ.items() if k not in spec.unset}
        env.update(spec.env)
        exe = shutil.which(spec.argv[0], path=env.get("PATH")) or spec.argv[0]
        lease = None
        if spec.env:
            rec = self._resolve(ref)
            lease = self.store.lease(rec.number)
            if not lease.acquire(timeout=0):
                self._busy(rec)
        try:
            code = subprocess.call([exe, *spec.argv[1:]], env=env)
        except KeyboardInterrupt:
            code = 130
        finally:
            if lease is not None:
                lease.release()
        raise SystemExit(code)

    def set_alias(self, ref: str, alias: str) -> None:
        with self.store.lock():
            rec = self._resolve(ref)
            clash = [r for r in self.store.records() if r.number != rec.number and alias and r.alias.lower() == alias.lower()]
            if clash:
                raise ProviderError(f"alias {alias!r} is already used by slot {clash[0].number}")
            rec.alias = alias
            self.store.put(rec)

    def set_disabled(self, ref: str, disabled: bool) -> None:
        with self.store.lock():
            rec = self._resolve(ref)
            rec.disabled = disabled
            self.store.put(rec)

    # -- usage -------------------------------------------------------------
    def _read_one(self, rec: SlotRecord, active: str | None) -> UsageReading:
        previous = self.cache.get(rec.number)
        if rec.kind == "api_key":
            return UsageReading(error=None, fetched_at=time.time())
        is_active = rec.number == active
        home = self.live_home() if is_active else self.store.home(rec.number)
        lease = None if is_active else self.store.lease(rec.number)
        if lease is not None and not lease.acquire(timeout=0):
            kept = previous.windows if previous else ()
            return UsageReading(windows=kept, fetched_at=previous.fetched_at if previous else None, error="in use")
        try:
            windows, plan = self.fetch_windows(home, may_refresh=not is_active)
        except UsageError as exc:
            kept = previous.windows if previous else ()
            return UsageReading(windows=kept, fetched_at=previous.fetched_at if previous else None, error=exc.code)
        except Exception:
            kept = previous.windows if previous else ()
            return UsageReading(windows=kept, fetched_at=previous.fetched_at if previous else None, error="read failed")
        finally:
            if lease is not None:
                lease.release()
        if plan and plan != rec.plan:
            rec.plan = plan
            self.store.put(rec)
        return UsageReading(windows=tuple(windows), fetched_at=time.time())

    def refresh_usage(self, refs: list[str] | None = None, *, force: bool = False) -> None:
        if "usage" not in self.capabilities:
            return
        active = self.active_number()
        wanted = [self._resolve(r) for r in refs] if refs else self.store.records()
        todo = [r for r in wanted if force or self.cache.due(r.number)]
        if not todo:
            return

        def work(rec: SlotRecord) -> None:
            reading = self._read_one(rec, active)
            self.cache.put(rec.number, reading)

        with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
            list(pool.map(work, todo))

    # -- warm-up -----------------------------------------------------------
    def warm(self, ref: str, *, prompt: str, model: str | None = None) -> WarmOutcome:
        if "warm" not in self.capabilities:
            return WarmOutcome(False, "warm-up is not supported for this provider")
        rec = self._resolve(ref)
        spec = self.run_spec(rec.number, [])
        lease = self.store.lease(rec.number) if spec.env else None
        if lease is not None and not lease.acquire(timeout=0):
            return WarmOutcome(False, "account is in use by a running session")
        try:
            return self._ping(spec, prompt, model)
        finally:
            if lease is not None:
                lease.release()

    def _ping(self, spec: RunSpec, prompt: str, model: str | None) -> WarmOutcome:
        argv = self.warm_argv(prompt, model)
        env = {k: v for k, v in os.environ.items() if k not in spec.unset}
        env.update(spec.env)
        scratch = tempfile.mkdtemp(prefix="llmswap-warm-")
        try:
            proc = subprocess.run(
                argv,
                env=env,
                cwd=scratch,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180,
            )
        except FileNotFoundError:
            return WarmOutcome(False, f"`{self.binary}` not found")
        except subprocess.TimeoutExpired:
            return WarmOutcome(False, "timed out", ambiguous=True)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if proc.returncode == 0:
            return WarmOutcome(True, "ok")
        return WarmOutcome(False, f"exit {proc.returncode}")


def exec_spec(spec: RunSpec) -> None:
    """Replace this process with the CLI (POSIX) or run it and exit (Windows)."""
    env = {k: v for k, v in os.environ.items() if k not in spec.unset}
    env.update(spec.env)
    exe = shutil.which(spec.argv[0], path=env.get("PATH")) or spec.argv[0]
    if sys.platform == "win32":
        raise SystemExit(subprocess.call([exe, *spec.argv[1:]], env=env))
    os.execvpe(exe, [exe, *spec.argv[1:]], env)
