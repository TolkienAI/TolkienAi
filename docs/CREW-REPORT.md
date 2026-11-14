# TolkienAI — Crew slice report (backend)

November 13, 2026 · built on the server · repo `/home/errin/tolkienai` · branch `slice-crew` · commit `05e57b3` (on top of `896715e`, which is also `main`)

## Summary

The backend of the Crew slice is built, and five of the six backend acceptance items pass. **One part of one item is not passed: ✅/❌ "from Telegram" could not be run, because the Telegram door (Slice 1) is not in this branch.** The same approval was approved from a paired device over HTTP and denied from the terminal and through the queue's own `decide()` call — but no Telegram tap happened, so I am marking that part BLOCKED, not passed.

Things you should know before anything else:

1. **Nothing is merged and nothing is live.** The work is one commit on `slice-crew`. The running service was not restarted: it still answers as version 0.4.0, same process (pid 238295, up since 15:29, 0 restarts). The scratch Telegram test service in `/tmp/tolkienai-slice1` was not touched and is still running (pid 176037, up since 09:52). `secrets.env` was not opened or printed by me; no key or token is in the commit.
2. **No real brain was called.** You said code + tests only, so every test uses a stand-in brain. What is proven is the machinery: routing, one-at-a-time, the tool gate, approvals, the counter, the API. How Gemini or ChatGPT actually *behave* as a named bot with a personality has not been seen yet. $0 spent, no tokens used.
3. **The repo folder the live service runs from is checked out on `slice-crew`.** The service keeps running the old code it loaded at 15:29. But if it restarts for any reason before you decide (a crash, a reboot), it will come up on this unmerged code. To rule that out until you tap: `git -C /home/errin/tolkienai checkout main` (the report is then at `git show slice-crew:docs/CREW-REPORT.md`). I left it as you ordered — your call.
4. **`PLAN.md` and `slice-crew-spec.md` are in the folder but not in git.** I read them there and did not commit them — `PLAN.md` carries the Dell bridge details (address, user), and whether that goes into the repo's history is not my decision.

Full suite: **235 tests, all pass, none skipped** (173 before this slice + 62 new). Standard library only; no dependency added.

## What was built

A bot is not a second agent. It is the same agent core taking a turn with three things narrowed: its own prompt, only the tools you gave it, and its own bucket in the token counter. Everything else is the chief's own path, unchanged — the STRICT allowlist, the approval queue, the sandbox, the audit log.

- **Bots** (`tolkienai/crew/bots.py`) — name, role, avatar (a colour + a glyph for the app to draw; no image files), personality (your words, up to 2,000 characters), preferred brain (or the chief's default), tools allowed, and a group. Stored in `~/.tolkienai/bots.json`, mode 600, never in the repo. The chief is always the first bot in the list (`TolkienAI`, id `chief`); it is not stored and cannot be renamed, narrowed or removed. **No starter bots.** A new bot is chat-only unless you give it tools.
- **`tolkienai bot`** — `add`, `list`, `show`, `edit`, `remove`. Tools are named by family: `--tools files,commands,web`, or `all`, or `none`.
- **Tasks** (`tolkienai/crew/tasks.py`) — one bot per task; statuses `queued` / `running` / `waiting-review` / `done` / `failed`; each task has its own thread (a normal conversation named `crew-<bot>-<task>`). One task at a time per bot, in the order given; taking a task happens under a file lock, so the service and a terminal can never both work it. A queued task can be reassigned or cancelled. A task whose worker died (a service restart) ends `failed` and is **never run again on its own** — it may have done half of something.
- **`tolkienai task`** — `assign [--bot NAME] "…" [--run]`, `list`, `show`, `reassign`, `cancel`, `run`.
- **The chief's routing** (`tolkienai/crew/chief.py`) — explicit ("ask Wren to draft the post", `@wren …`, `Wren: …`, `--bot`, or the API) or role match (no bot named; `/task …`, `assign: …`). The chief always says which bot got the task and, for a role match, why. If no bot's role fits, the chief keeps the task and says so.
- **Results through the chief** — when a task ends the chief writes the report: who did it, the bot's answer word for word (or exactly why it failed), which tools were asked for and how each ended, and the cost. It is kept on the task, written into the conversation that asked (so the door that asked shows it), and handed to any door that is listening. Progress notes build up on the task while it works.
- **Approvals through the existing queue** — a bot's tool call goes through the same `ToolGate.execute` as the chief's. Anything outside the allowlist lands in the same approval queue; the task shows `waiting-review` until you decide. The approval card now names the bot and task that asked. Any door decides: the CLI, the web page, the app's endpoints — and Telegram, once that door is in.
- **A bot's tool list is enforced at the gate, not in its prompt.** A bot is only offered the tools it has. If it asks for another one anyway, the gate refuses, writes it to the audit log, and tells the bot to ask you. Nothing runs and you are not bothered with an approval request.
- **Per-bot token buckets** (`tolkienai/usage.py`) — every bot turn is also added to `bots.<id>` in the counter (all-time and since-reset, per brain). The chief's bucket is everything no bot spent, so the buckets always add up to the total. `tolkienai usage` and `GET /api/v1/usage` show them.
- **Per-bot brains** — a bot runs on its preferred brain, or the chief's default. If its brain is not available the task is refused with a plain message; it is never silently moved to another brain. A bot on an **abliterated** brain needs the warning confirmed for every single task (same handshake as chat); unconfirmed, nothing is queued. A bot on a **metered** brain gets a cost note when the task is handed over.
- **API** (`tolkienai/web/app.py`, written up in `docs/API-CONTRACT.md` §7): `GET /api/v1/bots`, `GET /api/v1/bots/<id>`, `POST /api/v1/bots`, `PATCH /api/v1/bots/<id>`, `POST /api/v1/bots/<id>/tasks`, `GET /api/v1/review`. Same auth, same error shape, same tailnet-only rules.
- **Service** — a crew loop that starts each free bot's next task (at most 2 bots working at once) and delivers reports. Version is now 0.5.0, so a client can tell from `/api/health` whether the crew endpoints are there.
- **Audit log** — `bot_created`, `bot_edited` (with tools before/after), `bot_removed`, `task_assigned`, `task_started`, `task_finished`, `task_reported`, `task_reassigned`, `task_cancelled`. If the log cannot be written, the bot or task change is undone.

Files changed outside `tolkienai/crew/`: `agent.py` (a turn can be taken as a bot), `tools/__init__.py` (the bot's tool limit), `approvals.py` (the card names the bot), `usage.py`, `sessions.py`, `prompts.py` (the chief's prompt is byte-for-byte unchanged — checked), `cli.py`, `web/app.py`, `service.py`, `config.py`, `paths.py`, `config.default.json`, `README.md`, `docs/API-CONTRACT.md`.

## Acceptance tests

How they were run: `python3 -m tests.test_crew_acceptance` — the real `tolkienai` command line, the real HTTP routes over a loopback socket, the real crew loop, tool gate, approval queue, sandbox and counter, in a throwaway home folder. Only the brain is a stand-in that answers from a script. The output below is that run, copied as printed (`[…]` marks where I cut repeated lines).

| # | Test (from the spec) | Result |
|---|---|---|
| 1 | Create a bot via CLI | **PASS** |
| 2 | Assign it a task; the bot completes it and the chief reports the result | **PASS** |
| 3a | A task needing approval surfaces in the queue | **PASS** |
| 3b | ✅/❌ works — from a paired device (HTTP) and from the terminal | **PASS** |
| 3c | ✅/❌ works **from Telegram** | **BLOCKED — not run.** No Telegram door in this branch (Slice 1 is unmerged). |
| 4 | Per-bot token buckets show the spend | **PASS** |
| 5 | A bot with chat-only tools cannot run a command (it asks instead) | **PASS** — see the note under the output |
| 6 | The `/api/v1/bots` + `/api/v1/review` endpoints per the spec | **PASS** |
| — | Unit tests mock the brains | **PASS** (62 new tests, no real brain, no network beyond loopback) |
| — | Live tests against the real service with a scratch home | **NOT RUN** — you ordered code + tests only, no restart, no secrets. |
| — | App acceptance items (team list, tap a bot, assign from the app, "To review" tap) | **Not in this job** — the app is the second half of the slice. Their server side is covered by 3 and 6. |

### 1. Create a bot via CLI — PASS

```
$ tolkienai bot add Wren --role "drafts blog posts" --personality "Dry wit. Short sentences." --color #d98c5f --glyph W
    Added Wren to the crew.

    [W] Wren  · id wren  · idle
        role   : drafts blog posts
        avatar : #d98c5f · glyph W
        brain  : default (gemini)
        tools  : chat-only
        tasks  : none yet · 0 thread(s)
        spent  : nothing spent since last reset
        personality :
          Dry wit. Short sentences.

    It is chat-only: it cannot run commands, touch files or read the web. If a task needs that, it will ask you instead.
    (exit 0)
$ tolkienai bot add Ada --role "android stuff" --tools commands --brain gemini
    Added Ada to the crew.

    [A] Ada  · id ada  · idle
        role   : android stuff
        avatar : #7aa2d6 · glyph A
        brain  : gemini
        tools  : commands
        tasks  : none yet · 0 thread(s)
        spent  : nothing spent since last reset

    Its tools are on the chief's leash: the approved command list runs directly, anything else waits for your yes.
    (exit 0)
$ tolkienai bot edit wren --group writing
    Changed Wren: group.
[… Wren's card again, now with "group writing" …]
    (exit 0)
$ tolkienai bot list
    The crew (2 bot(s) + the chief) · file: /tmp/tmpkyyoom9v/tmpsgypi6au/bots.json

    [T] TolkienAI  (the chief)  · idle
        role   : the chief — talks with you, hands out the work, reports back
        avatar : #6fb39f · glyph T
        brain  : default (gemini)
        tools  : files, commands, web
        tasks  : none yet · 0 thread(s)
        spent  : nothing spent since last reset
[… Wren's and Ada's cards, as above …]
    (exit 0)
bots file: bots.json (mode 0o600) holds: Wren, Ada
$ tolkienai bot remove ada --yes
    Removed Ada from the crew. Its past tasks and threads are kept.
    (exit 0)
```

### 2. Assign a task; the bot completes it; the chief reports — PASS

```
-- explicit assignment (the owner names the bot):
$ tolkienai task assign --bot wren --run "draft a post about owls"
    TolkienAI> Handing this to Wren (drafts blog posts). Task t-86eb0add. I will report back when it is done.
      · [t-86eb0add Wren] Wren started on the gemini brain

    TolkienAI> Wren (drafts blog posts) finished task t-86eb0add — “draft a post about owls”:

    Owls are quiet. They do not explain themselves. Neither will this post.

    [Wren · gemini · 110 tokens]
    (exit 0)
-- no bot named (the chief picks by role match, and says which one):
$ tolkienai task assign --run "fix the android build"
    TolkienAI> I picked Ada (android stuff) for this: its role ("android stuff") matches "android". Task t-ae2f1410. I will report back when it is done.
      · [t-ae2f1410 Ada] Ada started on the gemini brain

    TolkienAI> Ada (android stuff) finished task t-ae2f1410 — “fix the android build”:

    Build fixed: the gradle wrapper was stale.

    [Ada · gemini · 110 tokens]
    (exit 0)
$ tolkienai task list --all
    t-86eb0add  done           Wren           2026-11-13T18:37:46-0800  draft a post about owls
    t-ae2f1410  done           Ada            2026-11-13T18:37:46-0800  fix the android build
    (exit 0)
```

One brain call per task. Routing and the report call no brain.

### 3. A task needing approval surfaces in the queue, and ✅/❌ works — PASS except Telegram (BLOCKED)

```
-- ✅ from a paired device (the app's tap; the HTTP route every door shares):
> POST /api/v1/bots/ada/tasks  {"text": "make the marker file built.txt"}
< 200  {"chief": "Handing this to Ada (android stuff). Task t-28738fef. I will report back when it is done.", "task": {"id": "t-28738fef", "status": "queued"}}
> GET /api/v1/review
< 200  {"count": 1, "review": [{"id": "a-425bcf02", "status": "pending", "kind": "command", "action": "touch built.txt", "why_asked": "not one of the approved exact command forms", "agent_reason": "you asked for the marker file", "bot": "Ada", "task": {"id": "t-28738fef", "title": "make the marker file built.txt", "status": "waiting-review"}}]}
> POST /api/v1/approvals/a-425bcf02/approve  {"note": ""}
< 200  {"id": "a-425bcf02", "status": "approved", "decided_by": "node:n-c1eb12de", "action": "touch built.txt"}
   built.txt exists: True · approval a-425bcf02 is now done (spent) · task t-28738fef is done
> POST /api/v1/approvals/a-425bcf02/approve  {"note": ""}
< 409  {"ok": false, "error": "Request a-425bcf02 is already done — nothing changed.", "code": "conflict"}
-- ❌ from the terminal (tolkienai deny):
> POST /api/v1/bots/ada/tasks  {"text": "clean up the build folder"}
< 200  {"chief": "Handing this to Ada (android stuff). Task t-e07c1bf5. I will report back when it is done."}
$ tolkienai approvals
    id a-f598088d · PENDING · 9:59 left, then it counts as NO
      action : run this command line →  rm -rf build
      why it needs you : not one of the approved exact command forms
      how it would run : in a sandbox: no network, secrets and sign-in folders hidden, folder /tmp/tmpkyyoom9v/tmp7u3e5xeu/workspace, 30 s limit, runs once
      agent's stated reason (unverified) : to clean up
      asked : 2026-11-13T18:37:46-0800 · session crew-ada-t-e07c1bf5 · door crew
      asked by bot : ada · task t-e07c1bf5
      → tolkienai approve a-f598088d   |   tolkienai deny a-f598088d
    (exit 0)
$ tolkienai task list
    t-e07c1bf5  waiting-review Ada            2026-11-13T18:37:46-0800  clean up the build folder  (waiting on a-f598088d)
    (exit 0)
$ tolkienai deny a-f598088d
    DENIED a-f598088d — nothing will run:
      rm -rf build
    (exit 0)
$ tolkienai task show t-e07c1bf5
    t-e07c1bf5  done           Ada            2026-11-13T18:37:46-0800  clean up the build folder
      owner's task · given through node:n-c1eb12de · explicit — you named it · thread crew-ada-t-e07c1bf5
      2026-11-13T18:37:46-0800  queued for Ada
      2026-11-13T18:37:46-0800  Ada started
      2026-11-13T18:37:46-0800  waiting for your yes/no (a-f598088d): rm -rf build
      2026-11-13T18:37:46-0800  a-f598088d: denied — nothing ran
      2026-11-13T18:37:46-0800  run_command: denied — run command: rm -rf build
      2026-11-13T18:37:46-0800  finished

    TolkienAI> Ada (android stuff) finished task t-e07c1bf5 — “clean up the build folder”:

    You said no, so nothing was removed.

    [tool] denied   run command: rm -rf build

    [Ada · gemini · 220 tokens]
    (exit 0)
-- ❌ through the queue itself — ApprovalQueue.decide(), the one call every door's button makes.
   (The Telegram door is Slice 1 and is not in this branch, so a real Telegram tap could NOT be run.)
> POST /api/v1/bots/ada/tasks  {"text": "make third.txt"}
< 200  "Handing this to Ada (android stuff). Task t-b5f40600. I will report back when it is done."
   decide(a-78190b80, approve=False) -> denied by telegram:simulated-in-test
audit log: approvals decided = [('approved', 'node'), ('denied', 'cli'), ('denied', 'telegram')] · chain: 31 record(s), chain intact
```

The last block is **not** a Telegram test. It calls `ApprovalQueue.decide()` directly — the call every door's button makes — with a made-up `decided_by`. It shows the queue does not care which door decides. It does not show a Telegram button working.

### 4. Per-bot token buckets show the spend — PASS

```
$ tolkienai usage
    Token counter file: /tmp/tmpkyyoom9v/tmpng4pqulj/usage.json

    Since last reset (never reset):
      all brains: in 400 · out 40 · total 440 · 4 turn(s) · est. cost $0.00
      gemini: in 400 · out 40 · total 440 · 4 turn(s) · est. cost $0.00

    Per bot since last reset (the chief = everything no bot spent):
      chief: in 100 · out 10 · total 110 · 1 turn(s) · est. cost $0.00
      wren: in 200 · out 20 · total 220 · 2 turn(s) · est. cost $0.00
      ada: in 100 · out 10 · total 110 · 1 turn(s) · est. cost $0.00

    All time:
      all brains: in 400 · out 40 · total 440 · 4 turn(s) · est. cost $0.00
      bot chief: in 100 · out 10 · total 110 · 1 turn(s) · est. cost $0.00
      bot wren: in 200 · out 20 · total 220 · 2 turn(s) · est. cost $0.00
      bot ada: in 100 · out 10 · total 110 · 1 turn(s) · est. cost $0.00

    Sessions:
[… the Sessions block: one line per task thread …]
counter file, since_reset.bots: {"wren": 220, "ada": 110} · all bots + chief = 440 = the total 440
$ tolkienai bot show wren
    [W] Wren  · id wren  · idle
        role   : drafts blog posts
        avatar : #d98c5f · glyph W
        brain  : default (gemini)
        tools  : chat-only
        tasks  : 2 done · 2 thread(s)
        spent  : 220 tokens over 2 turn(s) · est. cost $0.00 since last reset
        last   : 2026-11-13T18:37:47-0800 — draft another — two
        t-8be6a9d5  done           Wren           2026-11-13T18:37:47-0800  draft a post
        t-d1f52e48  done           Wren           2026-11-13T18:37:47-0800  draft another
    (exit 0)
```

### 5. A chat-only bot cannot run a command (it asks instead) — PASS

```
The stand-in brain is scripted to ask for run_command anyway — the worst case. Wren was offered no tools:
$ tolkienai task assign --bot wren --run "save the draft to draft.txt"
    TolkienAI> Handing this to Wren (drafts blog posts). Task t-15a42fd6. I will report back when it is done.
      · [t-15a42fd6 Wren] Wren started on the gemini brain
      · [t-15a42fd6 Wren] run_command: refused — run command: touch draft.txt

    TolkienAI> Wren (drafts blog posts) finished task t-15a42fd6 — “save the draft to draft.txt”:

    I can't run commands — I'm chat-only. To save the draft I'd need this run:  touch draft.txt
    Allow me the commands tool, or have the chief do it?

    [tool] refused  run command: touch draft.txt

    Wren asked for run_command, which it is not allowed to use (its tools: chat-only) — so nothing ran. If you want it to: tolkienai bot edit wren --tools commands   — or give the task to me.

    [Wren · gemini · 220 tokens]
    (exit 0)
draft.txt exists: False · approval requests filed: 0 · audit: tool_result status=refused bot=wren not_allowed_for_bot=True
```

What this proves and what it does not. Proven: Wren was offered no tools; the stand-in brain asked for `run_command` anyway; the gate refused it; nothing ran; no approval request was filed; the refusal is in the audit log; the chief's report tells you what Wren wanted and how to allow it. Not proven: that a real brain will *phrase* the ask well. The sentence "I can't run commands…" above is the stand-in's script, not Gemini's words. The bot's prompt tells it to ask; only a real run shows how it does.

### 6. The `/api/v1/bots` + `/api/v1/review` endpoints — PASS

```
> GET /api/v1/bots
< 401  {"ok": false, "error": "This device is not paired (missing or unknown token). Pair it with a code from the server:  tolkienai pair --name NAME", "code": "unauthorized"}
> POST /api/v1/bots  {"name": "Wren", "role": "drafts blog posts", "personality": "Dry wit.", "avatar": {"color": "#d98c5f", "glyph": "W"}}
< 200  {"id": "wren", "name": "Wren", "role": "drafts blog posts", "avatar": {"color": "#d98c5f", "glyph": "W"}, "personality": "Dry wit.", "brain": null, "tools": []}
> PATCH /api/v1/bots/wren  {"group": "writing", "tools": ["read_file"]}
< 200  {"changed": ["tools", "group"], "tools": ["read_file"], "group": "writing"}
> POST /api/v1/bots/wren/tasks  {"text": "draft a post about owls", "session_id": "android-main"}
< 200  {"chief": "Handing this to Wren (drafts blog posts). Task t-0ed7d532. I will report back when it is done.", "task": {"id": "t-0ed7d532", "status": "queued", "bot": "wren", "thread": "crew-wren-t-0ed7d532"}}
> GET /api/v1/bots
< 200  {"bots": [{"id": "chief", "name": "TolkienAI", "role": "the chief — talks with you, hands out the work, reports back", "avatar": {"color": "#6fb39f", "glyph": "T"}, "status": "idle", "thread_count": 0, "last_activity": null}, {"id": "wren", "name": "Wren", "role": "drafts blog posts", "avatar": {"color": "#d98c5f", "glyph": "W"}, "status": "idle", "thread_count": 1, "last_activity": "draft a post about owls — Owls are quiet. Here is your post."}], "review_count": 0}
> GET /api/v1/bots/wren
< 200  {"bot": {"id": "wren", "name": "Wren", "role": "drafts blog posts", "avatar": {"color": "#d98c5f", "glyph": "W"}, "status": "idle", "thread_count": 1, "last_activity": "draft a post about owls — Owls are quiet. Here is your post."}, "threads": [{"id": "crew-wren-t-0ed7d532", "title": "draft a post about owls", "created_at": "2026-11-13T18:37:47-0800", "task_count": 1, "status": "done", "updated_at": "2026-11-13T18:37:47-0800", "last_task_id": "t-0ed7d532", "preview": "Owls are quiet. Here is your post."}], "tasks": [{"id": "t-0ed7d532", "status": "done", "title": "draft a post about owls", "result": "Owls are quiet. Here is your post.", "total_tokens": 110}]}
> GET /api/v1/chat/history?session_id=android-main
< 200  [{"role": "assistant", "kind": "crew_report", "bot": "wren", "text": "Wren (drafts blog posts) finished task t-0ed7d532 — “draft a post about owls”:\n\nOwls are quiet. Here is your post.\n\n[Wren · gemini · 110 tokens]"}]
> GET /api/v1/review
< 200  {"ok": true, "count": 0, "review": []}
> GET /api/v1/bots/nobody
< 404  {"ok": false, "error": "There is no bot called 'nobody'. The crew: TolkienAI, Wren.", "code": "not_found"}
```

### The whole suite

```
$ python3 -m unittest discover -s tests
[235 dots, one per passing test]
----------------------------------------------------------------------
Ran 235 tests in 36.908s

OK
```

173 of those are the earlier slices' tests, unchanged and passing. On this machine none are skipped (the sandbox tests run here).

## Dependencies added

**None.** Standard library only (`re`, `time`, `threading`, `unicodedata`, `json`, `os`, `secrets`, `getpass`, `pathlib`, `typing`). No licence to state. All code is original; nothing was copied from MausBot, Hermes or anywhere else. The bot names in the tests (Wren, Ada, Finch) are made up — "Wren" is the spec's own example — and none are shipped as bots.

## Deviations from the spec, and why

**Not built (and why):**

1. **The extensible brain registry** (the spec's "Brains" section: adapter types, `openai-compatible`, `radium`, `anthropic-api`). It is not in the build order you gave me, which lists bots, tasks, routing, results, approvals, buckets and the endpoints. A bot's preferred brain is one of the brains that exist today (`gemini`, `chatgpt`). The abliterated warning and the metered-cost note are wired for bots already, so a new brain plugs in without touching the crew.
2. **Skills** (the spec lists "Skills: install/list/run, per-bot skill sets" under the crew slice's bot panel). Not in the build order either — and see the PLAN.md disagreement below.
3. **`DELETE` a bot, reassign and cancel over the API.** The spec's endpoint list does not have them, so they are terminal-only (`tolkienai bot remove`, `tolkienai task reassign | cancel`). The app slice will want them; say the word.
4. **Bots talking to each other, `@everyone`, departments.** Out of v1 by the spec.

**Built differently, or my own calls — confirm or change:**

5. **Role match is a word match, not a brain call.** The chief compares the task's words with each bot's role (role counts double, name and group break ties, then the less busy bot). It costs no tokens and gives the same answer every time, but it only matches words: "fix the build" will not find a bot whose role is "android stuff". Then the chief keeps the task and says so.
6. **The chief's report is assembled, not written by a brain.** The bot's answer is passed on word for word with a header and the cost. A brain-written summary would cost a second call per task and could misstate the result.
7. **`waiting-review` means "waiting for your yes/no on an approval".** The spec does not define it. I did not build a separate "review the result before it counts as done" step.
8. **A denied or expired approval does not fail the task.** The bot is told no and answers accordingly; the task ends `done` with the denial shown in the report. `failed` is for a brain error, a crash, a cancelled task or a dead worker.
9. **At most 2 bots work at once** (`crew.max_tasks_running`, 1–4). The spec says one task per bot; the cap across bots is mine, because every bot spends the same subscriptions.
10. **Which device may do what:** listing bots and assigning tasks need the `chat` capability; creating/editing bots and reading `/review` need `approvals`. The spec says "owner only, paired device" and names no capability.
11. **Extra fields and one extra behaviour in the API**, all written up in `docs/API-CONTRACT.md` §7: a bot `group`; `session_id` / `thread` / `delegate` / `confirm_warning` on the tasks endpoint; `review_count` on the list; `crew` in status; `bots` in usage; and **chat with the chief now recognises "ask Wren to …"** and answers with the hand-over instead of calling a brain. That last one changes `POST /api/v1/chat` for messages that name a bot (it only triggers when a bot of that name exists). Switch: `crew.chat_routing: false`.
12. **Creates return `200`, not `201`** — the existing contract uses 200 everywhere.
13. **The chief can be given a task** like any bot, and only its avatar and group can be edited.
14. **A bot on the ChatGPT brain is chat-only whatever tools you give it.** That brain (the Codex CLI route) cannot call tools in this build. Only Gemini can.
15. **Three small changes to the core turn**, each covered by tests: a turn can carry a bot; back-to-back messages from the same side are joined before they go to the brain (the chief's report follows its own earlier reply); `session_id`s starting `crew-` are refused on the plain chat endpoint, so a bot's thread is never answered by the chief by accident.

**Where the spec and PLAN.md disagree** (the plan wins; flagging as asked):

- PLAN.md says "no self-writing skills, no plugin marketplace"; the spec wants a skills system. Not built. Needs your ruling before anyone builds it.
- PLAN.md and the standing rules say $0, no paid APIs, ever; the spec lists an `anthropic-api` brain (paid, metered). Not built. Same.
- PLAN.md does not mention the crew slice at all (its build order stops at Slice 5 + add-ons). Muse may want to add it.
- `SPEC.md` in the repo is an older copy of PLAN.md (it lacks the Nov 11 Dell section). And the MASTER PREAMBLE in `docs/PROMPTS.md` says secrets live in `/home/errin/tolkienai/secrets.env`; they actually live in `~/.tolkienai/secrets.env`. Neither was changed.

**One thing I did that left a trace:** early on I tried the new CLI by hand against a throwaway home folder. The data went to the throwaway folder, but the program's log is always `logs/tolkienai.log` in the repo, so four event lines (`bot_created` ×2, `bot_edited`, `task_assigned`, at 18:26) from that try-out sit in the live log among the service's own lines. No message text, no secrets; the file is git-ignored. I did not edit the log to remove them. Every later run went through the test rig, which does not write there.

## What you need to do next

1. **Decide whether this merges.** Nothing merges without your tap. If yes: merge `slice-crew` into `main`, then restart the service (`systemctl --user restart tolkienai`) — that restart is yours to order; I have not done it. After it, `/api/health` says 0.5.0.
2. **Until then, decide about the checkout** (item 3 in the summary): leave the folder on `slice-crew`, or `git checkout main` so a surprise restart cannot bring this code up early.
3. **Make your first bot**, once merged: `tolkienai bot add <name> --role "…"`. There are none until you make them (open decision 2 in the spec — I built "empty").
4. **A real-brain run.** One short task per brain on a scratch home would show how the bots actually speak and whether "it asks instead" reads well. It spends a few free-tier tokens, so it needs your say-so.
5. **Telegram.** When Slice 1 merges, its door needs two things to finish item 3c: its ✅/❌ buttons call `ApprovalQueue.decide()` (as its own design already says), and it adds one listener to `Crew.listeners` so reports and "waiting for your yes/no" notices are pushed to you. Slice 1 and this slice both edit `cli.py`, `service.py` and `config.default.json`, so expect a small merge to resolve. Then run a real tap.
6. **Rule on the open decisions** the spec lists (I took its defaults): one task at a time per bot — built; per-bot brain preference — built, optional; starter bots — none; Grok Bot, computer use, the Claude API key — untouched.
7. **`PLAN.md` and `slice-crew-spec.md`**: commit them or keep them out of git — yours or Muse's call.

*Dreamed by Tolkien · Coded by Muse & Claude.*
