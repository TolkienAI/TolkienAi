# TolkienAI — Slice 0 report

November 10, 2026 · built on the server · repo `/home/errin/tolkienai` (branch `main`)

## Summary

Slice 0 is built and running: the service is up and survives restarts, Gemini answers in the test chat, and the token counter records every turn and keeps its totals across restarts.

**One thing is not done: the ChatGPT brain has not answered yet.** It is built and wired in, but it needs your one-time ChatGPT sign-in, which only you can do. That acceptance test is escalated, not passed.

**Two decisions are yours** before you rely on the ChatGPT brain (details under "Deviations"):

1. **A licence flag.** The official Codex CLI is Apache-2.0, but its download bundles a small sandbox helper (`bwrap`) with no licence stated in the package; upstream bubblewrap is LGPL, which is copyleft. I installed it to investigate and am flagging it rather than deciding for you.
2. **The sign-in itself.** If you accept the flag, run `tolkienai login chatgpt`.

## What was built

- **Agent core** (`tolkienai/agent.py`): every door calls one function, `Agent.turn()`. Each turn goes safety gate → brain → conversation history → token counter → log.
- **Brain interface** (`tolkienai/brains/base.py`): send a conversation, get streamed text plus usage. Each brain also reports its readiness (`ready`, `sign_in_required`, `unavailable`) without spending tokens.
- **Gemini brain** (`brains/gemini.py`): plain HTTPS to the free API, key read from `~/.tolkienai/secrets.env`, sent in a header (never in a URL or a log).
- **ChatGPT brain** (`brains/chatgpt_codex.py`): runs OpenAI's official Codex CLI as a subprocess with its own sign-in folder. TolkienAI never sees or stores an OpenAI token.
- **Token counter** (`tolkienai/usage.py`): input / output / total per turn, per session, per brain, all-time and since last reset, with an estimated-cost field ($0.00 for both brains). Plain JSON at `~/.tolkienai/state/usage.json`. Reset is manual only (`tolkienai usage-reset`).
- **Abliterated-brain warning gate** (`tolkienai/safety.py`): already in the path of every turn, so an abliterated brain cannot be added later without it. No abliterated brain exists yet; the gate is tested with a stand-in.
- **STRICT command policy**: encoded in `config.default.json`; the config refuses to load if it is loosened. No command runner exists.
- **Config, secrets, log**: JSON config with your overrides in `~/.tolkienai/config.json`; the secrets loader refuses a file other users can read; the structured log is `logs/tolkienai.log` (events and counts only, no message text).
- **Service**: `systemd/tolkienai.service`, enabled at boot, `Restart=on-failure`, output to `logs/`. It answers `/api/health` and `/api/status` on `127.0.0.1:8787` only.
- **CLI**: `tolkienai test-chat | brains | usage | usage-reset | login | status | serve`, linked at `~/.local/bin/tolkienai`.
- **Tests**: 31 unit tests, standard library only, no network (`python3 -m unittest discover -s tests`).

Where the three systems show up in the skeleton:

| Source | What Slice 0 took |
|---|---|
| Hermes | Cheap health separate from detailed status; honest per-brain readiness; durable session ids separate from turns; typed stream events; a usage ledger that never double-counts a replayed turn. |
| OpenClaw | Config shape only: `nodes.paired` (empty), capabilities default to deny, sandbox required with no host fallback, separate consent and approval timeouts. |
| MausBot | The door interface carries `confirm` and `remind` (tap-to-approve shape), used today by the warning gate; separate prompt ingredients; brains as swappable adapters. |

## Acceptance tests

| Test | Result |
|---|---|
| Service survives `systemctl --user restart tolkienai` and comes back healthy | **PASS** |
| Test chat: Gemini answers "What is 2+2?" | **PASS** |
| Test chat: ChatGPT-sub brain answers the same | **NOT PASSED — escalated** (sign-in needed) |
| Token counter increments across two turns and a service restart | **PASS** |

### 1. Service restart — PASS

```
$ systemctl --user show tolkienai -p MainPID -p ActiveState -p NRestarts
MainPID=2076713
NRestarts=0
ActiveState=active

$ systemctl --user restart tolkienai; sleep 3; systemctl --user is-active tolkienai
[restart exit 0]
active

$ systemctl --user show tolkienai -p MainPID -p ActiveState -p SubState -p Restart -p UnitFileState
Restart=on-failure
MainPID=2076881
ActiveState=active
SubState=running
UnitFileState=enabled

$ curl -s http://127.0.0.1:8787/api/health
{
  "ok": true,
  "name": "tolkienai",
  "version": "0.0.1",
  "pid": 2076881,
  "uptime_s": 2.9
}
```

Extra check, crash recovery (`Restart=on-failure`):

```
$ kill -9 <service pid>; sleep 8; systemctl --user show tolkienai -p ActiveState -p NRestarts; tolkienai status | head -1
NRestarts=1
ActiveState=active
service: healthy · version 0.0.1 · pid 2077062 · up 2.9s

$ ss -ltn | grep 8787
LISTEN 0      5                                   127.0.0.1:8787       0.0.0.0:*
```

Start-at-boot is configured (unit enabled under `default.target`, linger is on) but I did not reboot the machine to prove it.

### 2. Gemini answers — PASS

```
$ tolkienai test-chat --brain gemini --session acceptance -m "What is 2+2?"
TolkienAI test chat · brain: gemini · session: acceptance
Token counter file: /home/errin/.tolkienai/state/usage.json

you> What is 2+2?
gemini> 2 + 2 is 4.
[note] answered by gemini-3.5-flash (still free tier) because the main model was busy
[tokens · gemini (gemini-3.6-flash)]
  this turn : in 197 · out 206 · total 403 · est. cost $0.00
  session   : in 197 · out 206 · total 403 over 1 turn(s) · est. cost $0.00
  gemini since last reset: total 841 over 2 turn(s) · est. cost $0.00
[exit 0]
```

The `[note]` is real: during testing Google's main free model was returning "high demand" errors, so the answer came from the next free model in the list. See Deviations.

### 3. ChatGPT answers — NOT PASSED, escalated

```
$ tolkienai test-chat --brain chatgpt --session acceptance -m "What is 2+2?"
TolkienAI test chat · brain: chatgpt · session: acceptance
Token counter file: /home/errin/.tolkienai/state/usage.json

you> What is 2+2?
chatgpt>
[brain error] Not signed in to ChatGPT yet.
[what to do] Run on the server:  tolkienai login chatgpt   (one-time 'Sign in with ChatGPT')
[exit 1]
```

What is and is not verified for this brain:

- **Verified against the real Codex CLI (0.167.1):** it is found and runs; "not signed in" is detected; nothing is sent when not signed in; the system prompt reaches the model's instructions; the lock-down flags are accepted.
- **Verified only against a stand-in script:** parsing a successful answer and its token usage. The stand-in prints the event shapes the real CLI uses, but no real ChatGPT answer has come back through TolkienAI yet.

### 4. Token counter across two turns and a restart — PASS

Turn 1 is the Gemini test above (session total 403). Turn 2:

```
$ tolkienai test-chat --brain gemini --session acceptance -m "And what is that times 10?"
you> And what is that times 10?
gemini> 40.
[tokens · gemini (gemini-3.6-flash)]
  this turn : in 216 · out 234 · total 450 · est. cost $0.00
  session   : in 413 · out 440 · total 853 over 2 turn(s) · est. cost $0.00
  gemini since last reset: total 1,291 over 3 turn(s) · est. cost $0.00
```

After `systemctl --user restart tolkienai`, the restarted service reports the same session total:

```
$ tolkienai status
service: healthy · version 0.0.1 · pid 2076881 · up 3.0s
command policy: STRICT (command execution: off)
brain gemini: ready — key present; model gemini-flash-latest
brain chatgpt: sign_in_required — Not signed in to ChatGPT yet.
tokens all time: in 610 · out 681 · total 1,291 · 3 turn(s) · est. cost $0.00
  session scratch-dev: in 197 · out 241 · total 438 · 1 turn(s) · est. cost $0.00
  session acceptance: in 413 · out 440 · total 853 · 2 turn(s) · est. cost $0.00
```

Turn 3, after the restart, continues from 853:

```
$ tolkienai test-chat --brain gemini --session acceptance -m "Thanks. Say just: ok"
gemini> ok
[tokens · gemini (gemini-3.6-flash)]
  this turn : in 227 · out 195 · total 422 · est. cost $0.00
  session   : in 640 · out 635 · total 1,275 over 3 turn(s) · est. cost $0.00
  gemini since last reset: total 1,713 over 4 turn(s) · est. cost $0.00
```

The file itself agrees (403 + 450 + 422 = 1,275):

```
session total: {"turns": 3, "input_tokens": 640, "output_tokens": 635, "total_tokens": 1275, "est_cost_usd": 0.0, "turns_usage_unknown": 0}
 turn 2026-11-10T15:27:03-0800 gemini gemini-3.6-flash in 197 out 206 total 403 cost 0.0
 turn 2026-11-10T15:27:16-0800 gemini gemini-3.6-flash in 216 out 234 total 450 cost 0.0
 turn 2026-11-10T15:28:02-0800 gemini gemini-3.6-flash in 227 out 195 total 422 cost 0.0
sum of turns  : 1275
```

Unit tests: `Ran 31 tests in 0.575s — OK`.

## Dependencies added

| Dependency | Licence | How it is used |
|---|---|---|
| Python packages | none added | Standard library only (Python 3.13, PSF licence). |
| OpenAI Codex CLI, `@openai/codex` 0.167.1 | Apache-2.0 (package metadata) | Separate program in `~/.tolkienai/tools/codex`, run as a subprocess. Not in the repo, not modified, not redistributed. **Flagged — see below.** |

**Licence flag (your decision).** The Codex CLI download bundles helper binaries:

- `bwrap` (a sandbox helper): no licence file in the package. Upstream bubblewrap is LGPL-2.0-or-later, which is copyleft.
- `rg` (ripgrep): upstream is MIT / Unlicense.
- voice resources, with their own notices folder.

TolkienAI does not link to, copy or ship any of these; they sit beside the CLI on this machine. Under your rule ("copyleft or unclear → flag it") this is a flag, and I have not treated it as approved. If you do not accept it, delete `~/.tolkienai/tools/codex` and the ChatGPT brain reports "unavailable"; nothing else is affected.

The CLI was installed with the `npm` that ships inside Hermes's Node folder. That was for the install only; TolkienAI runs the CLI's native binary directly and does not need Node.

## Deviations from SPEC.md, and why

1. **ChatGPT route: official Codex CLI, not Hermes's method.** SPEC says "same Sign in with ChatGPT route Hermes already uses". I read how Hermes does it: it performs the sign-in itself using the Codex CLI's own app identity and then holds and rotates the tokens. Copying that would have TolkienAI borrowing another app's registration and managing OpenAI credentials, which sits badly with the clean-provenance rule. The official CLI is OpenAI's supported way to use a ChatGPT subscription from a program, so I used it. Hermes's stored sign-in was not read or reused. The CLI was not on this machine and had no sign-in, so the sign-in falls to you.
2. **The Codex CLI is a coding agent, so it is boxed in — partly unverified.** TolkienAI switches off its shell, web, plugin, browser and computer-use features, runs it in a read-only sandbox in an empty folder, passes it no secrets, and saves nothing between calls. Until you sign in I cannot confirm that the model truly ends up with no tools. If a tool slipped through, the read-only sandbox means it could not change anything, but it could read files. TolkienAI prints a `[note]` if the CLI ever reports using a tool. This is the first thing to check after sign-in.
3. **ChatGPT brain costs more tokens per turn than you might expect.** The CLI adds its own built-in instructions (about 22,000 characters) to every call. That is $0, but it counts against your subscription's usage limits and will show in the counter.
4. **ChatGPT replies arrive whole, not word by word.** The CLI's JSON mode reports finished messages. Gemini streams normally.
5. **ChatGPT brain refuses the billed route.** It only runs if the CLI reports "Logged in using ChatGPT"; an API-key login is rejected, and no `OPENAI_API_KEY` is passed in.
6. **Gemini has a free-model fallback list (not in the spec).** The main model is `gemini-flash-latest`; if it is busy or rate-limited, the brain tries `gemini-3.5-flash`, then `gemini-flash-lite-latest`. All use the same free key. Every acceptance answer today came from the fallback because the main model was overloaded; the counter records the model that actually answered. Each such turn waits up to 30 seconds on the main model first.
7. **Gemini "output" includes thinking tokens**, so input + output always equals Google's own total. The reply-only and thinking counts are kept in each turn's `details`.
8. **The service does not carry chat yet.** In Slice 0 the test chat runs in the CLI and the service shares the same counter file. The service exposes only loopback health/status, with no authentication, and the config refuses any non-loopback address until the web door brings its own login (Slice 3). Nothing is reachable from the tailnet or the internet.
9. **Settings are a JSON file for now**, not a web page (that is Slice 3). No YAML.
10. **Counter, conversations and sign-in live in `~/.tolkienai/`, not the repo**, following the sellable-later rule (your data outside the code). Conversation text from the test chat is stored there in plain files, mode 600. Logs are in the repo's `logs/` as asked, and are git-ignored.
11. **SPEC.md still lists command freedom as "STILL OPEN".** The build encodes STRICT as instructed. SPEC.md and the allowlist's "DRAFT" heading were left untouched; updating them is Muse's job.
12. **Abliterated warnings re-confirm after a restart.** Confirmations are kept in memory only, so a restart always asks again.
13. **A 438-token development test is in the counter** (session `scratch-dev`). It was real usage, so I left it rather than hide it.
14. **No licence file for TolkienAI itself.** That choice is yours.
15. **Git:** new local repo, one commit on `main`, authored in your name with your email, not pushed anywhere. The existing docs and the two `run-*.sh` scripts were committed as found.

## What you need to do next

1. **Decide on the licence flag** (Codex CLI's bundled `bwrap`). If no: `rm -r ~/.tolkienai/tools/codex` and tell Muse the ChatGPT route needs another answer.
2. **If yes, sign in once**, at the server or over SSH:
   ```
   tolkienai login chatgpt
   ```
   It shows a short code and a web address; open the address on any device, sign in with your ChatGPT account, enter the code. Add `--browser` to use a browser on the server instead. Nothing is pasted into chat.
3. **Then run the missing acceptance test** and look for two things — an answer, and no `[note]` about tools:
   ```
   tolkienai test-chat --brain chatgpt -m "What is 2+2?"
   ```
4. Optional: try `tolkienai test-chat` interactively (`/brain chatgpt`, `/usage`, `/quit`).

Slice 0 stops here. Slice 1 has not been started.
