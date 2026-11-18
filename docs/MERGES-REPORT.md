# Merges report — Nov 17, 2026 (server, Claude Code Opus 5.5)

**Result: Phase A1 (templates) merged, tested and live. Phase A2 (Hermes parity) stopped on a merge
conflict. Following the guardrail, nothing was resolved: the merge was aborted and main is clean. Phase A3
(CLI splash) was not started.** Nothing pushed, no sudo, no Dell, credit line untouched, no keys invented.

## Step 0 — baseline

| Repo | Branch at start | Tip | Tree |
|---|---|---|---|
| service `/home/errin/tolkienai` | `cli-splash` | `cc28bf5` (main was `ba7c505`) | clean |
| clients `/home/errin/tolkienai-clients` | `master` | `e2a9087` | untracked only: `.claude/`, `docs/reference/`, `slice-c-android-prompt.md` (left alone) |

All branches were present: service `slice-templates` (`2d374ae`), `hermes-parity` (`271d58e`), `cli-splash`
(`cc28bf5`). Clients `slice-templates` (`51c033d`) was in the locked worktree
`/home/errin/tolkienai-clients/.claude/worktrees/slice-templates`. The live service was v0.5.0, 381 tests.

## Phase A1 — templates: DONE

1. **Check 89 passed.** `docs/TEMPLATES-REPORT.md` says the service follows the clients'
   `docs/TEMPLATES-API-ASSUMED.md`, and I checked the code and live calls myself (below). Every card, detail,
   load and import shape matches. The `?from=bot` / `?from=team` export convention is implemented as written.
   Note: the prompt names the spec as clients `docs/SLICE-TEMPLATES-SPEC.md`. That file is on no clients
   branch. The spec the slice was built from is `/home/errin/templates-spec.md`.
2. **Merged** (`--no-ff`, no conflicts):
   - service: main `ba7c505` → **`988214d`** "Merge branch 'slice-templates'". The service checkout is now on
     `main` (it was on `cli-splash`).
   - clients: master `e2a9087` → **`81c7892`** "Merge branch 'slice-templates'".
3. **Clients wired to the live API.** The client pages already call the real endpoints. Mock data exists only
   in the unit tests (marked MOCK) and never in app sources, so no code change was needed. I checked the real
   JSON against the client parsers by running the merged service code in the clients' scratch rig
   (`tools/crew_rig.py`, port 28787, throwaway home, read-only copy of the tree; the live service and its
   data were not touched). All five endpoints passed: list (5 starters), detail (members + playbooks), load
   of a bot and of a team (409 on a repeat load), both `?from=` exports, an import round trip of those exports
   (a `.yaml` file skipped, not failed), and a 404 on an unknown id. Clients commit **`2fb49ac`** marks the
   shapes as confirmed: the doc header plus the comments in the Android, Windows and Apple sources (no logic
   change).
4. **Suite on the merged tree** (scratch clone `/home/errin/merge-scratch`, since deleted):
   **421 tests, OK** (381 + 40), as expected.
5. **Service restarted** (`systemctl --user restart tolkienai`): active, `/api/health` → `ok`, **version
   0.5.0**. The version does not change in A1; the 0.6.0 bump belongs to A2. Templates routes are live:
   `GET /api/v1/templates` answers 401 without a token, where it answered 404 before.

Still pending for templates (needs the Dell or a Mac, unchanged from the client report): building the
Windows WPF page, an on-device clickthrough, and building the Apple pages.

## Phase A2 — Hermes parity: STOPPED (merge conflict)

`git merge --no-ff hermes-parity` into main (`988214d`) gave:

    CONFLICT (content): Merge conflict in docs/API-CONTRACT.md

- **The conflict:** both branches add text at the same spot, right after section 10.10 ("private" message).
  main (from templates) adds **§10.11 Templates**. `hermes-parity` adds **§11–24** (plugins … settings).
  It is documentation only. `tolkienai/web/app.py` auto-merged without conflict.
- **Likely fix (not applied):** keep both blocks, §10.11 first and §11 after it. That looks like the whole
  fix, but it is still a resolution, and the guardrail says not to resolve conflicts. **Errin, please
  confirm** and the next run will do it.
- `git merge --abort` was run. main is back at `988214d` with a clean tree. The live service was checked
  afterwards: still active, 0.5.0, same process.
- So **none of the A2 decisions were applied yet**: the 0.6.0 bump with its pinning test
  (`tests/test_slice1.py:580`, `tolkienai/__init__.py:3`), the `/journey` memory-log view, code plugins from
  Git, and terminal `task assign` delegation. No suite run happened for A2. Note: `hermes-parity` has
  **never had a full Linux run** (its report: 568 expected, built and tested only on Windows with a shim).
  The next run should run the suite once on the pure merge before adding the decision work, so any failure
  is easy to place.

## Phase A3 — CLI splash: NOT STARTED

Not started, because the prompt says to work in order and stop at a conflict. A merge preview
(`git merge-tree`, which changes no files) shows:

- `main` + `cli-splash` today: **clean**.
- `hermes-parity` + `cli-splash`: **CONFLICT in `tolkienai/cli.py`**. Both edit `cmd_test_chat` (parity adds
  slash commands to the terminal chat) and `main()` (parity adds `backup`, `connect`, `mcp-stdio`; splash
  adds the banner for a bare `tolkienai`). This is a real code conflict, not just docs. **Once parity has
  merged, A3 will stop here too** unless Errin either OKs resolving it or picks an order: merging splash
  before parity moves the same conflict into the parity merge.

## Decisions applied

- Templates merge: applied (A1).
- Discord and ElevenLabs stay off and unconfigured, and stealth browsing was not built. No action needed:
  nothing from parity is merged yet.
- Version 0.6.0, `/journey` memory log, code plugins from Git, terminal delegation: **not applied**. They
  belong to A2, which stopped.

## What remains, and why

1. **Errin:** OK the `docs/API-CONTRACT.md` resolution (keep both: §10.11 Templates, then §11–24), and say
   how to handle the `tolkienai/cli.py` conflict (resolve it in that run, or merge splash first).
2. Then rerun A2: merge → a pure-merge Linux suite (expect 421 + 187 = 608, since the 568 count did not
   include templates) → the four decisions with their tests → the suite again → restart → health shows 0.6.0.
3. Then A3: merge `cli-splash` (conflict in `cli.py` expected), run the full suite again (splash adds
   tests), and check that the banner and footer render.
4. After that (Muse, unchanged): the Dell fetch of clients master (now `2fb49ac`), and the exe/APK rebuilds.

## State left behind

- service: `main` @ `988214d` (+ this report, committed on top), tree clean, service active on 0.5.0
  with templates live. Branches `hermes-parity` and `cli-splash` unchanged.
- clients: `master` @ `2fb49ac`; the `slice-templates` worktree is still there (locked), and the untracked
  files are still in place.
- `/home/errin/merge-scratch`, the rig's throwaway home and the temporary tree copy and check script in
  `/tmp` are all deleted.

---

# Merges RERUN — Nov 17, 2026, evening (server, Claude Code Opus 5.5)

**Result: both remaining branches are merged into `main`, and the service is live on 0.6.0.** Parity
merged, then Errin's decisions were applied, then splash merged. Only the two approved conflicts came
up, and each was resolved as approved. Every suite ran in a scratch clone (`/home/errin/merge-scratch`,
deleted after each run) and was all green. Nothing was pushed, the Dell was not touched, no sudo was
used, the credit line was not changed, and no key or token was invented or asked for.

## Step 0 — baseline

`main` @ `cf64c83`, clean. `hermes-parity` @ `271d58e` and `cli-splash` @ `cc28bf5` were both present, and
both branch off `ba7c505`. Service active, health 0.5.0.

## Phase A2 — Hermes parity: DONE

| Step | Result |
|---|---|
| Merge `hermes-parity` | `c1cf922`. The only conflict was `docs/API-CONTRACT.md`, as expected. |
| Pure-merge suite (before the decisions) | **608 tests, all green** (421 + 187, as predicted). Nothing was skipped. |
| Decisions + their tests | `8828caf` |
| Suite after the decisions | **645 tests, all green** (608 − 2 old `/journey` stub tests + 39 new) |
| Restart + health | `systemctl --user restart tolkienai` → active, `/api/health` → **`"version": "0.6.0"`**, no errors in the journal |

**Conflict resolution 1, `docs/API-CONTRACT.md`:** both sides appended new sections after §10.10. Both
blocks are kept verbatim, in this order: §10.11 Templates (main), then §11–§24 (parity), separated by one
blank line. Nothing was renumbered or rewritten, and nothing from either side was removed (checked
against both parents).

### Decisions applied (Merges & Parity Decisions, Nov 17 16:04)

- **Version 0.6.0:** `tolkienai/__init__.py` line 3, plus the pin in `tests/test_slice1.py` line 580. The
  README now says 0.6.0 (the credit line is untouched). Two `"0.5.0"` strings remain in
  `tests/test_parity_gateway.py`. They are fake answers from a remote server, so they were left alone.
- **`/journey` shows the memory log** (`tolkienai/slash/learning.py`). No new log was needed: the
  bot-settings slice already records every memory change in `~/.tolkienai/bots/<id>/memory/changes.json`,
  with before/after copies in `memory/history/`. This happens whenever the owner changes memory through
  the API, the app, the terminal or an import.
  - `/journey [list [N]]` shows every bot's changes (the chief included), newest first: 20 by default,
    at most 100.
  - `/journey bot <id> [N]` shows one bot's changes; `/journey show <change id>` shows the full diff.
  - Each line includes undo markers.
  - It is read-only (a test checks that nothing is written).
  - `edit` and `delete` are kept for learned entries (Slice 4), and explain how to change or undo memory
    today.
  - The `/learning` and `/memory-graph` aliases work the same way. Documented in API-CONTRACT §21.
  - Tests: `tests/test_parity_learning.py` (8).
- **Code plugins from Git: allowed** (`tolkienai/plugins/gitcode.py`; its docstring holds the full
  security model; API-CONTRACT §11.3). Tests: `tests/test_git_plugins.py` (26, including real runs in the
  sandbox).
  - **Owner only, explicit confirm.** There are two ways in:
    - From the terminal: `tolkienai plugin install-git <https URL> [--ref]`. It shows the commit, every
      file with its sha256, and every tool with its program line. It installs only when the owner types
      the plugin's id, and refuses when no person is at the terminal.
    - Over the API, from devices with the `approvals` capability: `POST /api/v1/plugins/git/preview`,
      then `/install` with `"confirm": true` and the previewed commit. If the repository has moved since
      the preview, the install is refused (409).
    - Every plugin installs **switched off**. Install, enable and remove are all audit-logged.
  - **Narrow by design.** A Git plugin can add *tools* only: no routes, slash commands, loops or imports.
    The service never imports or runs its code by itself.
  - **Install-time checks.** https only, no credentials in the URL. git runs with no system or user
    config (so no credential helpers, hooks, filters or LFS), with https as the only protocol, depth 1, no
    submodules, redirects off, and the URL placed after `--`. The repository is refused if it has
    symlinks, control or direction characters, more than 300 files, or more than 5 MB. `.git` is dropped,
    and the commit and file hashes are recorded.
  - **Same ToolGate as everything else.** A tool runs only when the chief asks for it, through
    `ToolGate.execute`:
    1. The call is audit-logged.
    2. The owner's switches, the argument check and the bot tool narrowing apply. A crew bot can never
       hold a plugin tool.
    3. It is refused while command execution is off.
    4. The files are re-hashed against the pins.
    5. **The owner is asked every time.** The card shows the plugin, the commit, the program line, every
       argument in full, and the arguments' sha256. Text arguments only, and at most 2,000 characters;
       longer is refused.
    6. The tool runs once, from a freshly copied and re-checked copy of the code, in the command sandbox:
       no network; `~/.tolkienai`, `~/.ssh`, `~/.gnupg` and `~/.hermes` hidden; 30 s limit.
    7. The result is audit-logged and marked as untrusted.
  - The code lives in `~/.local/share/tolkienai/code-plugins/<id>/`, outside `~/.tolkienai`, because the
    sandbox hides that folder from every command. The record is `~/.tolkienai/code-plugins.json`.
    Backups never carry either one.
  - Local plugins stay data-only.
  - **Independent review.** A separate reviewer agent, given the code but not my reasoning, found no way
    for a repository to run code at clone, preview or install time, and no way to bypass the gate or the
    bot limits. It did confirm these defects, all now fixed with regression tests:
    1. The approval card cut the arguments at 600 characters. The card now shows them in full plus their
       sha256, and arguments that are too long are refused.
    2. Escape codes from the manifest could forge the preview and the approval cards. They are now
       refused, and the terminal output is cleaned as well.
    3. A leftover on/off entry could make a fresh install start switched on. It is now forced off, and a
       removal clears the entry.
    4. Files were hashed and then read again at run time. Tools now run from a verified private copy.
    5. A failed audit write left a stale record. It is now cleaned up.
    6. The service did not see installs and removals made from the terminal until a restart. It now
       re-reads the record when it changes.
    7. Old staging folders were never cleaned up. They are now swept.
    8. A record using a built-in plugin's id would load. It is now skipped.
- **Terminal delegation: yes.** `tolkienai task assign` consults Advanced Delegation's routes
  (`crew/commands.py`: `crew_for` → `wire_delegation` → the same plugin, `delegation.json` and on/off
  switch as the service). It reads them fresh for every task, and while the plugin is off nothing changes.
  If a planner is already installed (the service's WebApp), it is kept. Tests:
  `tests/test_terminal_delegation.py` (5).
- **Discord and ElevenLabs:** left off and unconfigured. No keys were asked for. **Stealth browsing:** not
  built.

## Phase A3 — CLI splash: DONE

| Step | Result |
|---|---|
| Merge `cli-splash` | `59521c0`. The only conflict was `tolkienai/cli.py`, as expected. |
| Suite | **662 tests, all green** (645 + 17 splash) |
| Splash check | Real `tolkienai` under a pseudo-terminal: banner, box (Version **0.6.0**, 4 paired devices) and footer `5 tools · 3 of 4 doors live · type /help, or run tolkienai --help` all shown. Interactive `test-chat` shows the banner and the combined help line. A piped `tolkienai` shows no banner. |

**Conflict resolution 2, `tolkienai/cli.py`.** Both sides' intent is kept.

- In `cmd_test_chat`:
  - The splash banner (interactive only) comes first, then parity's workspace-checkpoint watcher.
  - The help text is splash's `CHAT_HELP`, now ending in parity's "/commands for the rest".
  - Parity's slash-command dispatch and `/queue` loop run first. After them come splash's `/help`, then
    `/brains`, `/usage` and `/brain`.
  - An unknown command prints `CHAT_HELP`.
- `main()` merged without conflict: splash's `--quiet` and bare-command banner, plus parity's `backup`,
  `connect`, `mcp-stdio` and the new `plugin` command.

**One suite failure along the way, and how it was fixed. Please check this call.** The first A3 suite run
had 1 error: `test_splash…test_interactive_test_chat_shows_it_but_scripted_chat_does_not`.

- **Cause:** the cli.py clash itself. Splash's test drives `cmd_test_chat` with a bare `Mock()` agent.
  Parity's checkpoint watcher, now in the same function, needs `agent.tools.before_listeners` to be a
  real list, as it is on the real agent's ToolGate.
- **Fix:** I treated this as part of the approved in-run resolution. The test's stand-in agent now gets
  real listener lists. No assertion and no product code changed. The suite then ran 662/662 green, and
  the real CLI check above confirms the behaviour.

## What remains, and why

1. **Muse (unchanged follow-up):** the Dell fetch of clients master and the exe/APK rebuilds. Not part of
   this run, and the Dell was not contacted.
2. **Client half of parity** (plugins page, jobs, artifacts, settings pages, etc.). The API is in
   API-CONTRACT §11–24. That now includes §11.3 for Git plugins, so the apps can add an install/preview
   screen.
3. **Sandbox hardening:** a follow-up the review raised, shared with approved commands, so it was not
   changed here. The sandbox is not a filesystem jail (an approved run can read other sign-ins such as
   `~/.config/gh` or `~/.git-credentials`, and can write the service's own source). It also has no PID
   namespace (a process that detaches itself can outlive the 30 s limit). Possible fixes: hide more
   folders, mount the repo and code folders read-only, add `CLONE_NEWPID`. Every plugin-tool run asks the
   owner, and the card says this plainly.
4. **Git clone limits:** size is checked after the clone finishes, within the 120 s limit, rather than
   during it. A size watch is a small follow-up.
5. **Still open by decision:** Discord (needs a bot token and owner id), ElevenLabs (needs a key), stealth
   browsing (later), the Slack and Teams doors, and the learning timeline proper (Slice 4).

## State left behind

- Service repo: `main` @ `59521c0` (+ this report, committed on top), tree clean. The `hermes-parity` and
  `cli-splash` branches are kept as they were.
- `tolkienai.service` active on **0.6.0**. It was restarted once, after A2. A3 is CLI-only, so no restart
  was needed (nothing in the service changed).
- `/home/errin/merge-scratch` and the temporary scratch branch are deleted. Suite logs are in `/tmp`
  (`suite-a2-pure.log`, `suite-a2-decisions.log`, `suite-a3.log`).
