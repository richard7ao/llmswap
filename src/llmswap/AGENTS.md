# src/llmswap

The provider layer: Codex, Gemini CLI and the Claude adapter behind one interface, plus the cross-provider surfaces and warm-up. It imports `claude_swap` for the Claude engine and a few leaf helpers (`fsutil`, `locking`, `usage_bars`); `claude_swap` never imports it.

- `model.py` is the vocabulary (`Window`, `Identity`, `UsageReading`, `AccountView`). Surfaces render these, never a provider's raw payload.
- `providers/` holds one module per provider ([providers/AGENTS.md](providers/AGENTS.md)). `store.py` and `usage_cache.py` are the slot roster and the durable usage reading they share.
- `cli.py`, `render.py`, `tui.py`, `menubar.py` parse and paint. No account logic.
- `recommend.py` names the account with the most room; the dashboard, `list` and the menu bar all print its line. `render.py` owns the shared row layout (fixed columns, one accent, neutral/yellow/red bars) so every surface looks the same.
- `rotate.py` is the rotation rule for non-Claude providers. `warm/` is warm-up: `plan.py` decides (pure), `runner.py` runs one pass, `schedule.py` installs it in launchd, systemd/cron or Task Scheduler.
- `--json` output (`list --json`) is a contract: add fields, never rename or remove.
- No token in any log, message, error code or JSON. Error codes are short fixed strings.
- Tests: `tests/llmswap/`, against temporary homes and fake providers. Never install a real scheduler job or call a real provider in a test.
