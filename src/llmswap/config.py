"""llmswap's own settings (``config.json`` under the llmswap root).

Only warm-up settings live here today. Everything is opt-in: a fresh install
pings nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from claude_swap.fsutil import atomic_write_text

from llmswap import paths

DEFAULT_PROMPT = "Reply with the single word: ok"


@dataclass
class AccountWarm:
    enabled: bool = True
    model: str | None = None
    earliest: str | None = None  # "HH:MM": never start a window before this local time


@dataclass
class WarmConfig:
    enabled: bool = False
    terms_accepted: bool = False  # the user confirmed they read their providers' terms
    interval_minutes: int = 5
    quiet_start: str | None = None  # "HH:MM" local; no pings from here ...
    quiet_end: str | None = None  # ... until here (may wrap midnight)
    prompt: str = DEFAULT_PROMPT
    accounts: dict[str, AccountWarm] = field(default_factory=dict)  # "codex:2" -> settings

    def to_json(self) -> dict:
        return {
            "enabled": self.enabled,
            "terms_accepted": self.terms_accepted,
            "interval_minutes": self.interval_minutes,
            "quiet_hours": {"start": self.quiet_start, "end": self.quiet_end},
            "prompt": self.prompt,
            "accounts": {
                ref: {"enabled": a.enabled, "model": a.model, "earliest": a.earliest}
                for ref, a in sorted(self.accounts.items())
            },
        }

    @classmethod
    def from_json(cls, data: dict) -> "WarmConfig":
        quiet = data.get("quiet_hours") or {}
        accounts = {}
        for ref, body in (data.get("accounts") or {}).items():
            body = body or {}
            accounts[str(ref)] = AccountWarm(
                enabled=bool(body.get("enabled", True)),
                model=body.get("model"),
                earliest=body.get("earliest"),
            )
        try:
            interval = int(data.get("interval_minutes", 5))
        except (TypeError, ValueError):
            interval = 5
        return cls(
            enabled=bool(data.get("enabled", False)),
            terms_accepted=bool(data.get("terms_accepted", False)),
            interval_minutes=min(60, max(1, interval)),
            quiet_start=quiet.get("start"),
            quiet_end=quiet.get("end"),
            prompt=str(data.get("prompt") or DEFAULT_PROMPT),
            accounts=accounts,
        )


def load_warm() -> WarmConfig:
    try:
        data = json.loads(paths.config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return WarmConfig.from_json(data.get("warmup") or {})


def save_warm(cfg: WarmConfig) -> None:
    try:
        data = json.loads(paths.config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data["warmup"] = cfg.to_json()
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(paths.config_path(), json.dumps(data, indent=2, sort_keys=True))


def parse_hhmm(text: str) -> tuple[int, int]:
    try:
        h, m = text.split(":")
        hh, mm = int(h), int(m)
    except ValueError:
        raise ValueError(f"{text!r} is not a time like 07:30") from None
    if not (0 <= hh < 24 and 0 <= mm < 60):
        raise ValueError(f"{text!r} is not a time like 07:30")
    return hh, mm
