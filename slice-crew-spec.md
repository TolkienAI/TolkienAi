# Crew slice — TolkienAI team view, agents, personalization, task assignment (slice spec, written Nov 13, 2026)

*Owner: Errin Tolkien. Status: SPECCED, build queued behind current work (Slice 1 merge, promo job, desktop build). Ordered Nov 13 ~12:02 — "Team view with agents too" + "personalization and bots that can be assigned to separate tasks". Extended Nov 13 ~12:19–12:20: more like MausBot overall, extensible brains (Claude sub / abliterated via OpenAI API / anything new he finds), and "the best of MausBot and Hermes Agent and Grok Bot in one". His message trailed off with an "and" — the 12:19 messages ARE the rest of it.*

## Goal

TolkienAI grows from one agent into a **chief with a team**: named, personalized bots the owner can assign to separate tasks, shown in the Android app as a MausBot-style team view — and over time, the best of MausBot, Hermes Agent, and Grok Bot in one agent, with brains he can keep adding to. The look is inspired by MausBot's app (dark cards, colored bot avatars, section headers, bottom bar) — the design language is a reference, all code stays original to this project (clean-provenance rule stands).

## Brains — extensible, with one hard no

- **Extensible brain registry (new):** brains become pluggable adapters configured in one place, not hardcoded. A new brain is a config entry (name, adapter type, endpoint, key reference, model). Adapter types: `openai-compatible` (any OpenAI-API-shaped endpoint — this covers his abliterated models, a local LM Studio server, and most new finds), `gemini` (existing), `codex` (existing ChatGPT sub), `radium` (planned), `anthropic-api` (Claude via paid API key — metered, NOT the subscription).
- **The hard no — Claude subscription:** Anthropic bans third-party use of a Claude Pro/Max subscription. TolkienAI can never spend his Claude sub as a brain — that is the rule that made Claude the outside builder instead of an inside brain. What works: a Claude API key (pay-as-you-go, his spend, metered like any API). If he wants Claude's quality inside TolkienAI, that is the route, and the token counter tracks it like any other brain. (Restated to him Nov 13.)
- **Abliterated:** via the `openai-compatible` adapter with his endpoint + key. The PLAN.md warning/re-reminder system applies (explicit opt-in, confirm before use, re-reminders) — the app already supports the confirm dialog (served contract §8 point 5).
- **Per-bot brains:** each bot can name its preferred brain (or "chief's default"). A bot on an abliterated brain gets the warning flow; a bot on Claude API gets the metered-cost note.
- **"Any new ones I find":** if it speaks the OpenAI API shape, it is a config entry — no code. If it is a new shape, it is a small new adapter (same size as the existing Gemini one).

## Best of MausBot + Hermes Agent + Grok Bot

- **From MausBot:** the team/chief model (this slice); per-bot roles and delegation (this slice); **computer use** — bots that can see and drive a computer (NOT in this slice; a future slice — screenshots + GUI driving on the Dell/hermes; the Tech Support Mode fix half is the closest existing piece).
- **From Hermes Agent:** the **skills system** — reusable capability packs the agent can load (the benchmark already produced 4 portable TolkienAI skills; a skills slice would make them first-class: install/list/run, per-bot skill sets); the dashboard/gateway shape (TolkienAI's web face is the start; Hermes's fuller status/control view is the reference); usage reporting (already have the token counter).
- **From Grok Bot:** TBD — ask Errin what he values most in it (real-time info? voice? something in how the APK behaves?). Do not guess.
- **Rule for all of it:** take the capability, write our own code. No copying from MausBot/Hermes (clean provenance).

## What it is (and isn't)

- **Is:** a chief (TolkienAI itself) plus named specialist bots, each with its own persona, each working tasks the owner or the chief assigns it. One agent per task, tasks tracked, results reported back.
- **Isn't (v1):** bots talking to each other, bots running in parallel without limit, or a second TolkienAI. v1 is one task at a time per bot; the real limit is brain usage — every bot burns tokens from the same subscriptions (ChatGPT sub / Gemini free tier), so the counter watches each bot separately.

## Design

### Bots (backend)

- **A bot is:** name, role (one-line job, e.g. "android stuff"), avatar (a color + a glyph drawn in the app — no downloaded assets), personality (a short system-prompt addition in the owner's words), preferred brain (optional; default is the chief's default brain), tools allowed (a subset of the chief's tools; default is chat-only unless the role needs more).
- **Storage:** bots live in `~/.tolkienai/bots.json` (owner data, never in the repo). Managed by CLI first: `tolkienai bot add/list/edit/remove`; the app manages them later through the API.
- **The chief is also a bot** in the list — first card, named TolkienAI — so the owner can always just talk to the chief.
- **Starter set:** none built in. The owner creates the bots he wants (or says the word and a suggested starter set is added — see Open decisions #2).

### Tasks

- **A task is:** a unit of work with an owner (the chief or Errin), one bot, a status (`queued` / `running` / `waiting-review` / `done` / `failed`), and a thread (its conversation). Each bot works one task at a time in v1; the rest queue.
- **Assignment:** the owner assigns explicitly ("ask Wren to draft the post") or the chief picks the best bot by role match and says which one it picked. The owner can reassign a queued task to another bot.
- **Results:** the bot's result comes back to the chief, who reports it to the owner on whichever door asked. Long tasks report progress, not silence.
- **Approvals:** a bot action needing approval goes through the same approval queue as everything else. The owner approves or denies from any door (Telegram, app, web). The app's "To review" shows pending items across the whole team.
- **Token counter:** per-bot buckets (like the per-door buckets on the dad doors), so the owner can see what each bot costs.

### API (for the app)

New endpoints following the existing Client API patterns (`/api/v1/...`, same auth, same error shapes):

- `GET /api/v1/bots` — list bots (name, role, avatar, status, last activity, thread count).
- `GET /api/v1/bots/<id>` — one bot + its threads/tasks.
- `POST /api/v1/bots` — create a bot (owner only, paired device).
- `PATCH /api/v1/bots/<id>` — edit a bot (name, role, avatar, personality, brain, tools).
- `POST /api/v1/bots/<id>/tasks` — assign a task to a bot.
- `GET /api/v1/review` — pending approvals across the team (feeds the app's "To review" bar).

### App — team view (MausBot-style)

Layout and mechanics from MausBot (confirmed by the owner's screenshots Nov 13
13:29–13:30 — Inbox + Team map views): a sidebar with Search, an Inbox of
grouped bots (owner-defined groups, e.g. "marketing and websites" — groups are
just a field on the bot, created by naming one), a Tools section (Team map,
Approvals History, Status), and the owner's profile at the bottom; the main
pane is the chat thread with the selected bot (bubbles, timestamps, composer
with attachment + voice buttons and an @-mention hint: tag one bot, a
department, or @everyone). The Team map shows department cards holding bot
cards (colored avatar drawn in code, name, role tag, model badge) with arrows
showing how they work together, plus an "+ Add" button. **Layout and
mechanics only — our own color scheme, logos, wording, and code throughout;
nothing copied from MausBot.** Do NOT copy the owner's MausBot bot names or
groups into TolkienAI — the starter-bot question is still his call.
- **Bot card:** colored avatar (drawn in code), name, role tag, last-activity preview line, thread count. Tap a bot → its threads and tasks; tap a thread → chat with that bot.
- **Bottom bar:** "To review" pill (pending approvals across the team, with a count) + "+ New" button (new bot or new task — the owner's choice at the tap).
- **Visual:** the existing dark palette stays (`#15171a` / `#1e2126` / sage `#6fb39f`); the MausBot reference supplies the layout language (big rounded cards, playful avatars, sections), not the colors. No downloaded assets, no icon library — same rule as the current app.
- **Approvals:** no separate live Approvals tab — approvals appear inline in
  the chat where the request was made and stay pinned at the bottom while
  pending (ChatGPT/Claude style), or pop in a separate bubble; past decisions
  live in an Approvals History tab. (Owner's rule, Nov 13.)
- **Bot detail panel (target shape, from the owner's MausBot screenshot Nov 13
  13:35 — docs/reference/mausbot-bot-detail.png):** a right-hand panel per bot
  with collapsible sections — Overview, Identity, Soul, Skills, Memory,
  Library, Routines, Access, Model, Permissions, Voice & alerts, History,
  Usage (turns / tokens / cost). NOT all of it lands in the crew slice:
  - In the crew slice: Overview, Identity (name/avatar/role), Soul (per-bot
    persona/instructions — the "personalization" he ordered), Skills (the
    Hermes skills direction: install/list/run, per-bot skill sets), Model
    (per-bot brain preference), Access (which tools the bot may use),
    History (that bot's chats/tasks), Usage (per-bot token buckets; cost
    only meaningful on metered brains).
  - Later slices: Memory (needs Slice 4), Library (per-bot files/knowledge),
    Routines (scheduled recurring tasks — needs a scheduler), Permissions
    (per-bot approval levels, beyond the shared queue), Voice & alerts
    (needs the voice door, Slice 5, + notifications).
- **Pairing screen and Status screen stay** as they are; the team list becomes home once paired.

### Sequencing

1. **Backend crew slice first** (service-side: bots, tasks, routing, API, CLI). A build job on the same pattern as Slice 1.
2. **App team view second** (clients repo: home becomes the team list, bot detail, task assign, review bar). A build job on the same pattern as the Android slice.
3. The app restyle (look only) could land first as a quick win if the owner wants the look before the backend is ready — say so and the order flips.

## Acceptance tests (run them, show output)

- Backend: create a bot via CLI; assign it a task; the bot completes it and the chief reports the result; a task needing approval surfaces in the queue and ✅/❌ works from Telegram; per-bot token buckets show the spend; a bot with chat-only tools cannot run a command (it asks instead).
- App: team list renders the bots with avatars, roles, and thread counts; tapping a bot shows its threads; assigning a task from the app works end to end; "To review" shows a pending approval and the tap approves/denies it.
- Unit tests mock the brains; live tests run against the real service with a scratch home.

## Open decisions for Errin

1. **Grok Bot:** what does he love most about it? (Real-time info? Voice? Something in how the APK behaves?) The "best of" list for Grok Bot is his to name.
2. **Starter bots:** empty (he creates them) or a suggested starter set? If a set: which roles?
3. **One task at a time per bot (v1)?** Or should a bot juggle more from the start?
4. **Per-bot brain preference**, or every bot on the chief's default brain?
5. **Build order:** backend first (recommended) or the app look first as a quick win?
6. **MausBot's computer use:** a priority for a near slice, or later?
7. **Claude API key:** does he want that route for Claude-quality brains inside TolkienAI (metered, his spend), or was the subscription the whole ask?

## Build prompt (paste-ready, for a future Claude session — backend first)

```
You are building TolkienAI, a personal AI agent owned by Errin Tolkien
("Dreamed by Tolkien · Coded by Muse & Claude"). Before writing anything, read
PLAN.md, then SPEC.md in the repo — PLAN.md wins any argument. Then read
docs/PROMPTS.md (MASTER PREAMBLE) and this spec
(~/workspace/errand-god/slice-crew-spec.md).

Build the Crew slice, backend first: named, personalized bots (name, role,
avatar color + glyph, personality, preferred brain, tools allowed) stored in
~/.tolkienai/bots.json and managed by `tolkienai bot` CLI; tasks with one bot
each, one task at a time per bot, statuses queued/running/waiting-review/
done/failed; chief routing (explicit assignment or role match, always naming
the bot picked); results reported back through the chief; approvals through
the existing queue; per-bot token buckets; the /api/v1/bots + /api/v1/review
endpoints per the spec. Stdlib only. No new dependencies without a stated
licence. Nothing merges without the owner's tap.

Acceptance tests per the spec — run them, show output. Unit tests must mock
the brains. When done, commit on a new branch and write docs/CREW-REPORT.md
in the master format: what was built · acceptance test results (pass/fail
each, with output) · every dependency added + its licence · anything that
deviates from the spec and why · what the owner needs to do next, if anything.
```

*End of spec. If this spec and PLAN.md ever disagree, the plan wins — and flag the disagreement to Errin.*
