# Warm-up

How the scheduled pings decide, and what runs on your machine. The commands are in the [README](../README.md#warm-up-pings).

## Terms

`llmswap warm enable` prints the provider-terms notice (Anthropic's clause on automated access, OpenAI's on programmatic extraction) and asks you to type `yes`, or pass `--i-accept-provider-terms`, once. `warm add --all` never includes Claude accounts. The wording is in the [README](../README.md#warm-up-pings).

## The rule

A 5-hour window starts at an account's first request and resets exactly five hours later. An account is **cold** when it has no running 5-hour window: it never started one, or the one it had has reset. `llmswap warm tick` pings an account when all of these hold (`warm/plan.py`, `decide`):

1. The account is listed with `llmswap warm add` and not disabled, and warm-up is on.
2. It is an OAuth login (API keys have no window) and the provider reports a 5-hour window.
3. Its weekly window is not full.
4. Its 5-hour window is cold, confirmed by a fresh usage read just before the ping.
5. The usage reading is at most 15 minutes old and has no error, and a cold window is confirmed with a fresh read just before the ping. (A Claude account whose response omits the 5-hour window, or a Codex window reported at 0% with a reset a full window away, counts as cold. A Codex plan that reports only a weekly window has no 5-hour window to warm and is skipped; a Codex Business plan did exactly that on 5 Dec 2026.)
6. It is outside quiet hours, and past the account's `--earliest` time if one is set.
7. It was not pinged within the last 20 minutes, and the reading is not older than our own last ping (an old reading cannot show the window that ping started).
8. It is not waiting out a failure: after a failed ping the account is retried after 5, 10, 20 ... minutes, at most 2 hours.

Because the decision follows each account's own reset time, several accounts end up staggered by the order they were used, and each restarts the moment it resets, within one tick.

The ping guard is written before the request goes out, so a crash or a timeout is never followed by a second ping on the next tick; only a failure that provably sent nothing is retried.

## What a ping is

One request through the official CLI as that account, in an empty temporary directory:

- Claude Code: `claude -p "<prompt>" --model haiku --no-session-persistence --disable-slash-commands`, with `CLAUDE_CONFIG_DIR` set to the account's session profile (the default login is never switched).
- Codex: `codex exec --skip-git-repo-check --ephemeral -s read-only "<prompt>"` with low reasoning effort, with `CODEX_HOME` set to the account's private home (the default login runs as is).

The job also carries the variables that pick your store (`LLMSWAP_HOME`, `CODEX_HOME`, `GEMINI_CLI_HOME`, `CLAUDE_CONFIG_DIR`, `XDG_*`) as they were when you ran `warm enable`; run it again after changing them.

The prompt is `Reply with the single word: ok` unless you change it in `config.json`. `--model` per account overrides the model.

## The scheduler

`llmswap warm enable` installs one job that runs `llmswap warm tick --quiet` every N minutes (5 by default):

| Platform | Mechanism | Where |
|---|---|---|
| macOS | LaunchAgent `com.llmswap.warmup` with `StartInterval` | `~/Library/LaunchAgents/` |
| Linux | systemd user timer `llmswap-warm.timer`; cron when systemd user units are unavailable | `~/.config/systemd/user/`, or your crontab (marked `# llmswap-warm`) |
| Windows | Task Scheduler task `llmswap-warm` created with `schtasks` | Task Scheduler library |

`llmswap warm disable` removes it. A laptop that slept simply runs the next tick on wake: an account that went cold meanwhile is pinged then (outside quiet hours).

## Files

- `config.json` (the llmswap data directory): the `warmup` section (`enabled`, `interval_minutes`, `quiet_hours`, `prompt`, `accounts`).
- `warmup_state.json`: per account, the last ping, failures and the last attempt.
- `logs/warmup.log`: one line per ping and failure. No tokens or response text are written.
