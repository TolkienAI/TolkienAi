# TolkienAI

A lean personal agent. Dreamed by Tolkien · Coded by Muse. The plan is `SPEC.md`.

**Slice 0:** the service runs, two brains sit behind one interface, and the token counter is on.
**Slice 2 (this build):** hands — files, commands and web fetch, each on a leash, with ask-first approvals and an audit log. (Slice 1, the Telegram door, is not built yet.)

## Everyday commands (on the server)

| Command | What it does |
|---|---|
| `tolkienai test-chat` | Chat from the terminal. `--brain gemini` or `--brain chatgpt`; inside the chat, `/brain <name>` switches. |
| `tolkienai test-chat -b gemini -m "What is 2+2?"` | One question, one answer, then the token counter. |
| `tolkienai brains` | Is each brain ready, and if not, what to do. |
| `tolkienai login chatgpt` | One-time "Sign in with ChatGPT" (runs OpenAI's own Codex CLI sign-in). |
| `tolkienai usage` | The token counter. `tolkienai usage-reset` is the manual reset. |
| `tolkienai status` | Is the service healthy. |
| `tolkienai approvals` | What is waiting for your yes/no. `--all` shows past ones too. |
| `tolkienai approve <id>` / `tolkienai deny <id>` | Your decision. Yes runs that exact action once; no answer in 10 minutes counts as no. |
| `tolkienai audit` | Every tool call, request, decision and result. `--verify` checks nothing was edited. |
| `tolkienai allowlist` | The exact command forms that run without asking. |
| `systemctl --user restart tolkienai` | Restart the service. |

## Builds — TolkienAI commissions Claude to build itself (Slice B)

TolkienAI is the chief; Claude Code (your existing Claude subscription, on this machine) is its builder. A build runs in a sealed staging copy of this repo, the chief checks the result with scripts — never the builder's word — and **nothing reaches this repo or the running service without your yes**.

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
| `tolkienai build <prompt-file> --min-minutes N` | A build cannot outlive Claude Code's sign-in pass, so by default one only starts with at least 2 hours left on it. For a job you know is short, lower that floor for this one build (5 minutes or more). |

A build ends as `passed`, `failed` (the failing check is named), `limit` (Claude's 5-hour window ran out — not a failure, resume it after the reset) or `blocked` (it never ran, or ran on the wrong model). Builder runs share your Claude 5-hour window with your own Claude Code sessions.

## Where things live

| What | Where |
|---|---|
| Code | this repo (`tolkienai/`) |
| Default settings | `config.default.json` (your overrides go in `~/.tolkienai/config.json`) |
| Secrets | `~/.tolkienai/secrets.env` (mode 600; never in the repo) |
| Token counter | `~/.tolkienai/state/usage.json` (plain JSON, open it any time) |
| Conversations | `~/.tolkienai/state/sessions/` |
| ChatGPT sign-in | `~/.tolkienai/codex-home/` (owned by the Codex CLI; TolkienAI never reads the tokens) |
| Logs | `logs/tolkienai.log` (one JSON line per event; no message text, no secrets) |
| The agent's file folder (the jail) | `workspace/` in this repo — the only place it can read or write files |
| Command allowlist | `policy/allowlist.v1.json` (must match `docs/ALLOWLIST-APPROVED.md`, or nothing is allowlisted) |
| Approval queue | `~/.tolkienai/state/approvals.json` |
| Audit log | `~/.tolkienai/audit/audit.jsonl` (append-only JSON lines, mode 600) |
| Build jobs | `~/.tolkienai/state/builds/<id>.json` (one plain JSON file per build) |
| Builder usage | `~/.tolkienai/state/builder-usage.json` (separate from `usage.json`) |
| Staging copies | `.build/<id>/` in this repo (git-ignored; removed after a merge) |
| Build logs | `logs/<id>.json` (Claude Code's output), `logs/<id>.err`, `logs/<id>.verify.log` (the chief's own test runs) |

## Layout

    tolkienai/agent.py      the core: every door calls Agent.turn()
    tolkienai/brains/       Brain interface + gemini + chatgpt (Codex CLI)
    tolkienai/usage.py      the token counter
    tolkienai/safety.py     abliterated-brain warning gate + STRICT command policy
    tolkienai/tools/        the tool gate (__init__), file jail, command allowlist + sandboxed runner, web fetch
    tolkienai/approvals.py  the ask-first queue (CLI today; Telegram and web plug in later)
    tolkienai/audit.py      the append-only audit log
    tolkienai/sessions.py   durable conversations
    tolkienai/builder/      the builder-driver: jobs, staging, jail, watcher, verifier, merge gate
    tolkienai/service.py    the systemd service (loopback health/status only)
    tolkienai/cli.py        the `tolkienai` command
    systemd/                the user service unit
    tests/                  python3 -m unittest discover -s tests

No third-party Python packages: standard library only. See `docs/ATTRIBUTION.md`.
