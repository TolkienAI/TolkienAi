# TolkienAI — v1 Plan
### A personal agent of your own, built lean, run free
*Name FINAL (Errin, Nov 8 evening): **TolkienAI**. ("Errand God" was the placeholder; the Hermes gateway's Telegram bot @palantir_post_bot still carries the "Hermes, Errand God" display name — that's the stopgap Hermes, not this. TolkienAI gets its own Telegram bot when Slice 1 is built.)*

---

## What this is

A small agent program that lives on the server (hermes), answers you on Telegram and on a simple web page, remembers things in plain text files, and can run a short list of approved tools on that machine. You direct it; Claude Code writes the code (Errin's call, Nov 8) from this plan; Muse keeps this plan/spec updated. It runs on brains you already pay for / free tiers — no new subscription.

**What it is not:** a Hermes clone. No 25 chat platforms, no plugin marketplace, no self-writing skills, no desktop app. Every feature that caused today's friction simply doesn't exist in it.

## Why yours beats borrowed, for you

- **$0 extra/month.** Brains = ChatGPT via your existing sub + Gemini free API tier, both included from v1. No new subscription. The only metered option is the optional abliterated plug (below), and it's walled off behind warnings + a live token counter.
- **Visual config.** Settings are a web page with fields and buttons — not terminal wizards, not YAML.
- **Nothing between you and it that you don't own.** If it breaks, we read our own code and fix it. No waiting on a vendor's buggy release.
- **Private by shape.** It only exists on your tailnet, only listens to you, secrets never leave the server.

## The shape of it

```
        Telegram (your Pixel)  ──┐
                                 ├──►  ERRAND GOD  (Python, on the server)
        Web page (laptop browser) ─┘        │
                                          ├── Brains (swappable dropdown): ChatGPT sub · Gemini free · [Abliterated — opt-in, warned]
                                          ├── Tools: files · commands · web fetch · memory · reminders
                                          ├── Token counter: live in/out/total per turn + per session, always visible
                                          └── Memory: plain .md files you can read yourself
```

Watch (Slice 5 — wanted, Errin Nov 8) ──► phone relay ──┘  (see Watch door, below)

One program, one service (systemd — same pattern as the Hermes server and Syncthing, starts at boot, restarts itself if it falls over).

## The brains — BOTH in v1 (Errin, Nov 8)

Changing brain is a settings-page / Telegram dropdown, not a rebuild. The brain is a plug, not a foundation.

1. **ChatGPT — via your existing subscription (Codex OAuth).** Same "Sign in with ChatGPT" route Hermes already uses, verified on the server (provider openai-codex, gpt-6.1-sol). NOT the OpenAI API — that bills per-token separately and your sub doesn't fund it. Secrets/OAuth live in a secrets file on the server only.
2. **Gemini — free AI Studio API tier.** You make the key once in your browser (2 minutes, no card), pasted only on the server. NOTE: your Gemini Pro *subscription* cannot be plugged in — Google offers no supported third-party route for it (app/Antigravity only). This free API route gives the same Gemini models at $0 anyway.

### Add-on plug: Abliterated brains — only when you add them (Errin, Nov 8)

A settings option to add, later and only on your explicit say-so:
- **NanoGPT abliterated** — e.g. abliterated-model-large-v2, R1-Distill-Llama-70B-abliterated
- **Local LM Studio abliterated** — Abliterated Llama 3.1 8B / 3.2 3B on the Dell over Tailscale ($0 per token, slower)

**⚠️ Warning system — required, baked in, not optional:**
- **Every single time** an abliterated brain is selected, Errand God must show the warning first and require a confirming tap before it answers anything: *"Abliterated brain selected. NOT for long runs — metered / heavy context can burn NanoGPT balance fast (one MausBot turn used 1.28M input tokens), local runs are slow. Short jobs only."*
- **Periodic reminders while it's active:** re-show a short version of that warning every 15 minutes of active use AND every 10 turns AND every 100k tokens — whichever comes first — in Telegram and on the web page.
- **Auto-nudge to switch back:** when a reminder fires, offer a one-tap "switch back to ChatGPT / Gemini" button.
- No silent abliterated sessions. If the warning can't be shown, the brain can't be used.

### Active token counter — required for ALL brains (Errin, Nov 8)

- **Live counter always visible** on the web page, and appended to replies on Telegram on request / at each reminder.
- Shows, per brain: input tokens, output tokens, total for this turn, total for this session, and total since last reset.
- For metered brains (NanoGPT abliterated): also show an estimated cost from the counter so spend is never a surprise.
- Counter resets are Errin's manual button only — no auto-reset hiding usage.

## Tools in v1 (and the leash they're on)

| Tool | What it does | Leash |
|---|---|---|
| Files | Read/write inside its own workspace folder | Can't leave that folder. Ever. |
| Commands | Run shell commands on the server | Allowlist only (things like `ls`, `df`, service status). Anything else needs your ✅ tap in Telegram first. |
| Web fetch | Read a web page you link it | Read-only. It cannot post, buy, or log in anywhere. |
| Memory | Save/recall facts to its .md files | You can open and edit the same files yourself. |
| Reminders | "Remind me at 7" style jobs | Stored in a list you can see and delete on the web page. |
| Notify | Send you a Telegram message on its own | Only to you. |

Destructive actions (delete, install, change a service) always require your ✅ tap on a Telegram button — visual, one thumb-press, no typing.

## Working on the Dell from the server (Errin, Nov 11 — "it needs to have all the features")

TolkienAI lives on the server, but it works on the Dell too — the bridge is real and verified, not a plan:

- **The bridge (LIVE Nov 11, 2026):** hermes has its own ed25519 SSH key (`~/.ssh/id_ed25519`, comment `errin@hermes`), authorized on the Dell. Verified: hermes SSHes to the Dell over Tailscale (`suckd@203.0.113.12`) and runs commands. Files move both ways through the Syncthing `sync` folder.
- **Headless by default:** SSH commands run in session 0 — invisible to Errin, no GUI. That's right for diagnostics, file work, installs, service checks.
- **The session-1 trick (for anything he must SEE):** to open a GUI app on his screen or do anything on the visible desktop, register a one-shot scheduled task with a `LogonType Interactive` principal for suckd, start it, verify the process shows SessionId 1, then unregister the task. Never `schtasks.exe /Create /IT` — it queues and never runs, and its `/TR` is capped at 261 chars; put scripts in the Syncthing folder and reference them with `-File`. In session 1, SSH must be Git's `C:\Program Files\Git\usr\bin\ssh.exe` (bare `ssh` resolves to the broken Downloads standalone; System32 has no ssh.exe there).
- **ffmpeg rule:** a screen recording is stopped with Ctrl+C sent to its console via the session-1 PowerShell helper (AttachConsole → GenerateConsoleCtrlEvent) — killing ffmpeg breaks the mp4 (no moov atom).
- **Leash:** same as commands — allowlisted diagnostics run free; anything that changes the Dell or appears on his screen needs his ✅ tap first. GUI work is never silent: he watches it happen, which is itself the check.
- This is the Dell half of Tech Support Mode (diagnose from the server, fix on the Dell). The fix half — restore point first, per-fix approval, official tools/Defender for malware, plain-English log, kill switch — is designed, not built yet.

## Your doors

1. **Telegram** — @errandgod_bot, locked to your Telegram ID only. First message pairs it; strangers get silence.
2. **Web page** — chat + settings + memory viewer + reminder list, at a tailnet address (same trick we set up for the Hermes dashboard today). Works from the laptop browser and your Pixel browser.

### Public try-it messaging door — swappable by design (named slice, added Nov 9, 2026)

Separate from the private doors above: a public face so *other people* can try TolkienAI and ask it questions (Errin's ask, Nov 9). The door is a socket, not a commitment — the agent core never changes when the door changes. The public door is sandboxed apart from Errin's private agent: no access to his memory, files, tools, or approvals.

- **Door 1 — Telegram (day one).** A dedicated public bot on the official Telegram Bot API. Free, official, works the day it's built: people tap a link and they're talking to the try-it agent.
- **Door 2 — a real phone number (later, swap-in).** A carrier API number (Twilio-class, or Telnyx / Plivo in the same class): roughly $1.15/mo for the number plus under 1¢ per text at small volume. Webhook in, agent answers, webhook out. Standing it up for public texting needs toll-free verification / A2P registration — that paperwork and signature are Errin's step. The slice builds the socket now; the number plugs in when he wants it.
- **NOT Google Voice. NOT TextNow.** Neither has a legitimate API: Google Voice offers no messaging API at all and its Acceptable Use Policy bars automation workarounds; TextNow has no official public API — only reverse-engineered libraries that violate its terms and risk account suspension. Bolting the public face onto a terms-violating workaround breaks this project's clean-provenance / sellable-later rule (see below), so both are excluded by design, permanently.

## Phase 0 — Recon (added Nov 8 evening, Errin's order)

Before building: learn how the borrowed stack actually talks, so TolkienAI is designed from facts, not guesses.

1. **Read the Hermes backend source** (MIT-licensed, already on the server at ~/.hermes/hermes-agent) and spec how `hermes serve` exposes its API: REST endpoints, WebSocket events, session-token handshake. This is the clean source — read it first.
2. **One read-only pass over the Hermes desktop app** on the Dell (Electron asar — unpack, read, no modification) to confirm how the official client calls that API. Also sharpens the bug report being sent to Nous.
3. **Deliverable: PROTOCOL.md** in this folder — the connection spec. Uses: TolkienAI's web face can mirror the real dashboard's shape, and if we ever want TolkienAI to talk to a Hermes backend during transition, the door is documented.

Clean-room rule for all recon: read to understand behavior and protocols; **no code is copied** out of the desktop app or MausBot. Hermes source is MIT — reading it is explicitly licensed; anything borrowed from it gets attribution in the repo.

## Build order — five slices, each usable on its own

| Slice | What you get | Rough size |
|---|---|---|
| 0 | It lives: service running on the server, BOTH brains (ChatGPT sub + Gemini free) answering in a test chat, live token counter on | One session |
| 1 | Telegram door: you can message it from your phone, it answers | One session |
| 2 | Hands: files + allowlisted commands, with ✅-tap approvals | One–two sessions |
| 3 | Face: the web page — chat, settings, memory viewer | One–two sessions |
| 4 | Habits: persistent memory + reminders that fire on Telegram | One session |
| 5 | **Watch door (WANTED — Errin, Nov 8): Wear OS integration.** Ask from your watch, answer spoken back (see Watch door, below) | One–two sessions |
| Add-on | Dell tools: run commands on the Dell over the SSH bridge (live Nov 11), plus the session-1 trick for GUI work on his screen — ✅ tap for anything visible or changing | When Errin says build it |
| Add-on | Public try-it messaging door (added Nov 9): swappable door socket — Door 1 Telegram public bot (official Bot API, free); Door 2 carrier API number later (Twilio-class / Telnyx / Plivo). No Google Voice, no TextNow — no legitimate API, terms risk, breaks clean provenance | When Errin says build it |
| Add-on | Abliterated plug: add NanoGPT / local abliterated brains + full warning system + cost counter | When Errin says add it |

Stop after any slice and you still have a working thing. No slice starts without me flagging what it'll cost against your weekly Muse limit first. Builder is Claude Code (Errin, Nov 8) — this plan is its spec.

## Your jobs vs my jobs

**Yours (minutes, one time):** make the free Gemini key in your browser · finish the @BotFather bot you started · ChatGPT sign-in on the server (already done for Hermes — reuse/check) · tap ✅/❌ when it asks · tell me / Claude Code what feels wrong when you use it.
**Claude Code's:** write the code from this plan, install it, set up the service, test each slice.
**Muse's:** keep this plan/spec current, hold the decisions and safety rails, review slices against the plan before you rely on them.

## Safety rails baked in from line one

- Tailnet-only. Nothing it serves can be reached from the open internet.
- One allowed human: you. Everyone else is ignored by default.
- Secrets in one file on the server, readable only by the agent's own user.
- It can read the web but cannot act on the web — no accounts, no posts, no purchases.
- Full log on the web page: every command it ran, every file it touched. Nothing silent.

## Behaviour rails (added Nov 9, from Errin's two screenshots)

- **No confident invention:** if an input (image, file, screenshot, garbled text) can't be read clearly, TolkienAI says so plainly and asks — it never confidently names/guesses what a thing is. (The "ASCII Mona Lisa" lesson.)
- **Scope pivot (guests only — NEVER the owner):** the owner sets scope — the chief's job is what he tells it it is, so it never refuses him on scope grounds; writing, essays, long answers, any genre or length are all in scope for him. The pivot survives only for strangers on guest doors: off-scope asks there get a short refusal + a pivot back to what the door can do. (Nov 13 correction: the old rail named the job narrowly for everyone, and the chief refused the owner's own 15-paragraph essay as "outside my job". Pepper's trick was built for deflecting strangers — the chief's only user is the owner.)
- **Drafting offload:** long-form writing defaults to the ChatGPT/Gemini brains (already paid/free), with Muse reviewing — never burn Muse's weekly limit on bulk drafting. Hijacking third-party support bots (Pepper-style) for free labour is NOT used: not ours, terms risk, weak models, no API, breaks clean provenance.

## Sellable-later rule (Errin, Nov 8 — "maybe I can sell it after; mostly I just want TolkienAI to be a reality")

Built personal-first, but the sell door stays open by construction:
- **Permissive licenses only** (MIT / BSD / Apache-2.0) for every dependency — anything copyleft or unclear gets flagged before it goes in.
- **Clean provenance:** all code original to this project (plus attributed MIT reading). Nothing lifted from MausBot or the Hermes desktop app — that's both the legal line and Errin's own "non-sketchy" standard.
- Secrets, tokens, and Errin's data live outside the code, so a future public version never carries his life inside it.

## Decisions

1. **Name** — RESOLVED Nov 8 evening: **TolkienAI**. ("Errand God" retired as the project name.)
2. **First brain** — RESOLVED Nov 8: BOTH. ChatGPT sub (Codex OAuth) + Gemini free API in v1, swappable. Gemini Pro sub itself has no supported API route. Abliterated = add-on plug only, with the warning system + token counter above.
3. **Watch integration** — RESOLVED Nov 8 evening: WANTED. Slice 5, sequenced after the core doors work.
4. **Command freedom** — STILL OPEN: start strict (✅ tap for anything beyond the allowlist — recommended; the Claude prompts assume strict until Errin says otherwise), loosen later by category?

## Later, if it earns it (not v1)

WhatsApp door · checking your email/calendar and briefing you · watching things (prices, deadlines) and nudging you.

### Watch door — feasibility (asked Nov 8; confirmed WANTED Nov 8 evening — this is Slice 5)

**Feasible, yes — very, in your case.** Like Gemini on the watch, minus one thing: it can't replace Gemini as the watch's built-in long-press assistant (Google locks that role). Everything else is buildable:

- **Easiest (no new app):** Telegram replies already land as watch notifications — you can voice-reply from the watch and Errand God answers back as a notification. Works, clunky.
- **Proper version (Slice 5):** a tiny Wear OS companion app — your WristLab stack, so it's familiar ground. One big button / Tile: tap, speak (watch speech-to-text), question goes watch → phone (relay, because Tailscale has no proper Wear OS client) → tailnet → Errand God on the server, answer comes back and is spoken on the watch with text-to-speech + shown as text. Needs phone nearby or watch on same Wi-Fi.
- Build it only after the Telegram + web doors work — it's a door, not a brain, so it plugs into the same agent with no rebuild.

---
*Drafted Nov 8, 2026. Dreamed by Tolkien · Coded by Muse & Claude — this one more literally than most.*
