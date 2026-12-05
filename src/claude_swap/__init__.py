"""Multi-account switcher for Claude Code."""

from importlib.metadata import PackageNotFoundError, version


def _installed_distribution() -> tuple[str, str]:
    """The installed distribution's name and version.

    llmswap ships this package as ``llmswap-cli``; an old standalone install of
    claude-swap still reports as ``claude-swap``.
    """
    for name in ("llmswap-cli", "claude-swap"):
        try:
            return name, version(name)
        except PackageNotFoundError:
            continue
    return "llmswap-cli", "0+unknown"


DIST_NAME, __version__ = _installed_distribution()

from claude_swap.switcher import ClaudeAccountSwitcher

__all__ = ["ClaudeAccountSwitcher", "__version__"]
