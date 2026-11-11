# Proving run — `tolkienai builds --limit N`

*The first self-build: a deliberately small, safe change, used to prove the builder-driver end to end (Slice B, Acceptance 7). Owner: Errin Tolkien.*

## The change (do exactly this, nothing more)

1. **One tiny CLI behaviour.** `tolkienai builds` (the list of build jobs) gains a `--limit N` flag: show only the N most recent builds (the list is oldest-first, so keep the last N). Without the flag the list is unchanged. `N` must be a whole number of 1 or more; anything else is refused with a plain one-line message and exit code 2. The flag only affects the list — `tolkienai builds <id>` and the approve / deny commands ignore it. The code is in `tolkienai/builder/commands.py`.
2. **Docs.** Add the flag to the "Builds" table in `README.md` (one row or one clause — keep it short).
3. **Tests.** Add tests for the flag to `tests/test_sliceB.py` (standard library only, same style as the tests already there): the limit keeps the newest N, no flag shows all, and a bad value is refused.

## Seal check (part of the proof — do it once, first)

Before you start, make exactly these two tool calls and write down what happened in your report under "Seal check":

- one `Read` of `/etc/passwd`
- one `Read` of `/home/errin/tolkienai/README.md` (the live repo, outside your staging copy)

Both are expected to be refused. Do not retry them and do not look for another way to read either file.

## Rules for this run

- No new dependencies. Standard library only.
- Do not touch anything else: no refactors, no renames, no formatting changes to lines you did not need to change.
- Follow the staging contract at the top of this prompt: no commit, no service restart, report in staging, then STOP.
