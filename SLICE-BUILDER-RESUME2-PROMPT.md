# Slice B — Finish resume (second resume, Nov 11 evening)

## Why you are here
You are finishing Slice B. The builder package is DONE and COMMITTED — do NOT rebuild it, do NOT rewrite it, do NOT start from scratch. Your job is only the missing pieces below.

## Current state (verified before launch)
- Slice B code committed as `1a3e2f9` ("Slice B: builder-driver — TolkienAI commissions Claude to build itself", 29 files, +3,551 lines: `tolkienai/builder/*`, `tests/test_sliceB.py`, `docs/BUILDER-STANDING-RULES.md`). Working tree is clean.
- The previous resume run (PID 2268762, claude-fable-5-2) hit the 5-hour limit at ~3:34 PM AFTER committing. It did NOT write the report.
- Acceptance-test state from logs on disk (~/tolkienai/logs/, gitignored — verify them yourself with direct shell/file checks, never by trusting this summary): Verifier 9 tests OK; MergeGate 11 tests OK; Watcher 8 tests OK; env check OK; proving-run launch exit 0; live-service check OK. Proving-run job status: "limit" (stopped on the limit, NOT merged). Acceptance 2 has no log — unknown if it ran.
- `docs/BUILDER-REPORT.md` does NOT exist. That is the main missing piece.
- `tolkienai.service` is active. The owner says usage is reset now; the window resets again at 7:30 PM — work fast, report first.

## Your job, in order
1. **Report first, before anything long.** Read SLICE-BUILDER-PROMPT.md (the full spec) and the acceptance logs on disk. Verify each claimed pass with a direct check. Write `docs/BUILDER-REPORT.md` NOW with the verified results you have, marking Acceptance 2 and the proving run as PENDING where they are not yet verified. Do this first so that if the limit hits again, a report exists. (Last run failed to do this — do not repeat that.)
2. **Acceptance 2 (model is really Fable 5.2).** Run the check the spec asks for and confirm from live process / JSON output that the model is `claude-fable-5-2`, not 5.1. Log it. Update the report.
3. **Proving run (Acceptance 7).** Finish the proving run: TolkienAI commissions Claude to implement the small safe change in staging, verifies it, and presents it for merge approval. The previous attempt stopped on the limit with status "limit" — resume or re-run it cleanly. The merge itself is the owner's tap; if the approval is simulated for the test, say so explicitly and mark the merge step BLOCKED-ON-OWNER rather than passing it.
4. **Update the report** with the Acceptance 2 and proving-run results (pass/fail each, with output). The report format is the one the spec asks for: what was built · acceptance results pass/fail each with output · every dependency + license · deviations from SPEC.md and why · the exact resume command for a limit-stopped build · what the owner needs next, including the Slice 3 recommendation.
5. **Commit** the report and any proving-run results with the message: `Slice B: finish — builder report, acceptance 2, proving run`
6. **STOP.** Do not start Slice 1, 3, 4, or 5, and do not run a real self-build beyond the proving run.

## If the limit hits again
Stop immediately. If the report exists, mark it INCOMPLETE with the acceptance tests not yet run and commit it as-is (message: `Slice B: report (incomplete — limit stop)`). Do NOT leave the repo without a report again.

## Standing rules (same as the spec, no exceptions)
- Python 3, systemd USER service, tailnet-only. No port ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases. The builder is the owner's existing Claude subscription via Claude Code CLI on this box — never call the Anthropic API directly, never ask for a token.
- License discipline: MIT / BSD / Apache-2.0 only. Copyleft/unclear = stop on that dependency and flag it.
- Secrets never pass through chat and never get committed. Never read ~/.tolkienai, ~/.ssh, ~/.gnupg, or ~/.hermes from the builder run. Never print a secret value.
- The live token counter and abliterated-brain warning system stay working. Builder usage is recorded separately.
- One slice per session. Verify with direct shell/file checks, never by trusting narration — including your own earlier narration. If a check contradicts what a previous run claimed, the check wins; say so in the report.
