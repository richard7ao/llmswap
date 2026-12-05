# Providers

What llmswap does for each CLI, and what each claim rests on. Versions are the ones read on 5 Dec 2026: Claude Code 2.1.337, Codex CLI 0.174.0, Gemini CLI 0.72.0. The module docstring of each provider (`src/llmswap/providers/`) holds the same evidence next to the code that depends on it.

## How a provider is built

`providers/base.py` defines `Provider`, the one interface every surface uses, and `ProfileProvider`, which implements it for a CLI whose login is a few files under a home directory chosen by an environment variable. Such a provider supplies:

- the variable (`CODEX_HOME`), the files that are the login, and the entries of the default home worth sharing with a private home (config, skills);
- `read_identity(home)`: who a login belongs to, never a token;
- `login_argv`: how to sign in (the CLI's own command, run with the variable pointing at a scratch home);
- `fetch_windows(home)`: usage windows, raising `UsageError("code")` on failure;
- `warm_argv`: the smallest request through the CLI.

Claude Code does not use `ProfileProvider`: `providers/claude.py` adapts claude-swap's `ClaudeAccountSwitcher`, which already owns slots, the Keychain, locks shared with Claude Code, usage polling and session mode.

Adding a provider is one module in `providers/` and one line in `providers/registry.py`.

## Claude Code

Everything claude-swap does; see [claude-code.md](claude-code.md). Usage is Claude's `five_hour` and `seven_day` windows from its OAuth usage endpoint. Warm-up runs `claude -p` against a session profile (`CLAUDE_CONFIG_DIR`), so the default login is never switched for a ping.

## Codex

- The home is `$CODEX_HOME` or `~/.codex`. With the default `cli_auth_credentials_store = "file"` the login is `<home>/auth.json` (`tokens.id_token`, `access_token`, `refresh_token`, `account_id`, `last_refresh`). If `config.toml` sets `keyring` or `auto`, the login is in the OS keyring, which llmswap cannot swap: `add`, `switch` and `login` refuse and say to set the store to `file` and log in again. llmswap always runs its own Codex calls (login, usage, pings, `run`) with `cli_auth_credentials_store="file"`.
- Safety rules that apply to every swap: an unreadable live `auth.json` is never overwritten unless a saved slot holds identical bytes; a login is parsed before it is copied; when the live login is captured back, the newer of the two copies (by `last_refresh`) wins; and a slot being used by `llmswap run` (or a ping) cannot be switched to, because two copies of one rotating refresh token would invalidate each other.
- Identity comes from the id token's claims: `email`, and under `https://api.openai.com/auth` the plan and `chatgpt_account_id`. Two workspaces under one email (personal and Team) are two accounts, matched by workspace id.
- Usage is `GET https://chatgpt.com/backend-api/wham/usage` with the access token and `ChatGPT-Account-Id`. `rate_limit.primary_window` and `secondary_window` give `used_percent`, `limit_window_seconds` (18000 is the 5-hour window, 604800 the weekly one) and `reset_at`. Redirects are refused so the token cannot go to another host.
- An idle account whose access token has expired is read through `codex app-server` (`account/rateLimits/read`) in that account's private home. Codex refreshes and saves its own login; llmswap never posts a refresh token. The active account is reported as "token expired" instead of refreshed, because a running Codex owns it.
- `codex logout` revokes the refresh token server-side. llmswap never runs it.
- Switching copies the target's `auth.json` into the default home after capturing the live one back into the slot that owns it. Codex processes already running keep their old login until restarted.
- Private homes (`llmswap run codex:2`) link `config.toml`, `AGENTS.md`, `rules/`, `prompts/` and `skills/` from the default home; sessions and history stay per account.

## Gemini CLI

- The CLI keeps its state in `<home>/.gemini`, where `<home>` is `$GEMINI_CLI_HOME` when set, else the user's home.
- The OAuth login is in the OS keychain by default, one entry for the machine. With `GEMINI_FORCE_FILE_STORAGE=true` it is in `<home>/.gemini/gemini-credentials.json`, encrypted with a key derived from the host and user name. `<home>/.gemini/google_accounts.json` names the active account in plain JSON.
- So each llmswap Gemini account has a private home and runs with both variables set. The default login is in the keychain, so `switch` is not offered; use `llmswap run gemini:<n>`.
- `llmswap gemini login` runs `gemini` with the private home; sign in, then exit Gemini. The account appears in `llmswap list` once `google_accounts.json` names it.
- Quota is per model per day, read by the CLI itself. llmswap does not read it yet, and Gemini has no 5-hour window to warm.

## Considered, not in v1

| CLI | Why not yet |
|---|---|
| GitHub Copilot CLI 1.0.121 | It documents `COPILOT_HOME` and token variables (`COPILOT_GITHUB_TOKEN`, `GH_TOKEN`), but the login itself is kept by a native module (not readable from its JavaScript), so no per-account identity or login file was found to swap. |
| opencode 1.19.6 | `XDG_DATA_HOME` gives a private `opencode/auth.json` (measured: `opencode auth list` reads `$XDG_DATA_HOME/opencode/auth.json`), but that file holds provider credentials with no account identity to tell two logins of one provider apart. |
| Cursor CLI | Its docs name `CURSOR_CONFIG_DIR` for the config directory, so private homes should work, but the login file's format could not be checked without a Cursor login. |
| Grok CLI | Its docs name `grok login`, and third-party tools report the login in `~/.grok/auth.json`, but neither the file's format nor a home override could be checked without a Grok login. |

Each returns when its login can be named and swapped safely, which needs a real login to read. A provider is one module (see above); contributions with that evidence are welcome.
