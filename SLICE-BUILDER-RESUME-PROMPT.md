# Slice B — Resume (builder-driver)

## Why you are here
You are resuming Slice B. The first run (PID 2243380, claude-fable-5-2) ran 11:31–~11:49 AM Nov 11, 2026, built a large part of the slice, then stopped on Claude's 5-hour usage limit before writing the report. Nothing was lost. The owner says usage is reset. Pick up from the working tree — do NOT redo finished work, do NOT start from scratch.

## Current state (verified before launch)
- Slice 2 IS committed: git log is `663a210` ("Slice 2: tools v1"). The spec file SLICE-BUILDER-PROMPT.md still says Slice 2 is uncommitted — that paragraph is STALE, ignore it. The Slice 2 commit prerequisite is already satisfied.
- Your earlier work is uncommitted in the working tree: `tolkienai/builder/` (driver.py, verifier.py, jail_exec.py, staging.py, jobs.py, watcher.py, prompting.py, tool_hook.py, claim_stat.py) plus `docs/BUILDER-STANDING-RULES.md`. Also uncommitted: `docs/SLICE2-RESUME.md` (a report file, not code).
- No `docs/BUILDER-REPORT.md` exists yet. No acceptance-test results exist yet.
- `tolkienai.service` is active.

## Your job
1. Read SLICE-BUILDER-PROMPT.md (the full spec) and the existing builder code in the working tree. Take stock: which deliverables and acceptance tests are already done, which are partial, which are missing.
2. Finish the missing pieces. Complete all six deliverables and run all nine acceptance tests, showing output in the report. The proving run (Acceptance 7) and the merge-gate test (Acceptance 6) are the heart of this slice — do them properly.
3. The dirty-tree check in Acceptance 1: the tree is dirty because of YOUR OWN in-progress builder files and the resume report file. That is expected on a resume — do NOT mark the proving run BLOCKED-ON-RESUME for that. The check is about a clean base commit, which you have (663a210).
4. Write the report to `docs/BUILDER-REPORT.md` in the repo (same format the spec asks for: what was built · acceptance results pass/fail each with output · every dependency + license · deviations from SPEC.md and why · exact resume command for a limit-stopped build · what the owner needs next, including the Slice 3 recommendation).
5. Commit everything for this slice with the message: `Slice B: builder-driver — TolkienAI commissions Claude to build itself`
6. STOP. Do not start Slice 1, 3, 4, or 5, and do not run a real self-build beyond the proving run.

## Standing rules (same as the spec, no exceptions)
- Python 3, systemd USER service, tailnet-only. No port ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases. The builder is the owner's existing Claude subscription via Claude Code CLI on this box — never call the Anthropic API directly, never ask for a token.
- License discipline: MIT / BSD / Apache-2.0 only. Copyleft/unclear = stop on that dependency and flag it.
- Secrets never pass through chat and never get committed. Never read ~/.tolkienai, ~/.ssh, ~/.gnupg, or ~/.hermes from the builder run. Never print a secret value.
- The live token counter and abliterated-brain warning system stay working. Builder usage is recorded separately.
- One slice per session. Verify with direct shell/file checks, never by trusting narration — including your own earlier narration. If a check contradicts what the first run claimed, the check wins; say so in the report.

## If the limit hits again
Stop immediately, write whatever report progress exists to docs/BUILDER-REPORT.md (marking it INCOMPLETE, with the acceptance tests not yet run), and end. Do not commit a half-finished slice as done. The watcher will report the limit stop with the reset time.
