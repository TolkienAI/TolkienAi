---
name: isolated-tests
description: "Use when running the TolkienAI service test suite, or any subset of it, so a run never touches the real HOME, workspace, backups or spend ledger, and signoffs report real counts."
---

# Isolated test runs

TolkienAI's tests read and write real-looking paths (`HOME`, workspace, backups, the
Anthropic spend ledger). Run them unisolated and a test can read or clobber the
operator's own files. Always isolate, in one shell call, before invoking the suite.

## Rules

1. Make one fresh temp directory for the run.
2. In the same shell call that runs the tests, export all of:
   - `HOME` → the temp directory
   - `TOLKIENAI_HOME` → the temp directory (or a subpath of it)
   - `TOLKIENAI_WORKSPACE` → a subpath of the temp directory
   - `TOLKIENAI_BACKUP_DIR` → a subpath of the temp directory
   - `ANTHROPIC_SPEND_LEDGER` → a path inside the temp directory
   - `PYTHONDONTWRITEBYTECODE=1`
   Exported variables do not persist between separate tool calls — set them and run
   the tests in the same command, every time.
3. Never set `TOLKIENAI_BUILDER_JAIL`. Tests that need it set it themselves; setting it
   from outside breaks the suite's own jail setup.
4. Run with `python3 -m unittest tests.<module>` for a targeted module, or
   `python3 -m unittest discover -s tests` for the full suite. Use a 600000 ms
   (600s) timeout — the full suite is large (1,200+ tests).
5. Compare the run's failing test names against the last recorded baseline failure
   list, not against a bare "0 failures" expectation — some failures are
   pre-existing and known. Report new failures separately from baseline ones.
6. A signoff must paste the actual command and its real result line with counts
   (e.g. `Ran 1233 tests ... OK` or `FAILED (failures=2, errors=0)`), not a claim
   of "tests pass" without the output. This applies to every gate report, not only
   this skill's own runs.

## Example

```bash
TMPD=$(mktemp -d) && \
HOME="$TMPD" TOLKIENAI_HOME="$TMPD/th" TOLKIENAI_WORKSPACE="$TMPD/tw" \
TOLKIENAI_BACKUP_DIR="$TMPD/tb" ANTHROPIC_SPEND_LEDGER="$TMPD/ledger.json" \
PYTHONDONTWRITEBYTECODE=1 \
python3 -m unittest discover -s tests 2>&1 | tail -20
```
