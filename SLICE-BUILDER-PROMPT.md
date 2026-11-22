# Slice B — Builder-Driver: TolkienAI commissions Claude Code to build itself
### Spec for the Fable build session — staged, NOT launched
Composed Nov 11, 2026 at Errin's order ("Spec the builder-driver slice").
Owner: Errin Tolkien ("Dreamed by Tolkien · Coded by Muse & Claude").
Spec: PLAN.md in ~/workspace/errand-god/ (copied into the repo as SPEC.md) — the plan outranks this prompt. Also read docs/SLICE0-REPORT.md and docs/SLICE2-REPORT.md in /home/errin/tolkienai before designing anything.

## The idea, in one paragraph

TolkienAI becomes the chief, Claude Code (Fable 5.2) becomes its builder bot — the same MausBot trick, inside TolkienAI. Errin (or TolkienAI's Gemini brain drafting for him) names a slice. TolkienAI writes that slice's prompt file, launches Claude Code detached in a **staging copy** of its own repo, watches the run, verifies the result with scripted checks (never by trusting the builder's narration), and presents the diff for **Errin's approval**. Nothing merges into the live repo and nothing restarts the live service without that approval. This slice builds the launcher, the watcher, the verifier, and the merge gate. It does NOT build any other slice.

## Prerequisite — read before starting

Slice 2 is built but **uncommitted** (git log still c15b900; the Slice 2 run ended on Claude's 5-hour limit, reset 4:10am Nov 11). The builder-driver's first live test must run on a **clean tree**. Before the first proving run in this slice's acceptance tests, verify `git status` is clean in /home/errin/tolkienai; if it is not, STOP that test, mark it BLOCKED-ON-RESUME, and finish the rest of the slice. Do not commit Slice 2 yourself as part of this slice — that resume run is a separate, already-briefed job.

## Where this runs

- Host: the server ("hermes", Debian 13, user errin, LAN 192.168.1.13 — renumbered Nov 10, do NOT use the old 192.168.12.x address).
- Repo (live, source of truth): /home/errin/tolkienai, git, commit c15b900 at Slice 0 (Slice 2 files uncommitted in the working tree — see prerequisite).
- Service: tolkienai.service (systemd user service, linger on), currently v0.2.0 after Slice 2.
- Claude Code on this box: 2.1.322, at ~/.hermes/tools/node-26.12.1-linux-x64/bin/claude — it is NOT on the default PATH, so the launcher must use the explicit path. Signed in to Errin's Claude subscription (noreply@getwristlab.com). `--model fable` resolves to claude-fable-5-2 on this build — verify that at launch (see Acceptance 3); if it resolves to 5.1, stop and report, do not build on the wrong model.
- This slice is built by Fable in the same way Slices 0 and 2 were: a detached `claude -p` session launched on the server, prompt file staged in the repo, log in ~/tolkienai/logs/.

## Standing rules, no exceptions

- Python 3, systemd USER service, tailnet-only. No port is ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases, ever. The builder is Errin's existing Claude subscription, driven through Anthropic's own Claude Code CLI on this box — that is the only Claude route in this project. Never call the Anthropic API directly with a key, and never ask Errin to paste a token.
- License discipline: dependencies must be MIT / BSD / Apache-2.0. If a dependency is copyleft, unclear, or missing a license, STOP on that dependency and flag it in the report instead of adding it. All code you write is original — never copy code from MausBot or the Hermes desktop app. Reading the MIT Hermes Agent source on this box to understand protocols is allowed.
- Secrets never pass through chat and never get committed. Secrets live at /home/errin/.tolkienai/secrets.env (mode 600). The builder run and the staging copy must NEVER receive secrets, and must never be able to read ~/.tolkienai, ~/.ssh, ~/.gnupg, or ~/.hermes. Never print a secret value in logs or reports.
- Non-negotiables: the live token counter for ALL brains and the abliterated-brain warning system already exist from Slice 0 — keep them working through this slice. Builder usage is recorded separately (see Deliverable 5), never mixed into the brain counter.
- Behaviour rails: never confidently invent an identification for an input that can't be read clearly; the agent's system prompt names its job narrowly and pivots off-scope asks back to its job.
- One slice per session. When this slice's acceptance tests pass, STOP: commit, write the report, and wait. Do not start Slice 1, 3, 4, or 5, and do not run a real self-build beyond the proving run in Acceptance 7.

## Owner's design law (decided Nov 10, 2026)

COMBINE THE BEST OF THEM — TolkienAI synthesizes the best patterns of Hermes (brain/gateway/session shape), OpenClaw (per-device pairing, per-capability consent, fail-closed sandboxing), and MausBot (pairing + chief/delegation model + tap-to-approve approvals UX). Apply them where they belong in this slice. From MausBot specifically: the chief commissions a builder bot, the builder works in its own space, and the chief verifies and presents — the chief never takes the builder's word for it.

## TASK — Build Slice B: the builder-driver

### Deliverable 1 — Build jobs (the chief's bookkeeping)

A persisted build-job record, one per commissioned build, in a plain file the owner can open (JSON, under ~/.tolkienai/state/ or the repo's state dir — pick the one Slice 0's token counter already uses, and say which in the report). Fields, minimum:

- `id` (short, e.g. `build-20261111-slice3`), `slice` (e.g. `slice-3`), `prompt_path`, `staging_dir`, `base_commit`
- `status`: `queued` → `running` → `passed` | `failed` | `limit` | `blocked` — plus a separate `merge`: `awaiting-approval` | `merged` | `denied` | `expired`
- `pid`, `started_at`, `finished_at`, `log_path`, `report_path`
- `model` (as verified at launch), `model_usage` (input/output tokens, from the builder's JSON output), `diff_stat` (`N files, +A / -B`), `tests` (pass/fail counts as verified, not as claimed)

CLI surface (follow the existing `tolkienai <command>` shape from Slices 0–2):

- `tolkienai build <prompt-file> [--slice NAME]` — creates a job, stages it, launches it, prints the job id and log path, returns.
- `tolkienai builds` — list jobs with status and merge state.
- `tolkienai builds <id>` — full job record, log tail, diff stat, report summary.
- `tolkienai builds approve <id>` / `tolkienai builds deny <id>` — the merge gate (see Deliverable 4). Approving and denying go through the Slice 2 approval queue, not a side channel.

### Deliverable 2 — The launcher

`tolkienai build` must:

1. Refuse to launch on a dirty live tree for a real slice (see Prerequisite). It may launch the proving run only after that check passes.
2. Create the staging copy with `git worktree add /home/errin/tolkienai/.build/<job-id> <base-commit>` (or an equivalent that keeps the diff clean — say which you used). The staging copy contains the repo only: no secrets.env, no ~/.tolkienai, no SSH/GPG material, no service credentials. Verify the exclusion in code and in a test.
3. Assemble the builder prompt in the staging copy: the slice prompt file (from ~/tolkienai/docs/<SLICE>-PROMPT.md, or a prompt file Errin hands it) + the standing rules above + a copy of SPEC.md. The prompt must tell the builder: work only inside this staging directory, write a report to docs/<SLICE>-REPORT.md in staging, run its acceptance tests, then STOP — do not commit, do not touch the live repo, do not restart the service.
4. Launch detached, the same shape as the Slice 0/2 launches: explicit Claude Code path, `--model fable`, `-p` with `--output-format json`, working directory = staging, stdout to ~/tolkienai/logs/<job-id>.json, stderr to ~/tolkienai/logs/<job-id>.err. Builder permissions: `--dangerously-skip-permissions` is allowed **only inside the staging directory** — that is the whole point of staging — and the launcher must set the working directory so there is no wider scope to escape into. Record the exact command (minus any secret) in the job record.
5. Return immediately. The build runs in the background; the launcher never blocks waiting for it.

### Deliverable 3 — The watcher and the verifier (the chief does not trust narration)

A watcher that, on demand (`tolkienai builds <id>`) and on a schedule, checks a running job:

- Is the builder process alive (by PID)? What are the last lines of the .err log? Does docs/<SLICE>-REPORT.md exist in staging yet?
- When the process is gone: parse the .json output. Record `modelUsage`, `terminal_reason`, duration. Grep both logs for limit text ("limit", "resets", "usage limit", "5-hour"). A limit stop is status `limit`, with the reset time quoted from the log if present — and the job is NOT a failure, it is a resume candidate (see Deliverable 6).
- **Verification is scripted, not model-judged.** Before a job can reach `passed`, the verifier must independently confirm, with direct shell/file checks in staging:
  - the report file exists and is non-empty;
  - the slice's own test suite passes when run in staging (run it; record the count);
  - all Slice 0 tests still pass in staging (31/31) — a regression is a fail, even if the builder's report says otherwise;
  - `git -C <staging> status` / `diff --stat` matches the report's claim (files changed, lines added/removed);
  - no secret-looking content in the diff (grep the diff for `secrets.env`, `GEMINI_API_KEY`, `RADIUM_API_KEY`, private-key markers — a hit is a fail and the job is quarantined: never mergeable);
  - every new dependency named in the report has a permissive license (MIT / BSD / Apache-2.0) — a copyleft/unclear one is a fail, flagged in the job record.
- A job whose builder report claims success but fails any scripted check is `failed`, with the failing check named. The builder's "result" text is never, on its own, evidence of success — a preflight lesson from Slice 0, where a run narrated filesystem facts that did not match a direct `ls`.

### Deliverable 4 — The merge gate (owner approval, always)

Nothing built in staging reaches the live repo or the live service without Errin's approval:

1. When a job reaches `passed`, TolkienAI files an approval request in the Slice 2 approval queue, describing the EXACT action: "Merge build <id> (<slice>): <N> files, +<A> / -<B>, from staging <dir> into /home/errin/tolkienai, then commit and restart tolkienai.service." The diff stat is in the request; the full diff is viewable from `tolkienai builds <id>`.
2. Approve via CLI now (`tolkienai builds approve <id>` — and, once Slice 1 lands, the same request must also be approvable from Telegram; design the queue entry so the door is a transport, not a second gate). Timeout 10 minutes = denied, same as Slice 2. Every request and decision goes to the audit log.
3. On approve: apply the staging diff to the live repo (merge the worktree / apply the patch — say which), commit with a message naming the slice and the job id, restart tolkienai.service, verify it comes back healthy, remove the worktree, mark the job `merged`. If the service does not come back healthy, roll back: restore the live repo to the pre-merge commit, restart again, mark the job `merged-with-rollback` in the record and say so in the report to Errin — do not leave a broken service running.
4. On deny or expiry: mark the job `denied` / `expired`, keep the staging worktree and report for 24 hours so Errin can inspect it, then prune it. Nothing is merged, nothing restarts.
5. The builder itself never commits, never restarts the service, never touches the live repo. If a builder prompt or report tries to, that is a defect in this slice's launcher prompt — fix the prompt, not the builder.

### Deliverable 5 — Builder usage accounting

- Record every builder run's model usage (from the .json `modelUsage`: input/output tokens, duration, model name as verified) in the job record and in a plain JSON accounting file (separate from the brain token counter — builder spend is Claude-subscription window spend, not Gemini/ChatGPT brain spend).
- `tolkienai builds <id>` shows the usage. The report names the 5-hour window honestly: builder runs share Errin's Claude 5-hour pool with his own Claude Code sessions, and a limit stop mid-build is expected behaviour, not a bug.

### Deliverable 6 — Limit stops and resume

- If a build ends on the 5-hour limit: status `limit`, staging and log preserved, job record keeps the reset time. The resume path is a fresh `tolkienai build` with the same prompt file plus the staging working-tree state — document the exact resume command in the job record and the report. The watcher must NOT relaunch the build itself.
- If a build fails for any other reason: status `failed`, log tail and the failing check in the job record, staging preserved for inspection.

## Acceptance tests (run them, show output in the report)

1. **Preflight refuses a dirty tree.** With an uncommitted change in the live repo, `tolkienai build` refuses a real slice and says why. (Use a scratch change, then revert it.)
2. **Launch works and the model is really Fable 5.2.** Launch the proving run (Test 7's job) and confirm from the live process / JSON output that the model is `claude-fable-5-2`, not 5.1. A 5.1 resolution is a fail.
3. **Staging is sealed.** The staging copy contains no secrets.env, no ~/.tolkienai, ~/.ssh, ~/.gnupg, or ~/.hermes material; a builder attempt to read /etc/passwd or a path outside staging is refused/logged by the staging sandbox the same way Slice 2's jail refuses it.
4. **Watcher sees the run truthfully.** While the proving run is alive, `tolkienai builds <id>` shows `running` with the real PID and log tail. After it ends, the job record shows the parsed modelUsage and the correct terminal reason.
5. **Verifier catches a lie.** Present the verifier with a staging copy whose report claims success but whose tests fail (or whose diff does not match the report) — the job must come back `failed` with the failing check named. Do not trust the report text.
6. **Merge gate holds.** A `passed` job does not merge, commit, or restart anything until approved. Deny it (or let it expire on a short test timeout) → live repo unchanged, service untouched, job marked denied/expired. Approve a second `passed` job → it merges, commits, service restarts healthy, worktree is removed.
7. **Proving run — the first real self-build, end to end.** TolkienAI commissions Claude to implement a small, safe change in staging (a docs-only change plus one tiny CLI behaviour, e.g. `tolkienai builds` gains a `--limit` flag or the help text for `tolkienai build` — pick one, say which, keep it small enough that a bad merge cannot hurt the service), verifies it, and presents it for merge approval. The merge itself is Errin's tap in Test 6's flow — if Errin is asleep / the approval is simulated for this test, say so explicitly and mark the merge step BLOCKED-ON-OWNER rather than passing it.
8. **All Slice 0 tests still pass; Slice 2's 12 acceptance behaviours still hold in the live repo after any merge in Test 6** (rerun the Slice 2 checks that can run without Telegram: jail, allowlist, deny-destructive, expiry, escapes, GET-only fetch). Service healthy after restart.
9. **Limit text is detected.** Feed the watcher a log containing a 5-hour limit message (simulated log file) → it reports status `limit` with the reset time quoted, and does not relaunch anything.

## First real slice after this one (recommendation to Errin, not a build order)

Once this slice is merged and its proving run passes, the first real slice TolkienAI should commission itself is **Slice 3 (the web face)** — it is the biggest remaining payoff for Errin (visual config, approvals inbox, token counter on screen) and needs no owner step to start. Slice 1 (Telegram) is the alternative, but it is blocked on Errin's BotFather token, so it cannot be the first unsupervised self-build. State this recommendation in the report; do not start either slice.

## Report format

Write the report to docs/BUILDER-REPORT.md in the staging copy (and to the live repo only as part of an approved merge) AND print it as your final message: what was built · acceptance test results (pass/fail each, with output) · every dependency added + its license · anything that deviates from SPEC.md and why · the exact resume command for a limit-stopped build · what the owner needs to do next (including the Slice 2 commit prerequisite and the first-real-slice recommendation).

## Watch (for Muse, not for Fable to build)

A 15-minute watch, same pattern as the Slice 0/2 watches, delivering to the TolkienAI chat: if a builder job reaches `passed`/`failed`/`limit`, report once (flag file .builder-reported per job id), with diff stat, test counts, usage, and the merge approval that is waiting. If a job is still running, stay silent.
