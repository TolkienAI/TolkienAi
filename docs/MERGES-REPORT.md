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
