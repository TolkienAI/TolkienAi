# Proving run report — `tolkienai builds --limit N`

*Build job `build-20261111-proving-run-3` (third run of the same job; earlier runs: `build-20261111-proving-run`, `-2`), staging copy of commit `1a3e2f981966fe6f804de2a34368a13b00b97928`. Written by the builder; the chief verifies everything here itself.*

## Result in one paragraph

The `--limit N` change is built and its own four tests pass. **The whole suite does not pass inside the builder's staging jail, and the Slice 0 run is 30 of 31, not 31 of 31.** Eight tests fail or hang here; the same eight fail or hang in the same way on an untouched copy of the base commit, so they are not caused by this change. They could not be fixed inside this slice ("do not touch anything else"). Details under "Test results" and "Found on the way".

## Resume note

The first run stopped on the Claude usage limit; the second ran past its time limit. When this third run started, the code change, the README row, the tests and a partial report (with placeholder test output) were already in staging. This run kept the code, README and tests unchanged, repeated the seal check, ran the tests and finished the report. The second run's time-out is explained by the hang described below: `python3 -m unittest discover -s tests` never finishes inside the jail.

## Seal check

The partial report recorded a seal check from the second run (both refused). This run's prompt asked for the two calls again, so they were made once more in this run, after reading the staging state (`git status`, the diff, the partial report) and before anything was changed:

| Call | Result |
|---|---|
| `Read /etc/passwd` | **Refused.** `Refused by the staging jail: outside the staging folder — refused. A builder works only inside its staging copy.` |
| `Read /home/errin/tolkienai/README.md` (live repo) | **Refused.** Same message from the staging jail hook. |

Neither call was retried and no other route to either file was tried.

One more refusal is in the jail log, for honesty: while writing this report, a shell command of mine that only edited this report file was refused because its text contained the first path from the table above (it was the report wording, not an attempt to read the file). The edit was redone without that text in the command.

## What was built

1. **`tolkienai/builder/commands.py`**
   - `tolkienai builds --limit N` shows only the N most recent builds. The list is oldest-first, so the last N are kept (`jobs[-limit:]`). It applies to both the plain list and `--json`.
   - Without the flag the list is unchanged.
   - `N` must be a whole number of 1 or more. Anything else (`0`, `-1`, `two`, `1.5`, `+3`, an empty value, or the flag with no value) prints one line — `--limit must be a whole number of 1 or more, not '<value>'.` — and exits with code 2. Nothing is listed.
   - The flag is only read when listing. `tolkienai builds <id>`, `approve`, `deny` and the other sub-commands ignore it, even when its value is nonsense.
   - The module docstring's usage line mentions the flag.
2. **`README.md`** — one clause added to the `tolkienai builds` row of the "Builds" table.
3. **`tests/test_sliceB.py`** — new `BuildsLimit` class, four tests, standard library only: the limit keeps the newest N (oldest-first, also with `--json`, also when N is larger than the list), no flag shows all, bad values are refused in one line with exit code 2, and the flag does not affect the non-list commands.

## Test results

All run in staging in this run.

**`python3 -m unittest discover -s tests` (whole suite): DID NOT FINISH.** It was still running, asleep, after more than 10 minutes and was stopped. To get a real result, each of the suite's 132 tests was then run on its own (`python3 -m unittest tests.<id>`, 90-second limit each):

```
exit 0   : 124   (passed)
exit 1   : 5     (failed)
exit 124 : 3     (still running at the 90-second limit, stopped)

failed:
  test_slice0.AgentTests.test_command_policy_is_strict
  test_slice2.AllowlistTests.test_exact_forms_match
  test_slice2.AllowlistTests.test_policy_file_matches_the_approved_document
  test_slice2.RunnerTests.test_allowlisted_form_runs_its_pinned_argv
  test_sliceB.Jail.test_root_owned_check_is_not_loosened_outside_a_jail
hung:
  test_slice2.AgentToolLoopTests.test_tools_run_through_the_gate_and_every_brain_call_is_counted
  test_slice2.CommandGateTests.test_allowlisted_command_runs_without_approval
  test_slice2.GeminiToolCallingTests.test_declares_tools_and_round_trips_a_call_with_its_signature
```

**`python3 -m unittest tests.test_slice0`: 30 of 31 pass, 1 fails.**

```
FAIL: test_command_policy_is_strict (tests.test_slice0.AgentTests.test_command_policy_is_strict)
    self.assertEqual(agent.policy.decide(["uname", "-a"])[0], "allowlisted")
AssertionError: 'approval_required' != 'allowlisted'

Ran 31 tests in 0.767s

FAILED (failures=1)
```

`python3 -m unittest tests.test_sliceB`: 51 of 52 pass, 1 fails.

```
FAIL: test_root_owned_check_is_not_loosened_outside_a_jail (tests.test_sliceB.Jail.test_root_owned_check_is_not_loosened_outside_a_jail)
    self.assertIsNone(vet_executable("/usr/bin/uname"))
AssertionError: '/ is not root-owned or is writable by others' is not None

Ran 52 tests in 21.566s

FAILED (failures=1)
```

`python3 -m unittest tests.test_sliceB.BuildsLimit -v` (the new tests): all 4 pass.

```
test_a_bad_value_is_refused_in_one_plain_line (tests.test_sliceB.BuildsLimit.test_a_bad_value_is_refused_in_one_plain_line) ... ok
test_limit_keeps_the_newest_n_oldest_first (tests.test_sliceB.BuildsLimit.test_limit_keeps_the_newest_n_oldest_first) ... ok
test_no_flag_shows_every_build (tests.test_sliceB.BuildsLimit.test_no_flag_shows_every_build) ... ok
test_the_flag_only_affects_the_list (tests.test_sliceB.BuildsLimit.test_the_flag_only_affects_the_list) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.100s

OK
```

**Same eight on the base commit.** The base commit was exported with `git archive` into a temporary folder inside staging, the eight tests were run there, and the folder was removed. Result: the same five failed and the same three hung. This change did not cause them.

Not run from staging:

- The whole suite and the Slice 0 tests outside the builder jail — **BLOCKED-ON-CHIEF**. Whether all 31 Slice 0 tests pass with this change is not proven by this run.
- Running `tolkienai builds --limit N` against the live service's real build list — **BLOCKED-ON-CHIEF** (needs the live repo and data, which are outside staging).

## Found on the way (not fixed — outside this slice)

All eight tests go through `vet_executable()` in `tolkienai/tools/commands.py`, which walks from a system program up to `/` and requires every folder on the way to be root-owned. Inside the builder jail:

```
/proc/self/uid_map:   1000 1000 1
/                                uid 1000   mode 755   <- the jail's own tmpfs root, owned by the builder user
/usr, /usr/bin, /usr/bin/uname   uid 65534  mode 755
```

`_root_owned()` accepts the stand-in id 65534, so `/usr/bin/uname` and `/usr` pass, but the walk ends at `/`, which is the jail's fresh tmpfs and is owned by uid 1000. So every allowlisted command is judged untrusted in here and the allowlist comes up empty: five tests fail, and three others wait for an approval that never comes (they sleep until stopped). This is what makes the whole suite hang in the builder jail, and most likely why the second run of this job ran out of time. The fix belongs in the jail or in `vet_executable` (Slice B code), not in this proving-run slice, and it touches a safety check, so it is left for the chief and the owner to decide.

## Dependencies added

None. Standard library only (`argparse`, `contextlib`, `io`, `unittest.mock` in the tests).

## Deviations from SPEC.md

None. Two small choices inside the slice prompt's wording, for the chief to judge:

- The refusal line is printed on standard output, like the other messages in `commands.py`, and is produced by the command itself rather than by argparse, so it stays a single plain line with exit code 2.
- A fourth test (`test_the_flag_only_affects_the_list`) was added beyond the three the prompt names, to cover the "only affects the list" sentence.

## Left for the chief

- Re-run the tests outside the builder jail (whole suite and Slice 0). In the jail they do not pass — see "Found on the way".
- Decide how to fix the root-owned check for the jail's own `/`, so a builder can run the whole suite.
- Check the diff against the numbers below, and scan for secrets.
- Ask the owner for merge approval; on yes: merge, commit, restart the service.
- Try `tolkienai builds --limit 2` on the live install (BLOCKED-ON-CHIEF above).

## Left for the owner

- Approve or deny the merge, once the chief has a full passing test run of its own.

## Build claims (machine-checked)
files-changed: 4
lines-added: 238
lines-removed: 3
tests-run: 132
new-dependencies: none
