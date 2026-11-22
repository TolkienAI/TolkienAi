# TolkienAI — Claude Code prompt pack

*Composed Nov 8, 2026. Owner: Errin Tolkien. Spec: `PLAN.md` in this folder — the plan wins any argument with these prompts.*
*How to use: paste the MASTER PREAMBLE at the start of every Claude Code session for this project, then the one prompt for the slice you're building. One slice per session. Errin starts sessions; nothing here runs itself.*

---

## MASTER PREAMBLE (paste first, every session)

```
You are building TolkienAI, a personal AI agent owned by Errin Tolkien ("Dreamed by Tolkien · Coded by Muse & Claude"). Before writing anything, read ~/workspace/errand-god/PLAN.md (also copied into the repo as SPEC.md) — it is the spec and it outranks this prompt.

Standing rules, no exceptions:
- The code lives on Errin's server ("hermes", Debian 13, user errin, Tailscale 203.0.113.10) in /home/errin/tolkienai, a git repo. The service runs there. Work via SSH from this Dell; the server copy is the source of truth.
- Python 3, systemd USER service (linger is on), tailnet-only networking. No port is ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases, ever. Brains are the owner's existing ChatGPT subscription (Codex OAuth route, NOT the billed OpenAI API) and the free Gemini API tier.
- License discipline: dependencies must be MIT / BSD / Apache-2.0. If a dependency is copyleft, unclear, or missing a license, STOP and flag it in your report instead of adding it. (Owner may sell this someday; provenance must stay clean. All code you write is original — never copy code from MausBot or the Hermes desktop app.)
- Secrets never pass through chat and never get committed. Keys/tokens live only in /home/errin/tolkienai/secrets.env (chmod 600) on the server, which the owner fills in himself on that machine.
- Non-negotiables from the spec: the live token counter for ALL brains, and the abliterated-brain warning system, are core architecture, not features to add later.
- Behaviour rails from the spec: never confidently invent an identification for an input that can't be read clearly (say it's unclear and ask); the owner sets the agent's scope — it never refuses the owner on scope grounds, and the scope pivot applies only to strangers on guest doors; long-form drafting routes to the ChatGPT/Gemini brains, not to Muse's metered turns, and never to hijacked third-party support bots.
- One slice per session. When the slice's acceptance tests pass, STOP: commit, write the report described in the slice prompt, and wait. Do not start the next slice.
- If a step needs the owner's hands (a sign-in, a key paste, a ✅ tap), say exactly which screen and which field, then wait.
- Report format at the end of every session: what was built · acceptance test results (pass/fail each, with output) · every dependency added + its license · anything that deviates from SPEC.md and why · what the owner needs to do next, if anything.
```

---

## PROMPT 0 — Recon: spec the Hermes connection protocol (read-only)

```
[MASTER PREAMBLE first]

Your job this session is RESEARCH ONLY. No building, no modifying anything outside this repo's docs folder.

Goal: produce /home/errin/tolkienai/docs/PROTOCOL.md — a precise spec of how the Hermes Agent backend ("hermes serve", v0.23.0) exposes itself to clients, so TolkienAI's web face can be designed against facts.

Sources, in this order:
1. The Hermes Agent source on the server at /home/errin/.hermes/hermes-agent (MIT-licensed; reading is licensed). Find the serve/dashboard implementation. Document: the REST endpoints the dashboard uses (paths, methods, payload shapes), the WebSocket channel (URL, message/event types for chat send/receive, streaming, status), how the session token is presented (header name, handshake), and what /api/status returns.
2. The Hermes desktop app on this Dell (Microsoft Store package NousResearchInc.HermesAgent, app.asar under its WindowsApps resources). Unpack a COPY into a scratch folder and READ ONLY. Confirm which endpoints the official client actually calls for: connecting, sending a chat message, receiving streamed replies, listing sessions/profiles. Note anything the client does that the source doesn't explain. Do not copy code out of the asar — behavior and endpoint shapes only.
3. Known client bugs (context, from the owner's bug report at ~/workspace/your_files/hermes-desktop-app-bug-report.md): read it so your spec notes where the official client's behavior DIVERGES from the backend's actual protocol (e.g. its OAuth misdetection, its SSH bootstrap scripts).

Acceptance: PROTOCOL.md exists, covers REST + WebSocket + auth handshake with concrete paths and payload examples taken from the source, and ends with a short section: "What TolkienAI's web face should reuse from this shape, and what it should do differently."
Report per the master format. Flag every place the source and the asar disagreed.
```

---

## PROMPT S0 — Slice 0: it lives (service + both brains + token counter)

```
[MASTER PREAMBLE first]

Build Slice 0 from SPEC.md: the skeleton everything else hangs on.

Deliverables:
1. Repo + package layout at /home/errin/tolkienai: agent core, a `brains/` package with a Brain interface (send message → streamed reply + usage), config loader, secrets loader, structured log file.
2. TWO brain implementations behind that interface:
   a. Gemini free API (HTTPS, key from secrets.env — if the key isn't there yet, build everything and leave a precise note of the owner's one step).
   b. ChatGPT subscription via the Codex OAuth route. Investigate the clean supported path on this machine FIRST (the Hermes source on this box implements it — read how; the official Muse as a subprocess with its own on-machine login is the other candidate). Implement the cleanest one. If NEITHER is clean, build the interface + a stub and put the decision in your report — do not hack around an auth wall, and never ask the owner to paste a token into chat.
3. A systemd user service `tolkienai.service`: starts at boot, Restart=on-failure, logs to the repo's log dir.
4. A minimal local test chat: a CLI entry point (`tolkienai test-chat`) the owner can run on the server to talk to either brain, switchable by a flag.
5. THE TOKEN COUNTER, from line one: every brain call records input/output/total tokens per turn and per session, stored in a plain JSON file the owner can open, printed after every test-chat reply. Estimated cost field exists and is $0.00 for these two brains.

Acceptance tests (run them, show output):
- Service survives `systemctl --user restart tolkienai` and comes back healthy.
- Test chat: Gemini answers "What is 2+2?" (or, if the key step is pending, the report says so and this test is marked BLOCKED-ON-OWNER, not passed).
- Test chat: ChatGPT-sub brain answers the same (or the auth decision is escalated per above).
- Token counter increments correctly across two turns and a service restart (session totals persist).
Commit + report per the master format.
```

---

## PROMPT S1 — Slice 1: Telegram door

```
[MASTER PREAMBLE first]

Build Slice 1 from SPEC.md: the Telegram door.

Context: the owner will create a NEW bot with BotFather for TolkienAI and paste its token into secrets.env ON THE INSPIRON himself — build everything so the token is the only missing piece, and tell him the exact BotFather steps in your report.

Deliverables:
1. Telegram polling service inside the main service (no webhooks — nothing public). Long-polling only.
2. Allowlist: only the owner's Telegram user ID (config value, set at first pairing) gets answers. First /start from an unknown ID triggers a pairing flow: the bot shows a one-time pairing code in the server log + test chat; owner confirms; ID is locked in. Everyone else: silence, logged.
3. Messages route to the currently selected brain; brain switching by /brain command; /usage replies with the token counter (per-turn + session + per-brain totals).
4. Replies stream/edit progressively if the brain streams; long replies split cleanly.

Acceptance tests:
- From the owner's account: a question gets a correct brain answer on Telegram.
- /brain switches brains and the next answer comes from the other one.
- /usage numbers match the counter file.
- A message from a non-allowlisted ID (owner can test with any second account, or simulate in code) gets silence and a log line.
Commit + report per the master format.
```

---

## PROMPT S2 — Slice 2: hands (files + allowlisted commands + ✅ approvals)

```
[MASTER PREAMBLE first]

Build Slice 2 from SPEC.md: tools, on their leash. ASSUME STRICT MODE (owner's open decision; strict is the default until he loosens it).

Deliverables:
1. Tool layer the brain can call: 
   - files: read/write/list ONLY inside /home/errin/tolkienai/workspace (jail enforced in code, with path traversal tests).
   - commands: run ONLY an allowlist stored in a config file the owner can read (seed it with harmless status commands: df, free, uptime, systemctl --user status, ls). Everything else is "ask first."
   - web fetch: GET a URL, return readable text. Read-only; no forms, no logins, no POST.
2. Approval flow: any non-allowlisted command, any file delete, any install, any service change → the agent sends a Telegram message with ✅/❌ inline buttons describing the EXACT action (full command line, full path). No tap = no action. Timeout 10 minutes = no. Every request and decision is written to the audit log (see 3).
3. Audit log page data: an append-only log file (JSON lines) of every tool call, approval, and result — the web face will render it in Slice 3; this slice just writes it correctly.

Acceptance tests:
- Ask for a file inside the jail: works. Ask for /etc/passwd: refused, logged.
- Ask it to run `df -h`: runs (allowlisted). Ask it to run `rm -rf` on anything or install a package: approval request arrives on Telegram with the exact command; ❌ → nothing runs; ✅ on a harmless test command → runs once, both decisions logged.
- Fetch a public web page: text returned. Attempt a POST/login flow: refused by design.
Commit + report per the master format.
```

---

## PROMPT S3 — Slice 3: face (the web page)

```
[MASTER PREAMBLE first]

Build Slice 3 from SPEC.md: the web face — this is the owner's main window; he's a visual person and hates configuring by text. Design for that.

Deliverables (served by the agent itself, tailnet-only, bound so only tailnet/loopback clients can reach it — mirror the pattern that works for the Hermes dashboard: reachable at the server's Tailscale address; document the exact URL in your report):
1. Chat page: talk to the agent, brain switcher as a visible dropdown, token counter ALWAYS visible (this turn / session / per brain, cost estimate where metered).
2. Settings page: real form fields and buttons — default brain, command allowlist editor, approval timeout, reminder defaults. Saving writes the config file; no YAML editing by hand, ever.
3. Memory viewer: the plain .md memory files rendered readable, editable in the page (Slice 4 creates the content; this slice renders the files if present).
4. Audit log page: the Slice 2 log, newest first, filterable by type.
5. Status strip: service up/down, brains reachable or not, current brain, watch-door status (Slice 5; show "not built yet" until then).

Acceptance tests:
- From the laptop browser at the tailnet URL: chat round-trip works, switching brain in the dropdown changes who answers, counter on screen matches the counter file.
- Change a setting in the form → restart service → setting persisted.
- Page refuses connections from a non-tailnet interface (test from loopback vs LAN interface and show the result).
Commit + report per the master format.
```

---

## PROMPT S4 — Slice 4: habits (memory + reminders)

```
[MASTER PREAMBLE first]

Build Slice 4 from SPEC.md: persistent memory and reminders.

Deliverables:
1. Memory: plain Markdown files in /home/errin/tolkienai/memory/ (facts.md, people.md, preferences.md — seed empty with headers). The brain gets relevant memory injected at conversation start (simple keyword/section match is fine for v1 — no embeddings, no vector DB). When the owner says "remember X", the agent appends it to the right file and confirms what it wrote and where. The owner can edit these files by hand (page or editor) and the agent respects the file as truth.
2. Reminders: natural-language ("remind me Tuesday 10:41am to cancel Nitro") → stored in reminders.json with the parsed time shown back for confirmation before saving. A scheduler inside the service fires them as Telegram messages. Web page lists them with delete buttons (render into Slice 3's UI). Missed-while-down reminders fire on next start with a "late" note, never silently dropped.

Acceptance tests:
- "Remember that Beth's birthday is November 29" → appears in the right file; new conversation: agent knows it.
- Set a reminder 2 minutes out → fires on Telegram on time, marked fired in the list.
- Restart the service with a reminder pending → still fires.
Commit + report per the master format.
```

---

## PROMPT S5 — Slice 5: the watch door (Wear OS — WANTED, Errin Nov 8)

```
[MASTER PREAMBLE first]

Build Slice 5 from SPEC.md: TolkienAI on the owner's Wear OS watch. Owner's stack note: he builds Wear OS apps already (WristLab) — standard Kotlin/Jetpack Compose for Wear OS is home turf.

Shape (from the spec's feasibility section):
- A tiny Wear OS app (working package name: com.tolkienai.watch — flag it if you'd choose otherwise): one big mic button + a Tile. Tap → watch speech-to-text → text goes to the phone.
- Phone relay: watches have no proper Tailscale client, so the watch talks to the phone (Wear Data Layer / message API) and a minimal Android phone companion (or the watch on home Wi-Fi hitting the tailnet address directly — implement the phone relay as primary; direct-Wi-Fi as a fallback if it's clean) forwards to the agent's API on the server (Tailscale address, token-authenticated with a per-device token the owner approves from the web face).
- Agent side: a /api/watch endpoint: accepts text, runs it through the current brain WITH the owner's memory context, returns text. Watch speaks the reply with TTS and shows it as text.
- The watch is a DOOR, not a brain: no tools run from watch-originated requests in v1 except read-only memory/reminder lookups. Anything needing approval still goes to Telegram.
- Honest limit, state it in your report: this does not and cannot replace Gemini as the watch's built-in long-press assistant (Google locks that role). It's an app the owner opens.

Acceptance tests:
- From the watch: "What's on my reminders?" → spoken + on-screen answer pulled from real data.
- From the watch: a general question → brain answer spoken back.
- Kill the phone's Bluetooth → the failure is graceful (clear message, no hang).
- Agent log shows the watch request with its device token; a request with a bad token is refused and logged.
Commit + report per the master format.
```

---

## PROMPT A — Add-on (ONLY when Errin says so): abliterated brains + the warning system

```
[MASTER PREAMBLE first]

Build the abliterated add-on from SPEC.md. This prompt is void unless the owner explicitly ordered it in this session.

Deliverables:
1. Two new brain plugs behind the existing Brain interface: (a) NanoGPT abliterated (OpenAI-compatible endpoint; key in secrets.env; model selectable, default abliterated-model-large-v2), (b) local LM Studio abliterated on the Dell over Tailscale (endpoint configurable; $0/token).
2. THE WARNING SYSTEM — verbatim from the spec, not a paraphrase:
   - EVERY selection of an abliterated brain first shows the warning and requires an explicit confirming tap (Telegram button / web button) before any prompt is sent: "Abliterated brain selected. NOT for long runs — metered / heavy context can burn NanoGPT balance fast (one MausBot turn used 1.28M input tokens), local runs are slow. Short jobs only."
   - While active, re-show a short warning every 15 minutes of active use AND every 10 turns AND every 100k tokens — whichever comes first — on the active door.
   - Every reminder carries a one-tap "switch back" button to the previous non-abliterated brain.
   - If the warning cannot be shown on a door, that door cannot use an abliterated brain at all.
3. Cost counter for NanoGPT: per-token rates in config, estimated $ shown live next to the token counter whenever a metered brain is active.

Acceptance tests:
- Select NanoGPT abliterated → warning appears, nothing is sent until confirm.
- Run turns until a reminder threshold (simulate token counts if needed) → reminder + switch-back button appear.
- Switch back works in one tap; counter shows the session's estimated cost.
Commit + report per the master format.
```

---

*End of pack. If a prompt and the plan ever disagree, the plan wins — and flag the disagreement to Errin.*
