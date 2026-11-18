# Hermes parity — build report

**November 17, 2026 · Claude Code (Opus 5.5) on the Dell · branch `hermes-parity`, 21 feature commits, 1 commit of review fixes and
this report, on top of `ba7c505`.** Every phase in the spec is built: Phase 1, all nine Phase 2 features, and Phase 3 items
10–21. Nothing was pushed, no service was restarted, the clients repo was not touched, the credit line was not
changed, and no key, token or credential was invented or asked for.

## Read first: where the branch is

**`C:\Users\tolki\tolkienai` could not be written to from this session.** The whole folder, `.git` included,
is owned by `BUILTIN\Administrators`, and this account has read-only access to it. `git checkout -b` failed with
"Permission denied", and so did writing any file. The session was not elevated, and I did not try to take
ownership or get around the permissions. `.git\refs\heads\main` was last written today at 10:42, probably by
something that ran elevated.

So the branch was built in a **local clone**: `C:\Users\tolki\tolkienai-hermes-parity`, made from
`C:\Users\tolki\tolkienai` at the same HEAD (`ba7c505`), with its remote removed so nothing can be pushed from
it. The work is identical to building in place. To bring it home, once the permissions are fixed (or from an
elevated shell):

    git -C C:\Users\tolki\tolkienai fetch C:\Users\tolki\tolkienai-hermes-parity hermes-parity:hermes-parity

or straight to the server, as planned:

    git -C C:\Users\tolki\tolkienai-hermes-parity bundle create hermes-parity.bundle ba7c505..hermes-parity

## Baseline

- **Base HEAD:** `ba7c505ecb951bf67c8af6791d0158c681678485` ("Revert 0.0.0.0 bind - service rejects
  non-loopback bind"). The clone's `main` matched the original's; the original had 10 untracked launcher files
  (not part of the repo, not copied).
- **Test count at base: 381**, the same as the live server's count, so this clone is not behind.

## Tests

**The suite could not run on Linux from here, so a full Linux run is required before merging.** The service is
Linux-only (`fcntl`, kernel namespaces, file modes). This Dell has no WSL. The SSH bridge the earlier Dell burn
used answered "Host key verification failed". I did not override host-key checking.

Everything was therefore run on Windows (Python 3.15), with a **test-only shim kept outside the repo** (in
`C:\Users\tolki\hermes-parity-wintest\`): a no-op `fcntl.flock`, and `os.O_CLOEXEC`/`O_NOFOLLOW` = 0. Each test
ran in its own process with a 90-second limit, and anything that failed once was retried alone.

| | Tests | Pass on Windows | Fail on Windows | Time out |
|---|---|---|---|---|
| Baseline `ba7c505` | 381 | 284 | 95 | 2 |
| `hermes-parity` | **568** (381 + 187 new) | 472 | 94 | 2 |

- **No regressions:** every test that passed at the baseline still passes. The failures are the baseline's own
  Linux-only tests (the command sandbox, the builder jail, file modes, `dir_fd`, `pass_fds`).
- **All 187 new tests pass on Windows.** Two of them (a real `write_file` turn, and a symlink escape) are marked
  Linux-only and skip here; they will run on the server.
- **Pre-existing flaky tests on this machine** (they also fail on the untouched baseline, checked in a scratch
  worktree: 4 of 6 runs): `test_crew.BotAtWorkTests.test_a_denied_approval_runs_nothing_and_the_task_shows_waiting_review_meanwhile`
  and `test_crew_acceptance.CrewAcceptance.test_6_the_bots_and_review_endpoints`. Two approval-timing tests
  (`test_crew.CrewCliTests…decided_with_the_usual_commands`, `test_slice3.Approvals…a_no_runs_nothing`) failed
  only under heavy parallel load and passed alone.

**Before merge, on the server:** `python3 -m unittest discover -s tests` in a scratch copy — expect 568.

## Independent review (and the fixes)

After the build, a separate reviewer (a fresh agent, given the code and the rules but not my reasoning) read the
whole diff for security and correctness. It found **six real defects and three minor ones, all fixed in commit
`330d573`**, each with a regression test in `tests/test_parity_review_fixes.py`. Each test was checked to fail
without its fix.

| Severity | What was wrong | Fix |
|---|---|---|
| medium-high | A `/compress` summary (written by the brain, possibly from a fetched page) counted as the owner's words, so a URL planted in it would open without asking. | Summaries never count as owner text. |
| medium-high | Backup import: `state/./approvals.json`-style names slipped past the exclusions, and paired devices (`state/nodes.json`) travelled, so a restore could bring back old approvals or a revoked device. | Only canonical member names; devices and door state never travel. |
| medium | Scheduled jobs: a stale "yes" could activate a job whose prompt had just changed. | An answer only settles the request the job waits on now. |
| medium | Browser: the approval card cut the submission at 2,000 characters, so later fields went unseen. | A submission too long to show whole is refused. |
| low-medium | Browser: a 307/308 after an approved POST would resend the data to another site. | Refused. |
| low-medium | An act job ignored the bot's device Access settings. | Checked at creation and at run time. |
| low | The Settings web switch did not cover the browser; a handoff note could be dropped before the owner's chat was known; "run now" could race the loop. | Fixed. |

Areas it checked and found sound: MCP (no approval path; every tool re-checks the caller's capabilities), slash
command capabilities, settings only ever tightening, artifact/music path handling, Discord guest isolation,
secret handling, and bot tool narrowing.

## What landed

Each feature is one commit with its own test file. Every Phase 2 feature is a plugin, **off until switched on**.

| # | Feature | Commit | Tests | Notes |
|---|---|---|---|---|
| P1 | Plugin registry + skill library | `59d9ee5` | `test_plugins` (16) | Built-in code plugins plus **data-only** local plugins (`~/.tolkienai/plugins/<id>/plugin.json`; a manifest naming code is refused). Skill library: owner > local plugins > repo `skills/` (3 starter skills, written for TolkienAI). A test fails if any plugin route is missing from the API contract. |
| 2.1 | Agent Importers | `5a65ba4` | `test_parity_importers` (8) | Prompt → paste/upload reply → preview → confirm. Tools never carry over (imported bots start chat-only); secrets in a reply are flagged. |
| 2.2 | Advanced Delegation | `2a72cb8` | `test_parity_delegation` (12) | Word-match stays the default. Model routes (fast/deep/local → a brain) and profile routes (instructions + tools that only narrow). No abliterated routes; a route whose brain is gone stays on the bot's own brain and says so. |
| 2.3 | Scheduled jobs | `c0cf88c` | `test_parity_jobs` (11) | Stdlib cron. `chat` jobs run on a tool-less `jobs` door with no approval; `act` jobs need the owner's yes in the normal queue (consumed once; changing the prompt or schedule needs a new yes) and run as crew tasks through the tool gate. Faster than every 5 minutes is refused. |
| 2.4 | Artifacts | `99aeaf3` | `test_parity_artifacts` (9) | Every `write_file`, recorded with session/turn/door/brain/bot/task. Fetched from the jail only, as an attachment, never as a page; "forget" removes the record, never the file. |
| 2.5 | Projects | `b96c20a` | `test_parity_projects` (5) | Sessions, crew threads, tasks, jobs and artifacts grouped by project; one project per item. |
| 2.6 | Discord door | `5ad4e58` | `test_parity_discord` (13) | REST polling (no websocket, no webhook, no port). Owner DM = private door; everyone else is on a **public** guest door (no owner data, no tools, ≤ 30 turns/hour). **Slack and Teams not built** (follow-ups). |
| 2.7 | ElevenLabs Music | `2ad05ab` | `test_parity_music` (4) | Key-gated: "not configured" without `ELEVENLABS_API_KEY`, never an error. Owner action only; daily cap; MP3 into `workspace/music/` + an artifact. |
| 2.8 | Browser | `ed7a6b2` | `test_parity_browser` (9) | Text browser tool for the chief: open/read/click/fill/submit/back. Opens follow web_fetch's rule; **every submit asks the owner** with every field shown; password/file forms refused. **No stealth** (Camofox is a follow-up). |
| 2.9 | MCP server | `e2ff185` | `test_parity_mcp` (8) | `POST /api/v1/mcp`, JSON-RPC; each tool calls the API as the caller, so the same auth applies. **No approval tool, by design.** `tolkienai mcp-stdio` for desktop clients. |
| 3.10 + 3.18 | Session commands, `/redraw` | `4e31aa9` | `test_parity_session_cmds` (17) | `/new /reset /clear /history /save /retry /title /undo /rewind`, on the terminal, the apps (`/api/v1/slash`), Telegram and the Discord owner DM. The session store gained titles, list, truncate (dropped messages kept in the file), fork and export (json/md/html, redact). |
| 3.11 | Prompt commands | `3652836` | `test_parity_prompt_cmds` (10) | `/prompt` `/compose` ($EDITOR), `/queue` `/q`, `/steer` (delivered after the next tool call), `/btw` (a no-tools side answer; the conversation is unchanged). |
| 3.12 | Checkpoints | `e55c8a1` | `test_parity_checkpoints` (11) | `/rollback` (auto checkpoint before each turn's first write; hand edits kept unless `--all`; nothing deleted) and `/snapshot` `/snap`. **`restore_point()` is the shared "restore point first" for Tech Support Mode.** |
| 3.13 | `/worktree` | `85e2e93` | `test_parity_worktree` (4) | **Isolated clones, not `git worktree`** (see Decisions). |
| 3.14 | Background | `a2fad97` | `test_parity_background` (4) | `/bg` (at most 3), `/stop` (releases waiting approvals), `/agents` `/tasks`. |
| 3.15 | Handoff / branch | `e219161` | `test_parity_handoff` (6) | `/handoff telegram|discord`, `/branch` `/fork` (`--here`), through a handoff inbox the doors pick up. |
| 3.16 | Compress | `8763dc0` | `test_parity_compress` (6) | `/compress` `/compact` (`here N`, `focus`, `--preview`/`--dry-run`); the summary is written in private mode; originals are kept in the file. |
| 3.17 | Learning timeline | `0d5c7dc` | `test_parity_learning` (2) | **A stub**, as the spec says: memory (Slice 4) is not built. |
| 3.19 | Connection modes | `b5ae81a` | `test_parity_gateway` (7) | `GET /api/v1/gateway`; `tolkienai connect local|remote|ssh` (key-only SSH, known hosts only). LAN/relay listed as planned; **no cloud mode**. |
| 3.20 | Backup & Transfer | `e598194` | `test_parity_backup` (4) | Export/upload/import a zip of settings + state; never without `confirm`, and a snapshot of now is taken first. |
| 3.21 | Settings APIs | `ec49b88` | `test_parity_settings` (10) | Notifications/sounds; **safety only ever tighter**; workspace read-only; web fetch on/off; sessions list/close. |
| — | Review fixes + README | `330d573` | `test_parity_review_fixes` (11) | See "Independent review" above. |

## Changes to the core (each small, each tested)

- `agent.py`: the owner's standing context (soul, memory, skills) joins **private doors only**, so a public
  door never carries owner data. Also `no_tools=` (for `/btw`) and `steer()`/`take_steer()` (for `/steer`).
- `tools/__init__.py` (`ToolGate`): `listeners` and `before_listeners` (told after/before a tool call; they
  can never change it), `register()` (the one way a plugin adds a tool, through the same gate), and
  `switched_off` (the owner's off switch; it only narrows).
- `tools/commands.py` (`Allowlist`): `switched_off` — a form switched off asks first.
- `crew/chief.py`, `crew/tasks.py`: the delegation hook, and a task's `delegation` record.
- `sessions.py`: list/get/title/truncate/fork/compress; `new_session_id()`.
- `config.default.json` + `config.py`: doors `jobs` (no tools), `discord` (private, no tools) and
  `discord_guest` (public, no tools); a `discord` section, validated (guest limit ≤ 30, chat-only doors).
- `telegram/bot.py`: the session commands, the session switch, and handoff pickup.
- `web/app.py`: the plugin router, delegation hook, checkpoint watcher, owner settings at startup, and
  `queued` in chat answers.
- `cli.py`: slash commands in `test-chat`; `backup`, `connect`, `mcp-stdio`.

## Decisions made during the build (please check)

1. **`/worktree` makes clones, not git worktrees.** The spec says the builder-driver already uses worktrees.
   It does not: `builder/staging.py` uses standalone `git clone --no-hardlinks` on purpose, because a worktree
   shares the live repo's `.git` and a builder could move live branches. `/worktree` uses the same clone code.
2. **Discord, owner in a server channel = guest shape.** Everyone in a channel reads the answer, so the
   owner's memory and history are only used in their DM.
3. **Discord transport is REST polling** (no gateway websocket), like Telegram's long-polling: no open port, no
   dependency. It answers channel messages only when they mention or reply to the bot.
4. **MCP never exposes approvals**, so an outside AI holding a token can never approve its own request.
5. **Music is the owner's action, not an agent tool** (it spends the owner's credits). The request shape
   (`POST https://api.elevenlabs.io/v1/music`, `music_length_ms`, `model_id: music_v1`) should be checked
   against ElevenLabs' docs when the key is installed.
6. **The browser is text-only** (stdlib; no JavaScript engine is assumed on the server).
7. **Snapshots/backups never carry** `secrets.env`, sign-ins, the audit log, pending approvals, build jobs,
   paired devices or the doors' own state.
8. **Service version left at 0.5.0** (a test pins it). Recommend bumping to 0.6.0 when merging, since the
   apps check `version` before using new endpoints.
9. **Delegation applies to tasks queued through the service** (API, chat, routines, jobs). `tolkienai task
   assign` in a terminal does not consult it yet.

## Remaining — not built, and why

- **Slack and Teams doors**: follow-ups, as the spec says. **Matrix** is not planned.
- **Camofox-style stealth browsing**: a separate owner decision; not built.
- **Client half** (the follow-up burn): the plugins page, scheduled-jobs page, artifacts/projects views,
  settings pages, the Accent Picker, Appearance, keyboard shortcuts, Voice UI and playing sounds. The API for
  each is in `docs/API-CONTRACT.md` (summary below).
- **Learning timeline**: needs Slice 4 (memory); `/journey` is a stub until then.
- **Tech Support Mode's fix half**: not built. The shared `checkpoints.restore_point()` is ready for it.
- **LAN-direct and the relay**: the direct-connect slice; the gateway lists them as planned.
- **Installing code plugins from Git**: not built. Local plugins are data-only (skills) by design, since
  loading code from outside would run it.
- **Out of scope by the spec**: cloud, credits, billing, plans; the Models page (providers slice); templates,
  team bots, the CLI splash.

## API contract for the client burn

All in `docs/API-CONTRACT.md`, **sections 11–24**. Every route needs a paired device's token and the
capability shown. Errors keep the `{"ok": false, "error", "code"}` shape. A switched-off plugin's routes
answer `409 conflict`.

| Area | Routes | Section |
|---|---|---|
| Plugins / skills | `GET /api/v1/plugins`, `GET /api/v1/plugins/{id}`, `POST …/{id}/enable` · `/disable`; `GET /api/v1/skills`, `GET /api/v1/skills/{name}`, `POST …/{name}/install` | 11 |
| Agent Importers | `GET /api/v1/import/prompt`, `POST /api/v1/import/preview`, `POST /api/v1/import` | 12 |
| Delegation | `GET` · `PUT /api/v1/delegation`, `POST /api/v1/delegation/preview` | 13 |
| Scheduled jobs | `GET` · `POST /api/v1/jobs`, `GET` · `PUT` · `DELETE /api/v1/jobs/{id}`, `POST …/{id}/enable` · `/disable` · `/ask-again` · `/run` | 14 |
| Artifacts | `GET /api/v1/artifacts`, `GET /api/v1/artifacts/{id}`, `GET …/{id}/content`, `DELETE …/{id}` | 15 |
| Projects | `GET` · `POST /api/v1/projects`, `GET` · `PUT` · `DELETE /api/v1/projects/{id}`, `POST …/{id}/items`, `POST …/{id}/items/remove` | 16 |
| Discord door | `GET /api/v1/doors/discord` | 17 |
| Music | `GET` · `POST /api/v1/music` | 18 |
| Browser | (an agent tool; shows in `GET /api/status` → `tools`) | 19 |
| MCP | `POST /api/v1/mcp` | 20 |
| Slash commands | `GET /api/v1/slash` (the palette), `POST /api/v1/slash` (run one; effects for the app) | 21 |
| Gateways | `GET /api/v1/gateway` | 22 |
| Backup & Transfer | `GET /api/v1/backup`, `POST /api/v1/backup/export` · `/upload` · `/import` | 23 |
| Settings / sessions | `GET /api/v1/settings`; `GET` · `PUT /api/v1/settings/notifications` · `/safety` · `/web`; `GET /api/v1/settings/workspace`; `GET /api/v1/sessions`, `POST /api/v1/sessions/{id}/close` | 24 |

## For the owner to decide

1. **Fix the permissions on `C:\Users\tolki\tolkienai`**, then bring the branch home (commands above), or
   bundle it straight from the clone.
2. **Run the whole suite on Linux** before merging (expect 568).
3. **Discord**: create the bot, put `DISCORD_BOT_TOKEN` in `secrets.env`, and set `discord.owner_id`, the
   server and channel allowlists, and any guests in `~/.tolkienai/config.json`. Then switch the plugin on.
4. **ElevenLabs**: whether to add `ELEVENLABS_API_KEY`, and the daily cap (`music.max_per_day`, default 10).
5. **`/journey` before Slice 4**: keep the stub, or show the owner-written memory change log meanwhile?
6. **Code plugins from Git**: allow at all (a security question), or keep plugins data-only?
7. **Stealth browsing (Camofox-style)**: yes or no; not built.
8. **Version**: bump to 0.6.0 at merge?
9. **Delegation in the terminal**: should `tolkienai task assign` consult routes too?

## Where things are

- Report: `docs/HERMES-PARITY-REPORT.md` in the branch, and a copy in
  `C:\Users\tolki\OneDrive\Desktop\hermes-parity\HERMES-PARITY-REPORT.md`.
- Branch: `hermes-parity` in `C:\Users\tolki\tolkienai-hermes-parity`.
- Windows test helpers (not part of the repo): `C:\Users\tolki\hermes-parity-wintest\` (the shim, the per-test
  runner, and every run's results, `baseline-pertest.txt` through `p321.txt`).
