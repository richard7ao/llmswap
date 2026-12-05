"""One warm-up pass: read usage, decide, ping, remember.

``tick`` is what the platform scheduler runs every few minutes. It is safe to
run twice at once (a lock makes the second pass return at once), never raises
for one account's failure, and keeps a small state file so a ping is not
repeated and a failing account is retried with growing delay.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime

from claude_swap.fsutil import atomic_write_text
from claude_swap.locking import FileLock

from llmswap import paths
from llmswap.config import WarmConfig, load_warm
from llmswap.model import AccountView
from llmswap.providers import registry
from llmswap.providers.base import ProviderError, resolve_ref
from llmswap.warm import plan

SETTLE_S = 4.0  # let the provider register the request before reading back
MAX_READING_AGE_S = 15 * 60  # a ping needs a reading at most this old, free of errors


@dataclass(frozen=True)
class Line:
    ref: str
    action: str  # "pinged" | "failed" | "skipped" | "would-ping"
    detail: str
    look_again_at: float | None = None


def load_state() -> dict:
    try:
        return json.loads(paths.warmup_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    paths.warmup_state_path().parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(paths.warmup_state_path(), json.dumps(state, indent=2, sort_keys=True))


def _log(message: str) -> None:
    """One line per attempt, never a token. Kept small by rewriting past 200 KB."""
    path = paths.logs_dir() / "warmup.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
    try:
        if path.exists() and path.stat().st_size > 200_000:
            path.write_text("".join(path.read_text().splitlines(keepends=True)[-500:]))
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {message}\n")
    except OSError:
        pass


def _view(provider, number: str) -> AccountView | None:
    return resolve_ref(provider.accounts(), number)


def tick(
    *,
    now: datetime | None = None,
    cfg: WarmConfig | None = None,
    dry_run: bool = False,
    only: str | None = None,
    force_enabled: bool = False,
    sleep=time.sleep,
) -> list[Line]:
    cfg = cfg or load_warm()
    now = now or datetime.now().astimezone()
    if not (cfg.enabled or force_enabled):
        return []
    lock = FileLock(paths.root() / "warm.lock", timeout=0)
    if not lock.acquire(timeout=0):
        return [Line("-", "skipped", "another warm-up pass is running")]
    try:
        return _pass(cfg, now, dry_run, only, sleep)
    finally:
        lock.release()


def _pass(cfg, now, dry_run, only, sleep) -> list[Line]:
    state = load_state()
    lines: list[Line] = []
    for ref, account in sorted(cfg.accounts.items()):
        if only and ref != only:
            continue
        try:
            lines.append(_one(ref, account, cfg, now, dry_run, state, sleep))
        except ProviderError as exc:
            lines.append(Line(ref, "failed", str(exc)[:120]))
        except Exception as exc:  # one account must not stop the others
            lines.append(Line(ref, "failed", exc.__class__.__name__))
    if not dry_run:
        _save_state(state)
    return lines


def _one(ref, account, cfg, now, dry_run, state, sleep) -> Line:
    provider_id, _, number = ref.partition(":")
    provider = registry.get(provider_id)
    if not provider.installed():
        return Line(ref, "skipped", f"`{provider.binary}` is not installed")
    if "warm" not in provider.capabilities or "usage" not in provider.capabilities:
        return Line(ref, "skipped", "this provider has no 5-hour window to warm")
    view = _view(provider, number)
    if view is None:
        return Line(ref, "skipped", "account not found")
    rec = state.get(ref, {})

    def decide(v: AccountView) -> plan.Decision:
        return plan.decide(
            v, account, cfg, now,
            last_warm=rec.get("last_warm"),
            fail_count=int(rec.get("fail_count", 0)),
            last_attempt=rec.get("last_attempt"),
        )

    # A cheap read first: usage the cache still trusts costs nothing.
    provider.refresh_usage([view.number])
    view = _view(provider, number) or view
    decision = decide(view)
    if not decision.ping:
        return Line(ref, "skipped", decision.reason, decision.look_again_at)
    # The reading says cold. Confirm with a fresh one before spending a request.
    provider.refresh_usage([view.number], force=True)
    view = _view(provider, number) or view
    decision = decide(view)
    if not decision.ping:
        return Line(ref, "skipped", decision.reason, decision.look_again_at)
    t = now.timestamp()
    fetched = view.usage.fetched_at
    if view.usage.error or fetched is None or t - fetched > MAX_READING_AGE_S:
        why = view.usage.error or "reading is too old"
        return Line(ref, "skipped", f"no fresh usage ({why})")
    if dry_run:
        return Line(ref, "would-ping", decision.reason)

    # The guard is written before the request: a crash or a timeout mid-ping
    # must not turn into a second ping on the next tick.
    previous_warm = rec.get("last_warm")
    rec["last_warm"] = t
    rec["last_attempt"] = t
    state[ref] = rec
    _save_state(state)
    outcome = provider.warm(view.number, prompt=cfg.prompt, model=account.model)
    if not outcome.ok and not outcome.ambiguous:
        # The request definitely did not go through: the guard is not needed.
        if previous_warm is None:
            rec.pop("last_warm", None)
        else:
            rec["last_warm"] = previous_warm
    if outcome.ok:
        rec.update(fail_count=0, last_result="ok")
        _log(f"{ref} pinged ok")
        sleep(SETTLE_S)
        provider.refresh_usage([view.number], force=True)
        after = _view(provider, number)
        w = after.usage.window("5h") if after else None
        if w is not None and w.running(time.time()):
            return Line(ref, "pinged", "window started", w.resets_at)
        return Line(ref, "pinged", "sent; the provider has not reported the new window yet")
    rec["fail_count"] = int(rec.get("fail_count", 0)) + 1
    rec["last_result"] = outcome.detail
    state[ref] = rec
    _log(f"{ref} ping failed: {outcome.detail}")
    return Line(ref, "failed", outcome.detail, t + plan.backoff_s(rec["fail_count"]))
