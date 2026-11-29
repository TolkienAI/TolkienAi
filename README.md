# TolkienAI

A personal agent service. One agent core, multiple model backends ("brains") behind one
interface, multiple interfaces ("doors"), tool use gated by ask-first approvals, an
append-only audit log, and a token counter. The plan is `SPEC.md`.

## Architecture

- **Slice 0:** the service runs. Two brains sit behind one interface, and the token
  counter is on.
- **Slice 1:** the Telegram door. Message it from a phone: `/brain`, `/usage`, and
  ✅/❌ approval buttons.
- **Slice 2:** hands. Files, commands, and web fetch, each on a leash, with ask-first
  approvals and an audit log.
- **Slice B:** the builder-driver. The service commissions Claude Code to build itself,
  behind a merge gate.
- **Slice 3:** the web face. Chat, token counter, approval buttons, and the audit log on
  a page, for paired devices on the tailnet.
- **Crew slice (backend):** the chief plus user-defined bots. Each bot has a role, an
  avatar, a personality, a preferred brain, and only the tools it is given. One task at
  a time per bot.
- **Feature set (this build, 0.6.0):** plugins and skills, scheduled jobs, artifacts,
  projects, MCP, slash commands on every door — see below.

## Everyday commands (on the server)

| Command | What it does |
|---|---|
| `tolkienai test-chat` | Chat from the terminal. `--brain gemini` or `--brain chatgpt`; inside the chat, `/brain <name>` switches. |
| `tolkienai test-chat -b gemini -m "What is 2+2?"` | One question, one answer, then the token counter. |
| `tolkienai brains` | Is each brain ready, and if not, what to do. |
| `tolkienai login chatgpt` | One-time "Sign in with ChatGPT" (runs OpenAI's own Codex CLI sign-in). |
| `tolkienai usage` | The token counter. `tolkienai usage-reset` is the manual reset. |
| `tolkienai status` | Is the service healthy. |
| `tolkienai approvals` | What is waiting for yes/no. `--all` shows past ones too. |
| `tolkienai approve <id>` / `tolkienai deny <id>` | The decision. Yes runs that exact action once; no answer in 10 minutes counts as no. |
| `tolkienai audit` | Every tool call, request, decision and result. `--verify` checks nothing was edited. |
| `tolkienai allowlist` | The exact command forms that run without asking. |
| `systemctl --user restart tolkienai` | Restart the service. |

## The crew — bots and their tasks (Crew slice)

The chief is the default bot. No bots are created by default. A bot is not a second
agent: it is the same core taking a turn with its own prompt, **only the tools it was
given** (default: none — chat-only), and its own bucket in the token counter. The
approved command list, the approval queue, the sandbox, and the audit log are the chief's
own, unchanged.

| Command | What it does |
|---|---|
| `tolkienai bot add Wren --role "drafts posts"` | Make a bot. Options: `--personality "…"` (the owner's words), `--color #d98c5f`, `--glyph W`, `--brain gemini`, `--tools files,commands,web` (or `all` / `none`), `--group "writing"`. |
| `tolkienai bot list` / `tolkienai bot show Wren` | The crew (the chief first), what each bot is doing and what it has spent. |
| `tolkienai bot edit Wren --tools files` | Change anything; `--name` renames (the id stays). The chief only takes `--color`, `--glyph`, `--group`. |
| `tolkienai bot remove Wren` | Remove a bot. Its past threads are kept. Refused while it has work queued or running. |
| `tolkienai task assign --bot Wren "draft the post"` | Give a bot a task. Without `--bot` the chief picks by role match and says which bot and why. Add `--run` to work it in this terminal and print the chief's report. |
| `tolkienai task list` / `tolkienai task show <id>` | What is queued, running or waiting for yes/no (`--all`: everything); one task's progress and report. |
| `tolkienai task reassign <id> Ada` / `tolkienai task cancel <id>` | Move or cancel a task that has not started. |
| `tolkienai task run [<id>]` | Work queued tasks in this terminal (the running service does this on its own). |

In a chat with the chief — terminal, web or app — `ask Wren to draft the post`,
`@wren …`, `Wren: …` hand the work to that bot; `/task …` lets the chief pick. The
chief answers at once naming the bot, and reports the result in the same conversation
when it is done.

- **Statuses:** `queued` → `running` ⇄ `waiting-review` (something it asked for is
  waiting for yes/no) → `done` / `failed`. One task at a time per bot; at most two
  bots work at once (`crew.max_tasks_running`).
- **Approvals** are the one queue: `tolkienai approvals` names the bot and task that
  asked; `approve` / `deny` (or the page, or the app) decide.
- **A chat-only bot cannot run a command.** It is not offered the tool, and if it asks
  anyway the tool gate refuses, logs it, and the chief's report tells the owner what it
  wanted and how to allow it.
- **Cost:** `tolkienai usage` shows a bucket per bot. The chief's bucket is everything
  no bot spent.
- **Abliterated brains:** a bot preferring one needs the warning confirmed for every
  single task.

## Builds — the service commissions Claude Code to build itself (Slice B)

The chief is the agent; Claude Code (the owner's existing Claude subscription, on this
machine) is its builder. A build runs in a sealed staging copy of this repo, the chief
checks the result with scripts — never the builder's word — and **nothing reaches this
repo or the running service without approval**.

| Command | What it does |
|---|---|
| `tolkienai build <prompt-file> [--slice NAME]` | Commission a build. Refuses if this repo has uncommitted changes. Returns at once; the build runs in the background. |
| `tolkienai builds` | List builds with status and merge state. `--limit N` shows only the N most recent. |
| `tolkienai builds <id>` | One build: status, real PID, log tail, model, usage, checks, diff stat, report summary. `--diff` prints the full diff, `--json` the raw record. |
| `tolkienai builds approve <id>` / `deny <id>` | The merge gate. Yes = merge, commit, restart the service, roll back if it does not come back healthy. No, or no answer in 10 minutes = nothing happens. (`tolkienai approve <request-id>` does the same thing — one queue, several doors.) |
| `tolkienai builds request <id>` | Ask again after a request expired. |
| `tolkienai build <prompt-file> --slice NAME --resume <id>` | Continue a build that stopped on the Claude usage limit (or failed), in its kept staging copy. |
| `tolkienai builds discard <id>` | Remove a finished, unmerged build's staging copy now (otherwise kept 24 hours after a no). |
| `tolkienai builds usage` | Builder usage — kept apart from the brain token counter. A build the chief had to stop is still counted, from its session transcript. |
| `tolkienai build <prompt-file> --min-minutes N` | A build cannot outlive Claude Code's sign-in pass, so by default one only starts with at least 2 hours left on it. For a job known to be short, lower that floor for this one build (5 minutes or more). |

A build ends as `passed`, `failed` (the failing check is named), `limit` (Claude's
5-hour window ran out — not a failure, resume it after the reset) or `blocked` (it never
ran, or ran on the wrong model). Builder runs share the Claude 5-hour window with the
owner's own Claude Code sessions.

## The web face (Slice 3)

A page served by the same service: **chat**, the **token counter** (always on screen),
**approval buttons** for anything outside the approved command list, the **audit log**,
and brain / policy / device **status**. No build step, no libraries, nothing loaded from
another site.

| Command | What it does |
|---|---|
| `tolkienai pair --name "laptop browser"` | Print a one-time pairing code (10 minutes, one device). Open the page, type the code. Making the code is the approval — nothing pairs itself. |
| `tolkienai nodes` | List paired devices and when each was last seen. |
| `tolkienai unpair <id>` | Remove a device. Its token stops working at once. |

On the server itself the page is `http://127.0.0.1:8787/`. To reach it from another
device, expose it **on the tailnet only** — one of:

- `tailscale serve --bg 8787` on the server (HTTPS at `https://hermes.<tailnet>.ts.net`, the service keeps listening on loopback); or
- set `"service": {"bind": "<the server's 100.x tailnet address>"}` in `~/.tolkienai/config.json` and restart (plain HTTP inside the WireGuard tunnel).

Never Funnel, never a public port. Three checks hold that line whatever is configured:
the service refuses to *bind* to anything but loopback or a tailnet address, refuses to
*answer* a caller that is not this machine or a tailnet device, and refuses a Host name
that is not this machine, a tailnet address or `*.ts.net`.

What a paired device can and cannot do: a chat turn goes through the same agent core as
the terminal, so the STRICT allowlist, the approval queue (one yes = one exact action,
once; no answer in 10 minutes = no), the sandbox, the token counter and the audit log
are the very same ones. Approving from the page records *which device* said yes. A yes
to a build merge is recorded and the merge is handed to its own systemd unit (the
service cannot restart itself mid-merge); if that is not possible, nothing is recorded
and the merge is approved in a terminal. Only a hash of each device token is stored.

The phone and desktop apps use the same endpoints as the page: `docs/API-CONTRACT.md`
is the contract, as served.

## The Telegram door (Slice 1)

The service long-polls Telegram from the server. No webhook, no open port, nothing
public. The bot token lives only in `~/.tolkienai/secrets.env` as `TELEGRAM_BOT_TOKEN`.

**Pairing, once.** Send `/start` to the bot. It answers that a one-time code was written
to the service log on the server; read it there
(`grep telegram_pairing_code logs/tolkienai.log | tail -1`) and send it to the bot. The
Telegram user id is then saved as `telegram.owner_id` in `~/.tolkienai/config.json`, and
that account is the only one that ever gets an answer. Everyone else — other accounts,
groups, other people's button taps — gets silence and a `telegram_ignored` line in the
log.

| On Telegram | What it does |
|---|---|
| any message | One turn with the selected brain. The reply is edited in place as it streams; long replies are split at Telegram's 4096 limit. Same allowlist, approvals, sandbox, token counter and audit log as every other door. |
| `/brain` · `/brain chatgpt` | Show the brains with buttons, or switch. |
| `/usage` | The token counter: last turn, this conversation, each brain since reset and all time. |
| `/new` | Start a fresh conversation. |
| ✅ Approve / ❌ Deny | Every pending approval request — whichever door asked — arrives as a card naming the exact action. ✅ runs it once; ❌ or no tap in 10 minutes runs nothing. A build merge can be denied here but is approved in a terminal. |

| On the server | What it does |
|---|---|
| `tolkienai telegram` | Is the door on, is the token there, which account is paired. |
| `tolkienai telegram unpair` | Forget the paired account. The bot answers nobody until someone pairs again. |

## Where things live

| What | Where |
|---|---|
| Code | this repo (`tolkienai/`) |
| Default settings | `config.default.json` (overrides go in `~/.tolkienai/config.json`) |
| Secrets | `~/.tolkienai/secrets.env` (mode 600; never in the repo) |
| Token counter | `~/.tolkienai/state/usage.json` (plain JSON) |
| Conversations | `~/.tolkienai/state/sessions/` |
| ChatGPT sign-in | `~/.tolkienai/codex-home/` (owned by the Codex CLI; TolkienAI never reads the tokens) |
| Logs | `logs/tolkienai.log` (one JSON line per event; no message text, no secrets) |
| The agent's file folder (the jail) | `workspace/` in this repo — the only place it can read or write files |
| Command allowlist | `policy/allowlist.v1.json` (must match `docs/ALLOWLIST-APPROVED.md`, or nothing is allowlisted) |
| Approval queue | `~/.tolkienai/state/approvals.json` |
| Audit log | `~/.tolkienai/audit/audit.jsonl` (append-only JSON lines, mode 600) |
| Build jobs | `~/.tolkienai/state/builds/<id>.json` (one plain JSON file per build) |
| Builder usage | `~/.tolkienai/state/builder-usage.json` (separate from `usage.json`) |
| Paired devices | `~/.tolkienai/state/nodes.json` (hashes only — no usable token or code) |
| Bots | `~/.tolkienai/bots.json` (mode 600; never in the repo) |
| Crew tasks | `~/.tolkienai/state/tasks.json`; each task's conversation is a session named `crew-<bot>-<task>` |
| Staging copies | `.build/<id>/` in this repo (git-ignored; removed after a merge) |
| Build logs | `logs/<id>.json` (Claude Code's output), `logs/<id>.err`, `logs/<id>.verify.log` (the chief's own test runs) |

## Layout

    tolkienai/agent.py      the core: every door calls Agent.turn()
    tolkienai/brains/       Brain interface + gemini + chatgpt (Codex CLI)
    tolkienai/usage.py      the token counter
    tolkienai/safety.py     abliterated-brain warning gate + STRICT command policy
    tolkienai/tools/        the tool gate (__init__), file jail, command allowlist + sandboxed runner, web fetch
    tolkienai/approvals.py  the ask-first queue (CLI, web page and Telegram buttons all decide here)
    tolkienai/audit.py      the append-only audit log
    tolkienai/sessions.py   durable conversations
    tolkienai/builder/      the builder-driver: jobs, staging, jail, watcher, verifier, merge gate
    tolkienai/web/          the web face and the client API: routes, tailnet-only checks, the page
    tolkienai/telegram/     the Telegram door: Bot API over urllib, pairing, streaming replies, approval cards
    tolkienai/nodes.py      paired devices: one-time codes, tokens (hashed), capabilities
    tolkienai/crew/         the crew: bots (bots.py), tasks (tasks.py), the chief's routing and reports (chief.py), CLI
    tolkienai/service.py    the systemd service (loopback health/status only)
    tolkienai/cli.py        the `tolkienai` command
    systemd/                the user service unit
    tests/                  python3 -m unittest discover -s tests

No third-party Python packages: standard library only. See `docs/ATTRIBUTION.md`.

## What's in 0.6.0

Plugins and skills, nine features as plugins, slash commands on every door, and the
settings the apps use. Full API: `docs/API-CONTRACT.md` sections 11–24.

    tolkienai/plugins/      the plugin registry, the skill library, and one module per plugin:
                            importers, delegation, scheduler (+ tolkienai/cron.py), artifacts, projects,
                            discord, music, browser, mcp
    tolkienai/slash/        slash commands — one module per group (session, prompt, checkpoints, builder,
                            background, handoff, context, learning, ui)
    tolkienai/checkpoints.py  workspace checkpoints + state snapshots + restore_point() (Tech Support Mode)
    tolkienai/gateway.py    connection modes: local, remote, SSH (`tolkienai connect`)
    tolkienai/owner_settings.py  notifications, safety (only ever tighter), web
    skills/                 the skill library shipped with TolkienAI

| Command | What it does |
|---|---|
| `tolkienai test-chat` then `/commands` | Every slash command this door has (`/new`, `/history`, `/save md`, `/retry`, `/undo`, `/rewind`, `/queue`, `/steer`, `/aside`, `/rollback`, `/snapshot`, `/worktree`, `/bg`, `/agents`, `/handoff`, `/branch`, `/compress`, …). |
| `tolkienai backup export FILE` / `import FILE [--yes]` | Backup & Transfer: settings and state as one file (never secrets, sign-ins, the audit log or approvals). |
| `tolkienai connect local \| remote <address> \| ssh <user@host>` | Reach a backend; SSH is key-based only. |
| `tolkienai mcp-stdio` | MCP over stdio for desktop MCP clients (token in `TOLKIENAI_MCP_TOKEN`). |
| `tolkienai plugin list` / `enable ID` / `disable ID` | Plugins from the terminal. |
| `tolkienai plugin install-git <https URL> [--ref TAG]` | Install a code plugin from Git: shows the commit, every file's sha256 and every tool, installs (switched off) only when the owner types its id. `remove-git ID` takes it out. |
| `/journey` (`/learning`) | The memory log: every change made to the bots' memory, newest first. |

Every plugin is off until switched on (`POST /api/v1/plugins/<id>/enable` from a device
with the `approvals` capability). Keys go in `~/.tolkienai/secrets.env`:
`DISCORD_BOT_TOKEN`, `ELEVENLABS_API_KEY`; without one, that plugin says "not
configured" and does nothing.

Decided at the merge (0.6.0): **code plugins from Git are allowed** — tools only, and
each run goes through the tool gate (audit-logged, asked every time, sandboxed with no
network; files pinned to the commit and re-hashed before each run; see
`tolkienai/plugins/gitcode.py`). `tolkienai task assign` now consults Advanced
Delegation's routes, like tasks queued through the service. `/journey` shows the memory
log until the memory slice lands. Discord and ElevenLabs stay off; stealth browsing is a
later follow-up.
