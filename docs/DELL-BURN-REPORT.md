# Dell burn — report

**November 13, 2026 · Claude Code (Fable 5.2) on the Dell · branch `dell-burn`, 4 commits on top of `23c0ab2`.**
The whole backlog is built and committed. Nothing was pushed, and nothing on the server's live repo,
live service or `~/.tolkienai` was touched. Stopped because the backlog is done, not on a limit.

| Commit | What |
|---|---|
| `e5679d8` | Slice B defects 1a / 1b / 1c |
| `3df12c7` | Slice 3 — the web face |
| `491e94c` | Client API (the contract the Android / Windows apps were written against) |
| this one | this report |

## Test results

    $ python3 -m unittest discover -s tests
    Ran 173 tests in 31.892s
    OK

Before this session: 132. Per file: `test_slice0` 31, `test_slice2` 49, `test_sliceB` 58 (was 52),
`test_slice3` 29 (new), `test_api` 6 (new).

The suite cannot run on the Dell (it needs Linux: `fcntl`, kernel namespaces), so every run was made on
the server over the SSH bridge, **in a scratch copy at `/tmp/tolkienai-dellburn`** — tests use a
throwaway `TOLKIENAI_HOME`, as they always have. Three ways, all after the last code change:

| Where | Result |
|---|---|
| plain, in the scratch copy | 173 / 173, 31.9 s |
| inside the chief's verifying jail (`verifier.run_tests`) | 173 / 173, **0 skipped** |
| inside the builder's jail (as a builder would run it) | 173 ran, 164 passed, **9 skipped**, 31.6 s — it was about 30 minutes |

Also run, by hand, against a scratch service on a spare loopback port (18787) on the server:
a curl walk-through (pairing, 401 / 403 guards, audit chain; the token appears in no log or file), and the
page itself in headless Edge on the Dell through an SSH tunnel, with a stand-in brain: pair, wrong code,
chat, a gated command showing up as a card, approve, token counter, usage tables, audit log and chain
check, status, reload, unpair. No script errors; markup in a brain's reply stayed plain text.

## What shipped

### 1. The three Slice B defects

**a. Sign-in pass lifetime.** The hard fact has not changed: a build cannot outlive Claude Code's
sign-in pass, because the jail has nothing to renew it with. What changed is that a build is no longer
started into a pass that is about to lapse.
- The launch floor is 2 hours (`builder.min_signin_validity_s`, was 20 minutes). Attempt 2 of the
  proving run (43 minutes left) would now be refused, with how long is left, when it lapses and what to do.
- `tolkienai build … --min-minutes N` lowers the floor for one job you know is short (5 or more).
- The job record and `tolkienai builds <id>` say how long the build may run and what sets that limit.
- A build stopped for its pass ends as `failed · signin-pass` with a plain reason, resumable — no longer a
  bare `time-limit`.

**b. The 30-minute test run in the builder's jail.** Reproduced first: in the builder's jail the made-up
root folder is not root-owned, so no program passes the allowlist's trust check; eight tests fail and
three of them sit out a 10-minute approval wait.
- The launcher marks the builder's jail (`TOLKIENAI_BUILDER_JAIL=1`). The tests that need the command
  sandbox (`@needs_command_sandbox`, 9 today) skip themselves there and only there.
- The contract tells the builder to run the suite once under `timeout 600`, that skips are expected, and
  that the chief's run is the verdict.
- **Verification is stronger, not weaker:** the chief's run never sets the mark, and a skipped test in the
  chief's run now fails the build (it used to be ignored). A builder cannot skip its way to a pass.

**c. Zero usage for a stopped build.** When no result was written (the chief stopped it, or it crashed)
the tokens are counted from the session transcript Claude Code writes as it goes — once per message id,
helper agents included — and recorded with `usage_source: "transcript"`. `tolkienai builds usage` says
"at least this much" for those runs. If there is neither a result nor a transcript, usage is recorded as
unknown, not invented.

### 2. Slice 3 — the web face

One page served by the service (`/`), no build step, no libraries, nothing from another site:
chat (brain picker, named conversations) · the token counter always on screen, plus a Tokens tab and the
manual reset · approval cards with Approve / Deny · the audit log with a "has it been edited" check ·
status (brains, command leash, doors, paired devices, builds).

- **Paired devices only.** `tolkienai pair --name "laptop browser"` prints a one-time code (10 minutes, one
  use); the page swaps it for a token. Only hashes are stored. `tolkienai nodes`, `tolkienai unpair <id>`.
- **Tailnet only, three independent checks:** will not bind to anything but loopback or a tailnet
  address; will not answer a caller that is neither; will not accept a foreign Host name.
- **Same rules as the terminal.** A web turn goes through `Agent.turn`: same STRICT allowlist, approval
  queue, sandbox, token counter and audit log. `policy/allowlist.v1.json` and
  `docs/ALLOWLIST-APPROVED.md` were not touched.
- Version 0.4.0. `doors.web` and the new `doors.app` are on by default — safe because nothing can use
  them without a pairing code made on the server.

### 3. The client API

`docs/API-CONTRACT.md` on hermes was reachable and is what was implemented: pairing, status with auth,
chat, history, approvals. Added beyond it: `/api/v1/me`, `/usage`, `/usage/reset`, `/audit`, `/nodes`,
`/builds`. The contract **as served** is now `docs/API-CONTRACT.md` in this repo; its section 8 lists
the nine places the server differs from or adds to the clients' document (the one the apps will notice:
`decided_by` reads `node:<id>`).

Approving a **build merge** from a device: the service records the yes and hands
`tolkienai builds approve <id>` to its own systemd unit (`systemd-run --user`), because a merge restarts
the service and systemd would kill a merge running inside it. If that is not possible nothing is recorded
and you are pointed at the terminal.

### Dependencies and provenance

**None added.** Python standard library, hand-written HTML / CSS / JS. Nothing copied from MausBot, Hermes
or anywhere else. No secret, key or token is in any commit; `~/.tolkienai/secrets.env` was never read.

## Half-done / not verified for real

1. **Nothing is deployed.** The live service on the server is still 0.3.0. See "Next", step 1.
2. **A real brain through the page** was not tried (the scratch service had no secrets, on purpose). The
   path is the same `Agent.turn` the terminal uses; the page was driven with a stand-in brain.
3. **The merge hand-over was never carried out for real** — it needs a real passed build. Its
   `systemd-run` flags were checked on the server with a no-op unit; the logic is tested with a fake
   runner. Until you have watched one work, approve merges in the terminal.
4. **Defect 1c rests on the transcript's shape** (`type: assistant`, `message.id / model / usage`), which
   the existing model check already relied on, but it was tested with a stand-in, not a real killed build.
   Check the first real one: `tolkienai builds usage`.
5. **Defect 1a is a floor, not a renewal.** A build still cannot run longer than the pass has left (about
   8 hours when fresh; `max_runtime_s` is 5). Letting the chief pass a renewed pass into a running jail was
   considered and left out — it could not be tested without spending your Claude window.
6. **Not built from PLAN.md's Slice 3 line:** a settings editor (the brain picker is there; the rest of
   `~/.tolkienai/config.json` is still edited by hand) and the memory viewer / reminder list, which need
   Slice 4 first.
7. **The Android and Windows apps were not run against this** (they have never been compiled).

## Next

1. **Get the branch onto the server and look at it.** From the Dell, in this repo:

       git push origin dell-burn

   then on the server: `git merge --ff-only dell-burn`, `systemctl --user restart tolkienai`,
   `tolkienai status`, `tolkienai pair --name "laptop browser"`. The live tree must be clean first.
2. **Expose it on the tailnet** (your step): `tailscale serve --bg 8787`, then open
   `https://hermes.<tailnet>.ts.net` on another device and type the code. README has both ways.
3. **Run one real self-build** now that defects 1a–1c are fixed, and watch the three things in
   "not verified for real" (3, 4) as it goes.
4. Slice 1 (Telegram) once the BotFather token exists; Slice 4 (memory + reminders), which also unlocks
   the two missing page panels.
5. Point the clients at `docs/API-CONTRACT.md` section 8.

## Things you should know about how this was done

- **Branch, not main.** Work is on `dell-burn`; `main` is untouched.
- **Git identity.** This clone had none, so the repo-local `user.name` / `user.email` were set to match
  the existing commits' author. Nothing global was changed.
- **Untracked files left alone:** `PLAN.md`, `dell-fable-burn-prompt.md`, `launch-fable-burn.ps1`,
  `start-fable-burn.bat`. `PLAN.md` is newer than the tracked `SPEC.md` (it adds the Dell section); the
  builder still copies `SPEC.md` into its prompt, so you may want to commit `PLAN.md` over it.
- **On the server:** the scratch copy `/tmp/tolkienai-dellburn` and a few helper scripts in `/tmp` were
  removed at the end. One no-op transient systemd unit was run to check flags. A scratch service ran
  briefly on loopback port 18787 with a throwaway home, twice, and was stopped.
- **On the Dell:** helper scripts and screenshots are in `C:\Users\suckd\.burn-tools` (outside the repo);
  delete it whenever.
