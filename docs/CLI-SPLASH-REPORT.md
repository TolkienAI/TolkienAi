# CLI splash report

Branch: `cli-splash` (local only, nothing pushed). Service not restarted; `tolkienai-clients` untouched; credit line untouched.

## What was built

A startup banner for the TolkienAI CLI, in `tolkienai/splash.py`, wired into `tolkienai/cli.py`.

- **Art:** original 5-row block letters for TOLKIENAI, fading sage `#6fb39f` to gold `#f0c060` top to bottom. A ring-and-T mark (ring sage, T gold) sits to its left when the terminal is wide enough (67+ columns) and is dropped on narrower ones. Under about 56 columns the art is replaced by a plain gold `TOLKIENAI` title.
- **Box:** real state of this install, read without spending tokens: Available Tools (the 5 from the tool registry), Doors (Telegram, Web, Android, Desktop), Brains (ChatGPT, Gemini, and Radium only when `RADIUM_API_KEY` is in the secrets file), version, workspace path, paired device count.
- **Door states:** Telegram is `live` when enabled, token present, account paired and the service answers; otherwise `needs pairing`, `no token`, `ready` or `off`. Web is `live` when the service answers /api/health (0.4 s probe), else `service stopped`. Android and Desktop (the `android` and `windows` node platforms) are `live` with a paired device and the service up, `paired` if the service is down, `ready` with none, `off` if the app door is disabled.
- **Footer and welcome line** under the box. The footer wraps to the terminal width.
- **Bare `tolkienai`** now shows the banner then the command help, exit 0. It used to be an argparse error. Off a terminal it prints only the help.
- **Interactive `tolkienai test-chat`** (no `-m`) shows the banner; added a `/help` command to that chat loop, since the footer points at it.

## When it shows (and when it does not)

Only when stdout is a TTY. Never with `--quiet`/`-q` (global flag, also accepted after `test-chat`), never piped, never on other subcommands (`pair`, `nodes`, `status`, ...), never for `test-chat -m`. `tolkienai pair --help` is byte-identical to before the change (checked against the previous commit). `NO_COLOR` or `TERM=dumb` gives the same layout in plain text; truecolor terminals get 24-bit sage/gold, other colour terminals get the nearest 256-colour. If gathering state fails for any reason the banner is skipped and the command still runs.

## Captured render

Captured through a real pty at 100 columns on this machine. Files: `docs/captures/splash-plain.txt` (NO_COLOR) and `docs/captures/splash-color.ansi` (truecolor, raw escape codes; view with `cat`).

```

  ▄▄▄▄▄▄▄     █████  ███  █     █   █ █████ █████ █   █  ███  █████
 █ █████ █      █   █   █ █     █  █    █   █     ██  █ █   █   █  
█▌   █   ▐█     █   █   █ █     ███     █   ████  █ █ █ █████   █  
 █   █   █      █   █   █ █     █  █    █   █     █  ██ █   █   █  
  ▀▀▀▀▀▀▀       █    ███  █████ █   █ █████ █████ █   █ █   █ █████

┌─ TolkienAI ────────────────────────────────────────────────────────────────┐
│ Available Tools  list_files · read_file · write_file · run_command         │
│                  web_fetch                                                 │
│ Doors            Telegram needs pairing · Web live · Android live          │
│                  Desktop live                                              │
│ Brains           ChatGPT ready · Gemini (default) ready                    │
│                                                                            │
│ Version          0.5.0                                                     │
│ Workspace        /home/errin/tolkienai/workspace                           │
│ Paired devices   4                                                         │
└────────────────────────────────────────────────────────────────────────────┘
5 tools · 3 of 4 doors live · type /help, or run `tolkienai --help`

Welcome back. What shall we work on?
```

## Tests

- New `tests/test_splash.py`: 17 tests (sections present, plain has no escapes, exact sage/gold RGB, 256-colour fallback, box alignment at several widths, narrow fallback, NO_COLOR/dumb, state collection incl. Radium only with key and service-down not "live", banner on TTY, none when piped, `--quiet`/`-q`, none on subcommands, `pair --help` content, test-chat interactive vs scripted, broken splash never breaks the command).
- Full suite: **398 tests, OK** (the previous 381 plus 17 new).

## How to see it

Run `tolkienai` with no arguments in a terminal. `tolkienai --quiet` skips it; `NO_COLOR=1 tolkienai` for plain text.
