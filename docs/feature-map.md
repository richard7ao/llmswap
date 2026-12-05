# Feature map: what the existing switchers do

Research behind llmswap's design, read on 5 Dec 2026. Each row names the project, what it does well and what llmswap took from it. Everything is open source or public documentation; patterns are re-implemented, not copied, and credited here and in the README.

## The field

| Project | Providers | What it does well | Gap llmswap fills |
|---|---|---|---|
| [realiti4/claude-swap](https://github.com/realiti4/claude-swap) (MIT) | Claude Code | Slots, switching without logging out, live 5h/7d usage, auto-switch before a limit, `run` for parallel sessions, TUI and macOS menu bar, Keychain and file credentials, `--json` contract, locks shared with Claude Code | Claude only; no warm-up |
| [aneym/codex-swap](https://github.com/aneym/codex-swap) (MIT) | Codex | Lowest-usage pick at launch (`cx`), sticky primary and reserve accounts, per-slot usage store that decays at `resets_at`, seeds usage through isolated `CODEX_HOME`s, snapshots rotated tokens back into the slot, never runs `codex logout` (it revokes the refresh token server-side), `anchor` for one weekly-window probe | Codex only, macOS only |
| [errhythm/ccswap](https://github.com/errhythm/ccswap) (MIT, a claude-swap fork) | Claude, Codex, Antigravity | Per-provider commands, Codex session mode with a private `CODEX_HOME`, banked resets and credits, optional Haiku warm-up during auto-switch, Raycast extension, a CLIProxyAPI-compatible hub | No Gemini CLI, Copilot or opencode; warm-up only rides on auto-switch, not on a native scheduler |
| [Lampese/codex-switcher](https://github.com/Lampese/codex-switcher) | Codex (desktop app) | Warm-up: manual, automatic after each reset, and timed once per day; skips a slot missed while the machine slept instead of warming late; failing accounts retry with growing delay; menu-bar/tray modes | A GUI app, not a CLI; Codex only |
| [n2ns/planswap](https://github.com/n2ns/planswap) | Claude Code, Codex, Antigravity | VS Code sidebar with remaining usage per account and a recommendation for which to use | Lives inside VS Code only |
| [wonderbyte/cwarm](https://github.com/wonderbyte/cwarm) (MIT) | Claude Code | Warm-up on cron times in a time zone; `skip_if_warm` saves a request when the window is open; always restores the previously active account; systemd unit | Claude only; switches the live login to warm |
| [vdsmon/claude-warmup](https://github.com/vdsmon/claude-warmup), [claude-session-warmer](https://github.com/decisionvex/claude-session-warmer) | Claude Code | One Haiku "hi" before the workday through the official CLI; time-zone aware | One account, fixed schedule |
| [burakdede/aisw](https://github.com/burakdede/aisw) (Rust) | Claude, Codex, Gemini | Named profiles through the CLIs' own env overrides (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`), credentials treated as opaque files, a backup on every switch, shell hook | No usage, no rotation, no warm-up |
| [steipete/CodexBar](https://github.com/steipete/CodexBar), [ClaudeBar](https://github.com/tddworks/ClaudeBar), Quosparr | Many (usage only) | Menu-bar usage with reset countdowns across many providers; notification before you run out | Read-only: they do not switch or warm |
| [farion1231/cc-switch](https://github.com/farion1231/cc-switch) | Claude, Codex, Gemini, opencode | Switches API endpoints and provider presets | Different problem (API providers), not subscription accounts |

## Patterns llmswap adopts

1. **One private home per account** (aisw, ccswap, claude-swap `run`): each provider CLI is pointed at its own directory with its own env variable. Parallel sessions then need no switching at all.
2. **Switch by swapping one credential file, snapshotting the outgoing one first** (claude-swap, codex-swap): single-use refresh tokens rotate, so the live file is copied back into the slot that owns it before another is written.
3. **Never log out** (codex-swap): `codex logout` revokes the refresh token on the server and kills every saved copy. llmswap never runs it.
4. **Usage from the provider's own read-only endpoints**, with a durable per-account store that decays at `resets_at` (codex-swap) and a poll policy that survives dashboards repainting (claude-swap's `UsageStore`).
5. **Warm-up** (Lampese, cwarm, ccswap): the smallest request through the official CLI, skipped when the window is already open, skipped (not run late) when the machine slept through its time, retried with growing delay on failure, restoring the active login afterwards.
6. **Native schedulers** (claude-swap's `launch_agent`, cwarm's systemd unit): launchd, systemd user timers or cron, Task Scheduler.

## What llmswap adds

- One tool and one dashboard over every provider, behind a provider interface where adding one is one module (`src/llmswap/providers/`).
- A warm-up scheduler that computes each account's next ping from that window's own reset time instead of a fixed clock list, with quiet hours and per-account opt-in.
- Gemini CLI support next to Claude Code and Codex, written from Gemini CLI 0.72.0's bundled source. It has not been tried against a live Gemini account.

## Evidence for provider behaviour

Claims in the provider modules cite what was read or measured (source read, or a command run against the installed CLI with an empty temporary home; no live account was used for Codex or Gemini yet). Versions studied: Claude Code 2.1.337, Codex CLI 0.174.0 (`openai/codex` source at commit of 5 Dec 2026), Gemini CLI 0.72.0, GitHub Copilot CLI 1.0.121, opencode 1.19.6.

Considered and left out of v1 (GitHub Copilot CLI, opencode, Cursor CLI, Grok CLI), with the reason for each, in [providers.md](providers.md#considered-not-in-v1).
