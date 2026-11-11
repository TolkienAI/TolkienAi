# Slice 2 — Resume: verify and commit (short job, not a rebuild)
Owner: Errin Tolkien. Repo: /home/errin/tolkienai on this server (Debian 13, user errin).
Spec: SPEC.md in the repo root outranks this prompt. Also read docs/SLICE2-REPORT.md — Slice 2 is already built and all 12 acceptance tests passed on Nov 10, 2026 ~11:39 PM. Do NOT rebuild Slice 2.

## What happened
The Slice 2 run ended on Claude's 5-hour usage limit before the final commit. Git log is still c15b900. All Slice 2 files are in the working tree (modified, staged, and untracked files per `git status`). Nothing is lost.

## Your job — verify, commit, report, stop
1. Run `git status` and `git log -1 --oneline`. Confirm the working tree matches the Slice 2 report (files, tests).
2. Verify Slice 2 still passes: run the test suite in the repo (the suite Slice 2 built — 80 tests total, 31 Slice 0 tests among them). If tests do not run with the system python3, find how Slice 2 ran them (check the report and any test runner/venv in the repo) and run them that way. Record the exact command and result. If any test fails, STOP, do not commit, and report the failure with the failing test output.
3. Check the service: `systemctl --user is-active tolkienai` must be active. Do not restart it unless a test requires it, and say so if you do.
4. If and only if the tests pass: `git add -A` (or add exactly the Slice 2 files — say which) and commit with message: `Slice 2: tools v1 — allowlisted commands, approval queue, audit log`. Then `git log -1 --oneline` to confirm the new commit.
5. Write a short resume report to docs/SLICE2-RESUME.md (test command + counts, new commit hash, service state) and print it as your final message.

## Standing rules
- $0 budget, permissive licenses only (MIT/BSD/Apache-2.0). No new dependencies in this job.
- Secrets never pass through chat and never get committed. Never print a secret value.
- Do NOT start Slice B, Slice 1, Slice 3, or any other slice. When the commit lands and the report is written, STOP and wait.
- If anything is missing or inconsistent with the Slice 2 report, do not improvise a fix — report it as BLOCKED with the exact discrepancy.
