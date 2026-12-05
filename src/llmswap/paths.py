"""Where llmswap keeps its own data.

``LLMSWAP_HOME`` wins (tests and portable installs). Otherwise the root is
``$XDG_DATA_HOME/llmswap`` (default ``~/.local/share/llmswap``) on Linux and
``~/.llmswap`` on macOS and Windows, the same split claude-swap uses for its own
backup root. Claude Code accounts stay in claude-swap's root (see
``providers/claude.py``); everything else lives here, one folder per provider.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def root() -> Path:
    env = os.environ.get("LLMSWAP_HOME")
    if env:
        return Path(env)
    if sys.platform.startswith("linux"):
        xdg = os.environ.get("XDG_DATA_HOME", "")
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
        return base / "llmswap"
    return Path.home() / ".llmswap"


def provider_dir(provider_id: str) -> Path:
    return root() / provider_id


def config_path() -> Path:
    return root() / "config.json"


def warmup_state_path() -> Path:
    return root() / "warmup_state.json"


def logs_dir() -> Path:
    return root() / "logs"
