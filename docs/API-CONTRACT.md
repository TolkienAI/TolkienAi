# TolkienAI HTTP API (v1) — as served

*Dreamed by Tolkien · Coded by Muse & Claude.*

This is the server's side of the contract the two clients (Android, Windows) were written against
(`tolkienai-clients/docs/API-CONTRACT.md`, Nov 11 2026). Everything that document marked PROPOSED is
**LIVE** from service version 0.4.0. The web page (`/`) is a third client and uses exactly these endpoints.
Section 7 (the crew: bots, tasks, review) is served from version **0.5.0** — check `version` in
`GET /api/health` before using it.
Code: `tolkienai/web/app.py` (routes), `tolkienai/nodes.py` (pairing), `tolkienai/web/net.py` (who may connect).
Tests: `tests/test_slice3.py`, `tests/test_api.py`, `tests/test_crew.py`.

Where the server differs from the clients' document, or adds to it, the line is marked **(differs)** or
**(added)** — section 9 lists them all in one place.

## Transport

- JSON over HTTP, UTF-8. Bodies are JSON objects, at most 256 KB.
- **Tailnet only.** The service binds `127.0.0.1:8787` by default. Expose it one of two ways:
  `tailscale serve --bg 8787` on the server (HTTPS at `https://<machine>.<tailnet>.ts.net`), or set
  `service.bind` to the machine's tailnet address (plain HTTP inside WireGuard). Never Funnel, never a
  public port. The server enforces it three ways: it will not bind to anything but loopback or
  `100.64.0.0/10` / `fd7a:115c:a1e0::/48`; it answers `403 forbidden` to any caller that is not this
  machine or a tailnet address; and it answers `403` to a `Host` that is not this machine, a tailnet
  address, a `*.ts.net` name or a name in `service.allowed_hosts`.
- Auth: `Authorization: Bearer <token>` on everything except `GET /api/health`, `POST /api/v1/pair`
  and the page's own three files.
- Errors: non-2xx with `{"ok": false, "error": "<human text>", "code": "<machine_code>"}`.

| Code | HTTP | When |
|---|---|---|
| `unauthorized` | 401 | no token, unknown token, unpaired device; wrong / used / expired pairing code |
| `forbidden` | 403 | not on the tailnet, foreign Host, or the device lacks the capability |
| `not_found` | 404 | no such endpoint, approval, build, bot or thread |
| `conflict` | 409 | request no longer pending; a turn is already running in that conversation; a bot of that name exists; a bot's queue is full |
| `rate_limited` | 429 | too many wrong pairing codes; too many turns at once |
| `bad_request` | 400 / 405 / 413 | bad JSON, missing field, wrong method, body too large |
| `brain_blocked` | 503 | door switched off, or an abliterated brain not confirmed |
| `brain_error` | 502 | the brain failed; `owner_action` says what to do, if anything |
| `internal_error` | 500 | **(added)** a server fault; details are in the service log, never in the reply |

## 1. Pairing — LIVE

On the server: `tolkienai pair --name "Pixel" [--capabilities chat,approvals,status]` prints a one-time
code (`ABCD-2345`, 10 minutes, one use). The device sends it once:

`POST /api/v1/pair` (no auth)

```json
{"code": "ABCD-2345", "device_name": "Pixel 9", "platform": "android"}
```

`platform` is `android`, `windows` or `web` **(added: `web`)**. Case, spaces and the dash in the code do
not matter. `200`:

```json
{"ok": true, "node_id": "n-1a2b3c4d", "token": "<opaque>", "name": "Pixel 9", "capabilities": ["chat", "approvals", "status"]}
```

- The token is returned exactly once. The server keeps only its SHA-256.
- Wrong, used or expired code → `401 unauthorized`. After 5 wrong codes in 5 minutes every pairing
  attempt gets `429 rate_limited` until the window passes, right code or not.
- A device can only do what its capabilities allow (`403 forbidden` otherwise): `chat` (chat, history,
  list bots, assign a task), `approvals` (list, approve, deny, counter reset, review, create / edit a bot),
  `status` (status, usage, audit, nodes, builds).
- `DELETE /api/v1/pair` (auth) — unpair this device: `200 {"ok": true}`; the token stops working at once.
  The owner can do the same from the terminal: `tolkienai nodes`, `tolkienai unpair <id>`.
- `GET /api/v1/me` (auth) **(added)** → `{"ok": true, "node": {id, name, platform, capabilities, created_at, last_seen_at}}`.

## 2. Health — LIVE

`GET /api/health` (no auth) → `{"ok": true, "name": "tolkienai", "version": "0.4.0", "pid": 123, "uptime_s": 12.3}`

## 3. Status — LIVE

`GET /api/status` (auth, capability `status`) → the same object as before 0.4.0: `ok`, `version`, `pid`,
`started_at`, `brains` (`label`, `kind`, `model`, `state`, `detail`, `owner_action`), `default_brain`,
`policy`, `tools`, `approvals_pending`, `audit_file`, `doors`, `paired_nodes`, `usage`.

Without a token it is answered only for a program on the server itself (loopback, and not through a
proxy — a request carrying `X-Forwarded-For` or a `Tailscale-*` header is not local). That is what
`tolkienai status` uses. Every client sends its token.

## 4. Chat — LIVE

`POST /api/v1/chat` (auth, capability `chat`)

```json
{"session_id": "android-1a2b3c4d", "text": "hello", "brain": "gemini"}
```

`brain` optional. `session_id`: letters, digits, `.`, `-`, `_`, at most 64. `text` at most 32,000
characters. `200`:

```json
{
  "ok": true, "turn_id": "…", "session_id": "android-1a2b3c4d", "brain": "gemini", "model": "…",
  "text": "the full reply", "status": "complete", "note": "",
  "tools_used": [{"tool": "run_command", "status": "ok", "action": "run command: uname -a"}],
  "counter": {"turn": {…}, "session": {…}, "session_brain": {…}, "brain_since_reset": {…}}
}
```

- The browser is the `web` door; the apps are the `app` door. Both are private doors with tools — the
  same agent core as the terminal: STRICT allowlist, approval queue, sandbox, token counter, audit log.
- Request / response, no streaming. A turn blocks while a tool call waits for an approval (up to 600 s):
  use a read timeout ≥ 660 s and keep polling approvals while a turn is in flight.
- One turn at a time per `session_id` (`409 conflict` otherwise); at most 4 turns in flight (`429`).
- `brain_error` carries `owner_action` when there is something the owner can do.
- **(added)** Abliterated brains: the first request gets `503 brain_blocked` with
  `"needs_confirmation": true` and `"warning": "<text to show>"`; nothing was sent to the brain. Show the
  warning, and on the owner's tap resend with `"confirm_warning": true` (a JSON `true`, nothing else
  counts). While one is active, replies may carry `"reminder": {"text": …, "switch_options": […]}`.
- `GET /api/v1/chat/history?session_id=…&limit=…` (limit ≤ 200) →
  `{"ok": true, "session_id": "…", "messages": [{"role": "user|assistant", "text": "…", "at": "…", "turn_id": "…"}]}`;
  assistant messages also carry `brain`, `status` and, if tools were asked for, `tools`.

## 5. Approvals — LIVE

`GET /api/v1/approvals?include_closed=false` (auth, capability `approvals`) →

```json
{"ok": true, "approvals": [{
  "id": "a-1a2b3c4d", "status": "pending", "kind": "command", "action": "the exact action",
  "why_asked": "…", "agent_reason": "…", "effects": "…",
  "created_at": "…", "created_epoch": 1794000000.0, "expires_at": "…", "expires_epoch": 1794000600.0,
  "session": "…", "turn_id": "…", "call_id": "…", "door": "…", "brain": "…",
  "decided_at": null, "decided_by": null, "decision_note": ""
}]}
```

`POST /api/v1/approvals/{id}/approve` and `…/deny`, body `{"note": ""}` → `{"ok": true, "approval": {…}}`.

- No longer pending (expired, abandoned, already decided) → `409 conflict` with the server's message
  ("… nothing changed and nothing will run."). Unknown id → `404`.
- **(differs)** `decided_by` is `node:<node_id>` (terminal decisions read `cli:<user>`).
- One yes is for one exact action, once. Show `action` in full before the approve button is usable.
  `agent_reason` is the brain's own claim — label it unverified.
- **(added)** `kind: "build_merge"` requests also carry `job_id`. A yes is recorded and the merge is
  handed to its own systemd unit (the service cannot restart itself mid-merge); the reply then carries
  `"merge": {"started": true|false, "job_id": "…", "note": "<text to show>"}`. If the hand-over is not
  possible the reply is `409 conflict` and nothing was recorded — approve it in a terminal instead.
  A deny needs no hand-over.
- Poll every 5 s while the inbox is visible or a turn is in flight. No push in v1.

## 6. Token counter, audit log, devices, builds — LIVE **(all added)**

- `GET /api/v1/usage` (`status`) → `{ok, file, all_time: {total, brains}, since_reset: {reset_at, total, brains},
  sessions: {<id>: {total, brains, updated_at, last_turn}}, brains: {<name>: {label, kind, metered}},
  builder: {total, runs}}`. Buckets are `{turns, input_tokens, output_tokens, total_tokens, est_cost_usd,
  turns_usage_unknown}`. `builder` is Claude-subscription usage, never added to the brain counter.
- `POST /api/v1/usage/reset` (`approvals`), body `{"confirm": "RESET"}` → clears the since-reset bucket
  only. The owner's manual button; it is written to the audit log with the device's id.
- `GET /api/v1/audit?limit=100&before=<seq>&verify=1` (`status`) → `{ok, file, total, records: […],
  chain: {ok, detail}}` — oldest first within the page; `before` pages backwards; `chain` only with `verify=1`.
- `GET /api/v1/nodes` (`status`) → `{ok, nodes: [{id, name, platform, capabilities, created_at, last_seen_at}]}`.
- `GET /api/v1/builds?limit=20` and `GET /api/v1/builds/{id}` (`status`) → build jobs as the chief
  recorded them (status, merge state, diff stat, tests, usage). Read-only: a build is commissioned from
  the terminal.

## 7. The crew — bots, tasks, review — service version 0.5.0 **(all added)**

The chief (TolkienAI itself) plus the owner's named bots. A bot is the same agent core taking a turn
with its own prompt, only the tools it was given and its own bucket in the token counter — so the
STRICT allowlist, the approval queue, the sandbox and the audit log are the chief's own. Code:
`tolkienai/crew/`. Tests: `tests/test_crew.py`, `tests/test_crew_acceptance.py`.

**A bot (card):**

```json
{
  "id": "wren", "name": "Wren", "role": "drafts blog posts", "is_chief": false, "group": "writing",
  "avatar": {"color": "#d98c5f", "glyph": "W"},
  "status": "idle",
  "brain": null, "brain_effective": "gemini", "brain_kind": "standard",
  "tools": [],
  "last_activity": {"at": "…", "task_id": "t-1a2b3c4d", "status": "done", "preview": "draft the post — Here is…"},
  "thread_count": 1,
  "tasks": {"queued": 0, "running": 0, "waiting-review": 0, "done": 1, "failed": 0},
  "usage": {"since_reset": {…bucket…}, "all_time": {…bucket…}},
  "created_at": "…", "updated_at": "…"
}
```

- `id` is made from the name when the bot is created (`a-z`, `0-9`, `-`) and never changes, even if the
  bot is renamed. The chief is always the first bot, `id: "chief"`, `name: "TolkienAI"`, `is_chief: true`.
- `avatar` is a colour and a glyph (one or two characters, or one emoji) for the app to draw. There are
  no image files.
- `status`: `idle`, `queued` (has work waiting but is not on it yet), `working`, or `waiting-review`
  (its task is waiting for the owner's yes/no).
- `brain`: the bot's preferred brain, or `null` for the chief's default; `brain_effective` is the one a
  task would run on today; `brain_kind` is `standard` or `abliterated`.
- `tools`: the tool names it may use — a subset of `tools` in `/api/status`. `[]` is chat-only (the default).
- `usage` buckets are the token counter's usual shape (section 6). The chief's bucket is everything no
  bot spent.

**Endpoints**

- `GET /api/v1/bots` (`chat`) → `{"ok": true, "bots": [card, …], "review_count": 0}` — the chief first,
  then the bots in the order they were made. `review_count` is how many approvals are waiting (the
  "To review" pill), without a second call.
- `GET /api/v1/bots/{id}` (`chat`) → `{"ok": true, "bot": card + "personality", "tasks": [task, …],
  "threads": [thread, …]}` — tasks newest first (the last 100); threads most recently active first.
  A thread is `{id, title, created_at, updated_at, task_count, status, last_task_id, preview}`; its
  messages are read with the existing `GET /api/v1/chat/history?session_id=<thread id>`.
- `POST /api/v1/bots` (`approvals`) — create a bot. Body: `name` (required, ≤ 32), `role` (≤ 120),
  `avatar` `{color: "#rrggbb", glyph}`, `personality` (≤ 20,000 since section 10 — the bot's soul, in the owner's
  own words, added to the bot's prompt), `brain` (a configured brain's name, or `null`), `tools` (a list of tool names; default `[]`),
  `group` (≤ 40). → `{"ok": true, "bot": card + "personality"}`. A name already in use → `409 conflict`.
- `PATCH /api/v1/bots/{id}` (`approvals`) — change any of the same fields; send only what changes
  (`avatar` may carry just `color` or just `glyph`). → `{"ok": true, "changed": ["role", …], "bot": …}`.
  The chief accepts `name`, `role`, `avatar`, `group`, `personality` (its soul), `brain` and `tools` (the
  Chief-edit slice; see 10.2): it cannot be removed.
- `POST /api/v1/bots/{id}/tasks` (`chat`) — give that bot a task. Body:

  ```json
  {"text": "draft the post", "session_id": "android-1a2b3c4d", "thread": null, "confirm_warning": false}
  ```

  `text` ≤ 32,000. `session_id` (optional) is the conversation the chief's report is written into when the
  task ends — pass the session the owner is chatting with the chief in. `thread` (optional) continues one
  of that bot's existing threads, so the bot sees what came before; without it the task gets a new
  thread. → at once, before any brain is called:

  ```json
  {"ok": true, "chief": "Handing this to Wren (drafts blog posts). Task t-1a2b3c4d. I will report back when it is done.",
   "task": {…}, "bot": card}
  ```

  To let the chief choose the bot by role match, post to the chief with `"delegate": true`
  (`POST /api/v1/bots/chief/tasks`); `chief` then says which bot it picked and why, and `task.bot` is that
  bot. Without `delegate`, a task posted to the chief is the chief's own.
- `POST /api/v1/bots/{id}/consult` (`chat`) — ask that bot for advice without handing it work (item #1):
  no task is created, nothing is assigned, and there is no `waiting` state to poll. Body:

  ```json
  {"question": "should the launch post go out Monday or Wednesday?"}
  ```

  `question` ≤ 4,000 characters (a quick question, not a task brief). → the answer on this same
  response, at once:

  ```json
  {"ok": true, "consulted": {"bot": "wren", "name": "Wren", "question": "…", "answer": "the bot's advice"}}
  ```

  The exchange is not written into any conversation and is never reported — there is nothing to poll
  and nothing shows up in that bot's history. It runs with no tools offered (advice only, so it can
  never itself wait on an approval) and is refused the same way a task would be: an unknown bot is
  `404`; a bot this device may not use, or whose Access settings close the `chat` door to it, is
  `403`; a bot on an abliterated brain is `409` (consult a bot on a plain brain, or give it the
  question as a real task so the warning can be shown and confirmed).
- `GET /api/v1/review` (`approvals`) → `{"ok": true, "count": 1, "review": [approval + "bot" + "task", …]}`
  — every pending approval across the whole crew. Each item is an approval exactly as in section 5, plus
  `"bot": {id, name, avatar, is_chief}` (who asked — the chief for its own asks and for build merges) and
  `"task": {id, title, status}` or `null`. Approve or deny with the section 5 endpoints; nothing else
  decides. `GET /api/v1/approvals` items from a bot's task also carry `bot` and `task_id`.

**A task**

```json
{
  "id": "t-1a2b3c4d", "status": "done", "bot": "wren", "bot_name": "Wren",
  "title": "draft the post", "text": "draft the post",
  "owner": "owner", "by": "node:n-1a2b3c4d", "how": "explicit", "routing": "you named it",
  "door": "app", "origin_session": "android-1a2b3c4d", "thread": "crew-wren-t-1a2b3c4d",
  "created_at": "…", "started_at": "…", "finished_at": "…", "updated_at": "…",
  "approval_id": null, "approvals": [],
  "progress": [{"at": "…", "note": "queued for Wren"}, {"at": "…", "note": "Wren started"}, {"at": "…", "note": "finished"}],
  "result": "the bot's answer", "error": null, "note": "",
  "brain": "gemini", "model": "…", "tools_used": [], "total_tokens": 110, "est_cost_usd": 0.0,
  "report": "Wren (drafts blog posts) finished task t-1a2b3c4d — “draft the post”: …", "reported_at": "…"
}
```

- `status`: `queued` → `running` ⇄ `waiting-review` → `done` | `failed`. `waiting-review` means a tool
  call of this task is in the approval queue (`approval_id`); it goes back to `running` once decided.
  A denied or expired approval does not fail the task — the bot is told no and answers accordingly.
- One task at a time per bot; a bot's tasks run in the order given. At most `crew.max_tasks_running`
  (default 2) bots work at once — every bot spends the same subscriptions.
- `owner` is `owner` (he named the bot) or `chief` (the chief picked the bot by role match — `how:
  "role-match"`, and `routing` says why).
- `report` is what the chief tells the owner when the task ends: who did it, the bot's answer passed on
  word for word (or exactly why it failed), which tools were asked for and how each ended, and the
  cost. It is written into `origin_session` as an assistant message with `"kind": "crew_report"`,
  `"task_id"` and `"bot"` — chat history items now carry those three fields when present.
- No push in v1: poll `GET /api/v1/bots/{id}` (or the list) every 5 s while a task is open; `progress`
  grows while it works.
- A task whose worker stopped (a service restart) ends `failed` and is never run again on its own.

**Chat with the chief (changes to section 4)**

- When the owner tells the chief to hand work to a bot — `ask|tell|have|get <bot> [to] …`, `@<bot> …`,
  `<bot>: …`, `<bot>, …`, or `/task …` / `assign: …` / `delegate: …` for a role-match pick — the reply to
  `POST /api/v1/chat` is the chief's hand-over line, at once, with no brain called: the usual fields with
  `"brain": "chief"`, `"model": ""`, a zero `counter.turn`, plus `"task": {…}` and `"bot": card`. The
  report follows in that conversation's history. Anything else is an ordinary turn. The owner can switch
  this off with `crew.chat_routing: false`.
- A bot on an abliterated brain uses the same handshake as section 4: the first `POST …/tasks` (or the
  routed chat message) gets `503 brain_blocked` with `needs_confirmation` and `warning`, and nothing is
  queued; resend with `"confirm_warning": true`. Every task asks again.
- `session_id`s starting with `crew-` are bot threads: `POST /api/v1/chat` refuses them (`400`); continue
  a thread with `POST /api/v1/bots/{id}/tasks` and `thread`.
- `GET /api/status` also carries `"crew": {"enabled": true, "bots": 2, "tasks": {"queued": 0, "running": 0,
  "waiting-review": 0}}`, and `GET /api/v1/usage` carries `"bots": {"since_reset": {<id>: bucket},
  "all_time": {<id>: bucket}}`.

**Not in the API yet** (terminal only): removing a bot, reassigning or cancelling a queued task
(`tolkienai bot remove`, `tolkienai task reassign | cancel`).

## 8. Versioning

Path-versioned (`/api/v1`). `/api/health` and `/api/status` keep their unversioned paths. Added fields
are not breaking; clients ignore fields they do not know.

## 9. What the clients' document did not say (one list)

1. `platform` may also be `web`; the pair reply also carries `name`.
2. `decided_by` reads `node:<id>`, not the bare id.
3. Chat replies also carry `model` and `status`; `tools_used` items also carry `tool`.
4. Chat can answer `409 conflict` (a turn already running in that conversation) and `429 rate_limited`.
5. The abliterated-warning handshake (`needs_confirmation` / `confirm_warning`).
6. Approving a `build_merge` returns a `merge` object, or `409` if it cannot be started from the service.
7. `/api/v1/me`, `/usage`, `/usage/reset`, `/audit`, `/nodes`, `/builds` exist.
8. `internal_error` (500) exists; `405` and `413` use `bad_request`.
9. `GET /api/status` without a token is answered on the server itself only.
10. Section 7 (the crew) is new in 0.5.0: `/api/v1/bots…`, `/api/v1/review`, `PATCH` as a method, the
    chief's hand-over reply in chat, `crew_report` messages in history, `crew` in status, `bots` in usage.

## 10. A bot's settings and files, /commands, the library, routines — branch `api-bot-settings` **(all added)**

Live at the service's next restart. Code: `tolkienai/crew/settings.py` (each bot's files),
`tolkienai/crew/routines.py`, `tolkienai/custom_commands.py`, the routes in `tolkienai/web/app.py`.
Tests: `tests/test_bot_settings.py`. Errors keep the usual shape `{"ok": false, "error": "…", "code": "…"}`
(`bad_request` 400, `unauthorized` 401, `forbidden` 403, `not_found` 404, `conflict` 409). Reads need the
`chat` capability; every change needs `approvals` and is written to the audit log.

Each bot's own files live in `~/.tolkienai/bots/<id>/` (folders 700, files 600). Nothing is read or written
outside that folder: names are checked, paths are resolved and checked again, symlinks are refused.

### 10.1 `GET /api/v1/bots/{id}` — now also carries the settings

The reply keeps `bot`, `tasks`, `threads` exactly as in section 7 and adds six sections:

```json
{
  "identity": {
    "name": "Wren", "blurb": "drafts blog posts",
    "avatar": {"color": "#d98c5f", "glyph": "W", "style": "mascot", "shape": "circle", "body": "drop",
               "expression": "wink", "features": "light",
               "image": null},
    "options": {"styles": ["glyph","mascot","image"], "shapes": ["mascot","circle","rounded","square"],
                "bodies": ["pebble","orb","tile","drop","bell","hex","kite","star","cloud","leaf"],
                "expressions": ["calm","happy","grin","wink","curious","focused","sleepy","surprised","proud","shy"],
                "features": ["light","dark"], "colors": ["#6fb39f", "…"],
                "image_types": ["image/png","image/jpeg","image/gif","image/webp"], "image_max_bytes": 196608},
    "generate": {"available": false, "provider": null, "why": "No image provider is configured on the service…"},
    "editable": ["name", "blurb", "avatar"]
  },
  "soul": {"text": "Dry wit.\nShort sentences.", "max_chars": 20000, "where": "added to this bot's prompt on every task"},
  "model": {"brain": null, "effective": "gemini", "kind": "standard", "editable": true, "note": "",
            "choices": [{"name": "gemini", "label": "Gemini (free API tier)", "kind": "standard",
                         "model": "gemini-flash-latest", "state": "ready", "configured": true, "available": true,
                         "missing": ""},
                        {"name": "radium", "label": "Radium", "kind": "standard", "model": "", "state": "not_configured",
                         "configured": false, "available": false, "missing": "There is no Radium brain in this service yet…"}]},
  "permissions": {"tools": ["read_file", "write_file"], "ask_first": ["write_file"], "editable": true,
                  "available": [{"name": "read_file", "family": "files", "description": "…",
                                 "policy": "runs without asking — inside the workspace folder only"}],
                  "policy": {"command_policy": "STRICT", "command_execution_enabled": true, "allowlisted_forms": 14}},
  "access": {"doors": {"app": true, "web": true}, "devices": null, "editable": true,
             "service_doors": {"app": true, "web": true, "telegram": true, "…": false},
             "telegram": {"available": false, "why": "The Telegram door talks to the chief only; …"}},
  "voice": {"read_aloud": false, "voice": "", "alerts": {"approval_needed": true, "task_done": true, "task_failed": true},
            "playback": {"available": false, "why": "Read-aloud is not built yet: …"}}
}
```

- `identity.blurb` is the bot's `role` from section 7 — the one line shown in rosters and used by the chief to
  pick a bot. `identity.avatar.color` / `glyph` are the card's avatar; the rest is the mascot look. `style`
  is what the apps draw: `glyph` (the letter tile — every bot's look until changed), `mascot` (body,
  expression, features, inside `shape`), or `image` (the uploaded picture; only when `image` is not null).
  `image`, when present, is `{"type", "bytes", "updated_at", "url": "/api/v1/bots/<id>/avatar"}`.
- `generate` is a hook only: no image provider is built in. The apps show it disabled with `why`.
- `soul.text` is the bot's `personality` (section 7), now up to 20,000 characters. The chief has one too: it
  is added to every turn the chief takes, through every door (`soul.where` says which).
- `model.choices` is every configured brain plus ChatGPT, Gemini and Radium when they are not configured.
  `available: false` comes with `missing`: what the owner has to do. Readiness is cached for 60 s.
- `permissions.ask_first`: tools that put every use in front of the owner as an approval (on top of the
  command policy; an action the policy already asks about is asked once).
- `access.doors`: which doors may hand this bot work — `app` (phone and desktop apps), `web` (the browser).
  `devices`: `null` = every paired device, or a list of device ids. A task from a door or device that is not
  allowed gets `403 forbidden`, and nothing is queued. The terminal always can. When the chief picks the bot
  (`delegate`), a bot that would refuse is not picked.
- The chief: `identity.editable` is `["name", "blurb", "avatar"]`, `model.editable` and `permissions.editable` are
  `true`, and `access` is read-only (the doors are the service's settings).
- Removing a bot (terminal only) sets its folder aside as `~/.tolkienai/bots/.removed-<id>-<time>` and drops its
  routines, so a new bot with the same name starts clean.
- On the ChatGPT brain the owner's block (soul, MEMORY.md, topics, skills) goes in with the conversation on
  stdin, never on the Codex command line; the rules stay where they were.

Every bot card (`GET /api/v1/bots`, and `bot` in the detail) also carries `"look": {"style", "shape", "body",
"expression", "features", "image": true|false, "image_updated_at"}`, so a list can draw each bot without
asking for its detail.

### 10.2 `PUT /api/v1/bots/{id}` (`approvals`)

Send any of the sections; inside each, only what changes:

```json
{"identity": {"name": "Wren", "blurb": "…", "avatar": {"color": "#d98c5f", "glyph": "W", "style": "mascot",
              "shape": "circle", "body": "drop", "expression": "wink", "features": "dark"}},
 "soul": {"text": "…"},
 "model": {"brain": "gemini"},
 "permissions": {"tools": ["read_file"], "ask_first": ["read_file"]},
 "access": {"doors": {"web": false}, "devices": ["n-1a2b3c4d"]},
 "voice": {"read_aloud": true, "voice": "Microsoft Zira Desktop", "alerts": {"task_done": false}}}
```

→ the same reply as `GET`, plus `"changed": ["avatar", "blurb", "soul", …]`. `model.brain: null` = the chief's
default. Turning a tool off drops it from `ask_first`. The chief accepts every section except `access` (its doors
are the service's own settings, changed on the server): since the Chief-edit slice its `identity.name` and
`identity.blurb`, `model.brain` (its default brain: `null` = the service's default) and `permissions.tools` /
`permissions.ask_first` are the owner's to set. The chief answers by them on every door: the brain it is
given when no chat picks one, only the tools left on (a tool left off is neither offered nor allowed), and
ask-first uses put to the owner. A chosen brain that is no longer available is said in the reply's `note` and the
turn answers on the default brain. The name is refused (`400`, or `409` for a clash) if it is empty, reserved
or another bot's; no bot may take the chief's current name. Setting the name, blurb, brain or tools back to what
ships removes the override. `PATCH` (section 7) still works as before.

### 10.3 The uploaded picture

- `PUT /api/v1/bots/{id}/avatar` (`approvals`) `{"image": "<base64>"}` — PNG, JPEG, GIF or WebP (read from the
  bytes), at most 196,608 bytes (the request limit is 256 KB: shrink first). Sets `style` to `image`. → the bot
  detail.
- `GET /api/v1/bots/{id}/avatar` (`chat`) → the picture's bytes with its `Content-Type`; `404` if none.
- `DELETE /api/v1/bots/{id}/avatar` (`approvals`) → the bot detail (`style` falls back to `mascot`).

### 10.4 Memory

- `GET /api/v1/bots/{id}/memory` → `{"ok", "file": "MEMORY.md", "text", "chars", "max_chars": 20000,
  "updated_at", "where"}`. MEMORY.md is added to every turn the bot takes.
- `PUT /api/v1/bots/{id}/memory` `{"text": "…"}` (the whole file) → the same plus `"change"` (or `null` if
  nothing changed).
- `GET /api/v1/bots/{id}/memory/topics` → `{"ok", "topics": [{"name", "file", "bytes", "updated_at"}]}`.
- `POST /api/v1/bots/{id}/memory/topics` `{"name": "My Clients", "text": ""}` — a new topic; the name is
  stored as `my-clients` (lower-case letters, digits, `.` `-` `_`); `409` if it exists.
- `GET | PUT | DELETE /api/v1/bots/{id}/memory/topics/{name}` — `PUT {"text"}` saves (and creates).
  `GET` → `{"ok", "topic": {"name", "file", "text", "chars", "max_chars": 50000, "updated_at"}}`; writes
  return `"change"`. A topic's text is added to a turn when the message is about it (its name, or a word of
  five letters or more from its name); otherwise only its name is listed to the bot.
- `GET /api/v1/bots/{id}/memory/logs` → `{"ok", "logs": [{"date": "2026-11-14", "bytes", "updated_at",
  "lines", "text", "truncated"}], "how"}`, newest first (60 days). The service writes one line for each turn
  the bot answers (what was asked, how it ended, brain, tokens; a private turn says only that it happened).
  A log is never added to a conversation.
- `GET /api/v1/bots/{id}/memory/changes` → `{"ok", "changes": [change, …]}`, newest first (the last 300).
  A change: `{"id": "c-1a2b3c4d", "at", "file": "MEMORY.md" | "topics/<name>.md", "action": "created" |
  "edited" | "deleted" | "undone", "by": "node:<id>", "by_name", "added", "removed", "diff", "summary",
  "undo_of", "undone_by"}`.
- `POST /api/v1/bots/{id}/memory/changes/{change}/undo` (`approvals`) — puts that file back exactly as it was
  before that change (deleting it if the change created it). The undo is itself a change (and can be undone).
  → `{"ok", "change", "changes"}`. `409` if the file is already that way. If the file was changed again after
  that change, undoing it would also lose the later changes: that is a `409` too (its message says "has changed
  since"), unless the body is `{"force": true}` — send it only after the owner agreed.

### 10.5 Notifications

Code: `tolkienai/crew/settings.py` (`clean_notifications`, `resolve_notifications`), `tolkienai/web/app.py`
(`_bot_part`); tests: `tests/test_alerts.py`. This bot's own override of the owner-wide
`/api/v1/settings/notifications` (10.3 §29 below) — any field left `null` follows the owner's current default.
`message` (a Room message routed to this bot) is this bot's own kind; it has no owner-wide default and
defaults to on when unset.

- `GET /api/v1/bots/{id}/notifications` (`chat`) → `{"ok", "notifications": {"mute_interface_sounds",
  "completion_sound", "alerts": {"approval_needed", "task_done", "task_failed", "turn_done", "job_done",
  "message"}}` (each value `null` or the bot's own override), `"resolved"` (the same shape with every `null`
  replaced by the owner's default, or `true` for an unset `message`), `"alerts"` (the six valid names), `"note"`.
- `PUT /api/v1/bots/{id}/notifications` (`approvals`) with any of those keys, `null` to go back to following
  the owner default → the same shape as the `GET`. `400 bad_request` for an unknown alert name or a
  wrong-typed value. Audit-logged (`bot_notifications_changed`).

### 10.5 Skills

- `GET /api/v1/bots/{id}/skills` → `{"ok", "skills": [{"name", "description", "source", "enabled",
  "added_at", "updated_at", "bytes"}], "how"}`.
- `GET /api/v1/bots/{id}/skills/{name}` → `{"ok", "skill": {… , "text"}}` (the SKILL.md).
- `PUT /api/v1/bots/{id}/skills/{name}` `{"enabled": false}` · `DELETE /api/v1/bots/{id}/skills/{name}`.
- `POST /api/v1/bots/{id}/skills/import` `{"repo": "owner/repo"}` (also `owner/repo/path` or a
  `https://github.com/…` address, `…/tree/<branch>/<path>` too). The service reads SKILL.md files from the
  public repository — at the path, or one folder down, also inside a `skills/` folder; at most 20 — and
  nothing else: no script in the repository is ever run. → `{"ok", "repo", "imported": [skill], "updated":
  [skill], "skills": [skill]}`. `404` if there is no such public repository or no SKILL.md in it.
- An enabled skill's name and description are listed to the bot on every turn; its full text is added when
  the message is about it (its name, a long word of its name, or two longer words of its description). The
  service decides this before the brain is called.

### 10.6 Usage and history

- `GET /api/v1/bots/{id}/usage` → `{"ok", "bot", "since_reset": bucket, "all_time": bucket,
  "since_reset_by_brain": {brain: bucket}, "all_time_by_brain": {…}, "since_reset_at", "recent": [{"at",
  "session", "turn_id", "brain", "model", "input_tokens", "output_tokens", "total_tokens", "est_cost_usd",
  "usage_known"}]}` — the bot's own bucket from the token counter (the chief's is everything no bot spent).
- `GET /api/v1/bots/{id}/history?limit=50` → `{"ok", "bot", "conversations": [{"id", "door", "created_at",
  "updated_at", "messages", "preview"}], "tasks": [task]}`. Conversations are the chief's chats (any door);
  a bot has its tasks (and their threads in `GET /bots/{id}`).

### 10.7 Custom /commands

- `GET /api/v1/commands` → `{"ok", "commands": [{"name", "description", "prompt", "created_at",
  "updated_at"}]}`.
- `POST /api/v1/commands` `{"name": "tldr", "description": "one line", "prompt": "Summarise: {input}"}` —
  creates, or replaces the one with that name. → `{"ok", "command", "created", "commands"}`. Names: one word,
  `a-z 0-9 - _`, ≤ 32; TolkienAI's own words (`task`, `brain`, `usage`, `help`, …) are refused.
- `DELETE /api/v1/commands/{name}`.
- The apps expand them: `/tldr the post` sends the prompt with `{input}` → `the post` (or the words after
  the prompt when it has no `{input}`), as an ordinary message.

### 10.8 The library

- `GET /api/v1/library` → `{"ok", "root": "workspace", "files": [{"path", "bytes", "updated_at"}], "folders",
  "truncated", "how"}` — the workspace folder (the file tools' jail, shared by the chief and every bot with
  the file tools), 500 files, 6 folders deep; links are not followed.
- `GET /api/v1/library/file?path=notes/todo.md` → `{"ok", "path", "bytes", "readable", "truncated", "text",
  "note"}` (`text` is null for a file that is not UTF-8 text).

### 10.9 Routines

- `GET /api/v1/routines[?bot=<id>]` → `{"ok", "routines": [routine], "engine": {"running", "how"}}`.
- `POST /api/v1/routines` `{"bot": "wren", "text": "Summarise my inbox", "title": "", "schedule": {…},
  "enabled": true, "session_id": "windows-n-1a2b3c4d"}`. A schedule is `{"kind": "daily", "at": "08:30"}`,
  `{"kind": "weekly", "at": "08:30", "days": ["mon", "wed"]}` or `{"kind": "hourly", "hours": 3}`.
  `session_id` (optional) is the conversation the chief's reports go into.
- `GET | DELETE /api/v1/routines/{id}` · `PUT /api/v1/routines/{id}` `{"enabled": false}`.
- A routine: `{"id": "r-1a2b3c4d", "bot", "title", "text", "schedule", "when": "every day at 08:30",
  "enabled", "session_id", "created_at", "updated_at", "next_run_at", "last_run_at", "runs",
  "last_task_id", "last_error", "history": [{"at", "task_id", "error"}]}`.
- They run: the crew loop hands a due routine's task to its bot exactly as the owner would (`how: "routine"`,
  `door: "routine"`), so approvals, the token counter and the audit log apply. Times are the service
  machine's clock. A routine missed while the service was off runs once when it is back. A routine never
  confirms an abliterated brain: that run records `last_error` and nothing is sent.

### 10.9b Inbox

Code: `tolkienai/web/app.py` (`_inbox`, `_bot`), `tolkienai/crew/tasks.py` (`seen_at`, `mark_seen`); tests:
`tests/test_inbox.py`. The owner's single at-a-glance list — one `chat`-capability `GET`, no new storage of
its own, built from what's already tracked elsewhere.

- `GET /api/v1/inbox` (`chat`) → `{"ok", "needs_you": [approval, …], "working": [task, …],
  "to_review": [task, …], "routines": [routine, …]}`.
  - `needs_you`: every open approval (`GET /api/v1/approvals`' own shape).
  - `working`: tasks whose `status` is `queued` or `running` or `waiting-review`.
  - `to_review`: tasks whose `status` is `done` and whose `seen_at` is still `null` — finished work the
    owner has not opened yet.
  - `routines`: the same list `GET /api/v1/routines` returns.
- `seen_at`: a new field on every task (`_TASK_VIEW`), `null` until the owner reads that task's own bot's
  detail/history (`GET /api/v1/bots/{id}`) — the first such read sets it, for every task shown, and it never
  moves back to `null`. A task's `seen_at` plays no part in anything but `to_review` above.

### 10.10 Private (Q&A-only) chat

`POST /api/v1/chat` accepts `"private": true`: the brain gets this one message and nothing else — no system
prompt, no history, no soul, memory or skills, no tools — and no hand-over to a bot. The exchange is not
written into the conversation, so it never becomes context later. The token counter still counts it, and
the reply carries `"private": true`. It is per message: the app keeps the switch per device.

### 10.11 Templates

Ready-made bots and whole teams, as plain JSON files: the starters in the repo's `templates/` folder, and ones
the owner imported (kept in `~/.tolkienai/templates/`). Format, loader rules and the file layout are written at
the top of `tolkienai/crew/templates.py`. All answers carry `"ok": true`.

- `GET /api/v1/templates` (chat) → `{"templates": [card]}`; a card is `{"id", "kind": "bot"|"team", "name",
  "blurb", "category", "description", "try", "notes": [], "avatar": {"color", "glyph"}, "bots", "playbooks",
  "connectors": [], "source": "builtin"|"imported"}`. Starters first (bots, then teams), then imported.
- `GET /api/v1/templates/{id}` (chat) → `{"template": card + "members": [{"name", "blurb", "tools", "model",
  "skills", "routines"}] + "playbooks": [{"title", "summary", "steps"}]}` — what a load will create.
- `POST /api/v1/templates/{id}/load` (approvals) body `{}` → `{"kind", "template", "bots": [bot card as in GET
  /bots/{id}], "created": ["id"], "playbooks": ["play-…"], "warnings": []}`. All or nothing. 409 if a bot with
  a name in the template already exists (nothing is made) or the crew has no room. Routines arrive paused. A
  `model` this install lacks falls back to the default brain (a warning says so). A team's playbooks become
  the chief's skills named `play-<title>`.
- `POST /api/v1/templates/import` (approvals) `{"repo": "owner/repo"}` (or a github.com address) or
  `{"files": [{"path", "text"}]}` → `{"imported": [{"id", "kind", "name"}], "skipped": [{"path", "error"}],
  "repo"?}`. 400 if nothing could be imported (`skipped` lists why, when there are files). JSON only: `.yaml`
  and `.yml` files are skipped with a message. An imported id never replaces a starter or an earlier import
  (it gets `-2`, `-3`…). Nothing in a template is ever run.
- `GET /api/v1/templates/{id}/export` (chat) → the template file (`application/json`, `Content-Disposition:
  attachment`). To share something built here: `GET /api/v1/templates/{bot id}/export?from=bot` (that bot's
  card, soul, tools, permissions, access, skills and routines — never its memory, logs or picture) and
  `GET /api/v1/templates/team/export?from=team` (every bot but the chief, plus the chief's playbooks).
  The chief itself cannot be exported as a bot (400); a crew with no bots has no team (404).

## 11. Plugins and skills — branch `hermes-parity` **(all added)**

Code: `tolkienai/plugins/` (registry, skill library, one module per built-in plugin),
`tolkienai/web/plugin_routes.py`. Tests: `tests/test_plugins.py`. Every built-in feature is a
plugin; its routes (sections 12 onward) answer only while it is switched on — while it is off they answer
`409 conflict` naming the plugin and how to switch it on. A plugin can never add a route that skips the
paired-device check.

### 11.1 Plugins

- `GET /api/v1/plugins` (`chat`) → `{"ok", "plugins": [plugin], "categories": [...], "problems": [...],
  "counts": {"total", "enabled", "skills"}}`. `problems` lists local plugin folders that were not loaded
  and why (never half-loaded).
- `GET /api/v1/plugins/{id}` (`chat`) → `{"ok", "plugin": plugin + {"description", "routes", "commands",
  "has_loop"}}`.
- `POST /api/v1/plugins/{id}/enable` · `POST /api/v1/plugins/{id}/disable` (`approvals`) →
  `{"ok", "plugin"}`. Audit-logged (`plugin_enabled` / `plugin_disabled`). Takes effect at once; no restart.
- A plugin: `{"id", "name", "version", "category", "tier": "built-in"|"local"|"git", "author", "summary",
  "enabled", "default_enabled", "state": "ready"|"not_configured"|"error", "detail", "needs_secrets": [names],
  "secrets_present": [names]}`. `not_configured` means a key named in `needs_secrets` is not in
  `~/.tolkienai/secrets.env`; `detail` says which. Key values never appear anywhere in the API.
- Categories: `crew`, `automation`, `workspace`, `doors`, `media`, `tools`, `integration`, `skills`.
- **Local plugins** are folders in `~/.tolkienai/plugins/<id>/` with a `plugin.json`
  (`{"id", "name", "category", "version", "summary", "description", "author"}`) and optionally
  `skills/<name>/SKILL.md`. Data only: a manifest naming code (`module`, `code`, `entry`, `main`, `script`,
  `command`) is refused. Code comes only from a Git code plugin the owner installs with an explicit confirm
  (section 11.3).

### 11.2 Skills (the library)

- `GET /api/v1/skills[?bot=<id>]` (`chat`) → `{"ok", "skills": [skill], "count"}`. With `bot`, each skill
  also carries `"installed": true|false` for that bot.
- `GET /api/v1/skills/{name}` (`chat`) → `{"ok", "skill": skill + {"text"}}`.
- `POST /api/v1/skills/{name}/install` (`approvals`) `{"bot": "wren"}` → `{"ok", "skill", "bot", "new"}` —
  copies the skill into that bot's skills (section 10.5), `source: "library:<origin>"`. Audit-logged.
- A skill: `{"name", "title", "description", "origin": "owner"|"plugin:<id>"|"library", "available",
  "bytes", "installed_in": [bot ids], "shadows": [origins]?}`. `available` is false for a skill from a
  switched-off plugin. Sources, highest first: `~/.tolkienai/skills/`, switched-on local plugins, the
  repo's `skills/`. A skill is text only; it never adds a tool or a permission.
- `imported` on a skill says it came from a pack (below).

**Imported skill packs** (Cline / Claude Code format: `SKILL.md` + `scripts/` + `references/`):

- `POST /api/v1/skills/import` (`approvals`) `{"repo": "owner/repo/folder"}` (or the github.com address) →
  `{"ok", "skill", "notes": [text]}`. Downloads one pack at one commit, runs the security scan, writes it to the
  owner library. Installs nothing; nothing in a pack is ever run. `409` if the name is taken by another skill.
- `GET /api/v1/skills/{name}` of an imported skill also has `source`, `commit`, `license {id, from}`,
  `permissions [{id, text, answer: "yes"|"no"|"not stated", from: "source"|"owner"|null, stated}]`,
  `needs_answers`, `other_tools`, `scan {result: "clean"|"warnings"|"blocked", files_checked, findings}`,
  `review {sable: "pending"}`, `files`, `digest`. An app shows the permission list from this before install.
- `POST /api/v1/skills/{name}/permissions` (`approvals`) `{"answers": {"network": false, …}}` — only for what
  the source did not state. Ids: `files_read`, `files_write`, `commands`, `network`, `secrets`.
- Install is the same route: `{"bot", "confirm": true, "digest"}`. `409` (with the list in words) while an
  answer is missing or without confirm and the current digest, or if the files changed since the scan; `403`
  if the scan blocked it. The list describes the skill and grants nothing. A re-import clears the answers.

### 11.3 Code plugins from Git **(added at the merge, 0.6.0 — owner decision: allow)**

Code: `tolkienai/plugins/gitcode.py` (the security model is its docstring), `tolkienai/plugins/commands.py`
(`tolkienai plugin …`). Tests: `tests/test_git_plugins.py`.

- `POST /api/v1/plugins/git/preview` (`approvals`) `{"url": "https://…", "ref"?}` → `{"ok", "preview"}` —
  clones once, checks, deletes the clone; nothing is installed. `preview`: `{"url", "ref", "commit", "id",
  "name", "version", "author", "summary", "tools": [{"name", "as", "description", "parameters", "required",
  "run"}], "files": [{"path", "bytes", "sha256"}], "bytes", "security"}`. `as` is the tool name the brain
  sees: `<plugin id>__<tool>`.
- `POST /api/v1/plugins/git/install` (`approvals`) `{"url", "ref"?, "commit", "confirm": true}` → `{"ok",
  "installed": true, …preview, "plugin", "next"}`. Without `"confirm": true` or `commit`: 400. If the
  repository is no longer at the previewed `commit`: 409 and nothing is installed. An id already in use: 409.
  The plugin installs **switched off** (switch it on with section 11.1). Audit: `code_plugin_installed`.
- `POST /api/v1/plugins/git/{id}/remove` (`approvals`) `{"confirm": true}` → `{"ok", "removed"}`. Its tools stop
  at once; its code folder is deleted. Audit: `code_plugin_removed`.
- A Git plugin in the plugin list has `"tier": "git"` and, in detail, `"source": {"url", "ref", "commit",
  "installed_at"}` and `"tools": [names]`. `"state": "error"` when its files no longer match the hashes pinned
  at install (its tools are refused until it is reinstalled).
- What it may be: `plugin.json` with `"kind": "code"` and `tools` (1–16), each `{"name", "description",
  "parameters": {name: description}, "required", "run": ["python3"|"sh", "<script in the repo>"]}`. No
  routes, slash commands, loops or imports into the service. https only, no credentials in the URL, no
  symlinks, ≤ 300 files, ≤ 5 MB; control, escape or direction characters anywhere in the manifest or a file
  name are refused (they could redraw a preview or an approval card).
- How a tool runs: only when the chief asks for it, through the tool gate — audit-logged, refused while
  command execution is off, files re-hashed, **the owner asked every time** (approval `kind: "plugin_tool"`,
  showing plugin, commit, program line, every argument whole and their sha256; text arguments only, at most
  2,000 characters of JSON, else refused), then from a freshly copied and re-checked copy of the code, once,
  in the command sandbox (no network; `~/.tolkienai`, `~/.ssh`, `~/.gnupg`, `~/.hermes` hidden; 30 s). Never
  grantable to a crew bot. The arguments arrive as one JSON object in the script's last argument; stdout is
  the result (marked untrusted). Like an approved command, a run can reach other files the user can, and the
  sandbox has no PID namespace (hardening both is a follow-up).
- Installs and removals made from the terminal are picked up by the running service without a restart.

## 12. Agent Importers — plugin `agent-importers` **(added)**

Move a bot here from another app. Code: `tolkienai/plugins/importers.py`; tests: `tests/test_parity_importers.py`.

- `GET /api/v1/import/prompt` (`chat`) → `{"ok", "prompt", "steps": [...]}` — the message the owner sends
  to the bot in the other app. It asks for sections `### NAME`, `### ROLE`, `### PERSONALITY`, `### MEMORY`,
  `### SKILL: <name>` (one per skill) and `### TOOLS`, and for no secrets.
- `POST /api/v1/import/preview` (`chat`) `{"text": "<the reply>" | "file": {"name", "content_base64"},
  "from": "OtherApp", "name": "<rename>"?}` → `{"ok", "from", "preview": {"bot": {"name", "role",
  "personality", "tools": []}, "memory_lines", "skills": [{"name", "bytes"}], "tools_asked", "tools_note",
  "name_taken", "warnings"}}`. Creates nothing. A JSON object with the same keys is accepted too.
- `POST /api/v1/import` (`approvals`) — the same body plus `"confirm": true` → `{"ok", "created": {"bot",
  "skills", "memory"}, "plan", "problems", "warnings"}`. `409 conflict` if the name is taken (send `name`).
  Audit-logged (`bot_imported`).
- Tools never carry over: an imported bot starts chat-only; `tools_asked` lists what it used elsewhere so the
  owner can grant them in its settings. Memory goes to its MEMORY.md, skills to its skills
  (`source: "import:<from>"`). A reply that looks like it holds a key or password is flagged in `warnings`.

## 13. Advanced Delegation — plugin `advanced-delegation` **(added)**

Model routes and profile routes on top of the chief's word-match routing, which stays the default and is
unchanged. Code: `tolkienai/plugins/delegation.py` (+ hooks in `tolkienai/crew/chief.py`);
tests: `tests/test_parity_delegation.py`.

- `GET /api/v1/delegation` (`chat`) → `{"ok", "settings", "brains": [{"name", "label", "kind", "routable"}],
  "tools": [...], "default_routing"}`.
- `PUT /api/v1/delegation` (`approvals`) — the whole settings object → `{"ok", "settings"}`. Audit-logged.
  ```
  {"model_routes": {"enabled": true, "default": "fast", "routes": {
       "fast": {"brain": "gemini", "label": "quick answers", "when": ["quick", "short"]},
       "deep": {"brain": "chatgpt", "label": "careful work", "when": ["analyse"]}}},
   "profile_routes": {"enabled": true, "profiles": {
       "reviewer": {"instructions": "Point out problems only.", "tools": ["read_file"], "route": "deep",
                    "when": ["proofread"]}}}}
  ```
  Refused (400): an abliterated brain as a route, an unknown brain, a tool name outside the five tools, a
  profile `route` that is not a model route, names that are not lower-case-dash.
- `POST /api/v1/delegation/preview` (`chat`) `{"text", "bot"?}` → `{"ok", "bot", "bot_why", "plan"}` — what the
  chief would pick; nothing is queued.
- How the chief picks, per task, for free (word matching, no brain call): a leading `#name` tag in the task
  names a route or profile (and is taken off the task); else the entry whose `when` words the task mentions;
  else the default route. A profile can bring its own route. A task carries `"delegation": {"route", "brain",
  "route_why", "profile", "profile_why", "instructions", "tools"}`, and the chief's hand-over sentence says
  "Model route: deep (the chatgpt brain) …" / "Profile: reviewer …".
- The terminal too (owner decision at the merge, 0.6.0): `tolkienai task assign` consults the same routes
  (`crew/commands.py` `crew_for` → `wire_delegation`), reading the same `delegation.json` and plugin switch.
- Guarantees: a profile's tools are intersected with the bot's own (never widened); the chief is never given a
  profile; a bot on an abliterated brain is never re-routed; if a route's brain is gone when the task starts,
  the task runs on the bot's own brain and its progress says so.

## 14. Scheduled jobs — plugin `scheduled-jobs` **(added)**

Cron-like jobs run by the service. Code: `tolkienai/plugins/scheduler.py`, `tolkienai/cron.py`;
tests: `tests/test_parity_jobs.py`. Routines (10.9) are unchanged and separate.

- `GET /api/v1/jobs` (`chat`) → `{"ok", "jobs": [job], "kinds": ["chat", "act"], "engine": {"running",
  "poll_s", "min_gap_s"}}`.
- `POST /api/v1/jobs` (`approvals`) `{"prompt", "schedule": "0 8 * * mon-fri", "kind": "chat"|"act",
  "title"?, "bot"?, "brain"? (chat jobs only), "session_id"?, "enabled"?}` → `{"ok", "job"}`.
- `GET /api/v1/jobs/{id}` (`chat`) · `PUT /api/v1/jobs/{id}` (`approvals`) `{"title"?, "prompt"?, "schedule"?,
  "enabled"?}` · `DELETE /api/v1/jobs/{id}` (`approvals`) → `{"ok", "deleted"}`.
- `POST /api/v1/jobs/{id}/enable` · `POST /api/v1/jobs/{id}/disable` (`approvals`) → `{"ok", "job"}`.
- `POST /api/v1/jobs/{id}/ask-again` (`approvals`) — a refused / lapsed act job files a new approval request.
- `POST /api/v1/jobs/{id}/run` (`approvals`) — run it now → `{"ok", "run": {"at", "status", ...}}`.
- A job: `{"id": "j-1a2b3c4d", "title", "kind", "prompt", "schedule", "bot", "brain", "session_id",
  "enabled", "state": "active"|"awaiting_approval"|"refused", "approval_id", "needs_approval", "created_at",
  "updated_at", "next_run_at", "last_run_at", "runs", "running", "last_error", "last_result",
  "history": [{"at", "status": "done"|"handed"|"failed", "turn_id"?, "task_id"?, "preview"?, "error"?}]}`.
- **chat** jobs read and answer only: a turn on the `jobs` door, which has no tools. No approval needed. The
  exchange goes into `session_id` (default `job-<id>`), readable with `GET /api/v1/chat/history`.
- **act** jobs are handed to a bot (default the chief) as a crew task (`how: "job"`, `door: "job"`,
  `by: "job:<id>"`), so every tool call still goes through the allowlist and asks the owner when it is not on
  it. Creating one — or changing its prompt or schedule — files a request of kind `scheduled_job` in the normal
  approval queue (`GET /api/v1/approvals`; decide with the usual approve/deny). The job does not run until the
  yes; no answer in 10 minutes is no (`state: "refused"`). An answer only settles the request the job is waiting
  on now (an older yes never activates a changed job). The bot's Access settings apply: a device the bot does not
  take work from cannot make an act job for it (`403`).
- Schedules: five-field cron (`*`, numbers, lists, ranges, `*/n` steps, `jan`…, `sun`…), or `@hourly`,
  `@daily`, `@weekly`, `@monthly`, `@yearly`. Faster than every 5 minutes is refused. Service machine's local
  time. A job missed while the service was off runs once when it is back. A job never confirms an abliterated
  brain.

## 15. Artifacts — plugin `artifacts` **(added)**

Files the agent makes, with the turn that made them. Code: `tolkienai/plugins/artifacts.py` (+ a listener
hook on the tool gate, `ToolGate.listeners`); tests: `tests/test_parity_artifacts.py`.

- `GET /api/v1/artifacts[?kind=code|document|image|audio|data|other&session=<id>&bot=<id>]` (`chat`) →
  `{"ok", "artifacts": [artifact], "count", "kinds"}` — newest first.
- `GET /api/v1/artifacts/{id}` (`chat`) → `{"ok", "artifact": artifact + {"history": [version],
  "on_disk": {"present", "bytes", "changed_since"} | {"present": false, "why"}}}`. `changed_since` is true when
  the file was edited after the agent last wrote it.
- `GET /api/v1/artifacts/{id}/content` (`chat`) → the file's bytes, `Content-Disposition: attachment`.
  Images, audio and PDF go out with their own type; other text as `text/plain`; anything else as
  `application/octet-stream` — nothing is ever served as a page. Read from the workspace jail only (no links,
  no `..`); at most 25 MB.
- `DELETE /api/v1/artifacts/{id}` (`approvals`) → `{"ok", "forgotten", "note"}` — removes the record only; the
  file stays in the workspace (nothing here can delete files).
- An artifact: `{"id": "f-1a2b3c4d", "name", "path", "kind", "bytes", "sha256", "created_at", "updated_at",
  "versions", "created_by": {"session", "turn_id", "door", "brain", "bot", "task_id", "source"}, "last_by": {…}}`.
  A version: `{"at", "bytes", "sha256", "session", "turn_id", "door", "brain", "bot"?, "task_id"?, "source"}`.
- Recorded while the plugin is on: each successful `write_file` (source `write_file`); other plugins record
  what they make (source `music`, `browser`, …).

## 16. Projects — plugin `projects` **(added)**

Group conversations and work by project. Code: `tolkienai/plugins/projects.py`; tests:
`tests/test_parity_projects.py`.

- `GET /api/v1/projects[?archived=1]` (`chat`) → `{"ok", "projects": [project], "item_types"}`.
  `GET /api/v1/projects?type=session&ref=web` → `{"ok", "project": project | null}` — which project holds it.
- `POST /api/v1/projects` (`approvals`) `{"name", "description"?}` → `{"ok", "project"}` (`409` on a name taken).
- `GET /api/v1/projects/{id}` (`chat`) → `{"ok", "project": project + {"items": [{"type", "ref", "added_at",
  "by", "present", "title", …}]}}` — each item described (a conversation's title or first message, a task's
  bot and status, an artifact's name and kind, a job's state); `present: false` if it is gone.
- `PUT /api/v1/projects/{id}` (`approvals`) `{"name"?, "description"?, "archived"?}`.
- `DELETE /api/v1/projects/{id}` (`approvals`) → removes the grouping only.
- `POST /api/v1/projects/{id}/items` (`approvals`) `{"type": "session"|"thread"|"task"|"job"|"artifact",
  "ref"}` → `{"ok", "project", "item", "moved_from": {"id", "name"} | null}`. The item must exist; an item is in
  at most one project, so assigning moves it.
- `POST /api/v1/projects/{id}/items/remove` (`approvals`) `{"type", "ref"}` → `{"ok", "project"}`.
- A project: `{"id": "p-1a2b3c4d", "name", "description", "archived", "created_at", "updated_at",
  "counts": {"session", "thread", "task", "job", "artifact"}, "items_total"}`. All changes are audit-logged.

## 17. The Discord door — plugin `discord-door` **(added)**

Chat-only, to start. Code: `tolkienai/plugins/discord.py`; tests: `tests/test_parity_discord.py`.

- `GET /api/v1/doors/discord` (`status`) → `{"ok", "door": {"state", "detail", "token_present", "owner_set",
  "servers", "channels", "guests", "guest_turns_per_hour", "watching", "refused_channels", "how", "tools":
  false}}`. Never the token.
- Setup (owner, on the server): `DISCORD_BOT_TOKEN=…` in `~/.tolkienai/secrets.env`; in
  `~/.tolkienai/config.json`: `"discord": {"owner_id": "<your user id>", "guild_ids": [...], "channel_ids":
  [...], "guest_user_ids": [...], "guest_turns_per_hour": 30}`; switch the plugin on. Without the token the
  plugin is `not_configured` and does nothing.
- Transport: polling Discord's REST API (no gateway socket, no webhook, no open port). The first look at a
  channel starts from "now": old messages are never answered.
- Who is answered: DMs from the owner and listed guests; in a server, only allowlisted channels of allowlisted
  servers, and only messages that mention the bot or reply to it. Everyone else: silence.
- Shapes: the owner's DM is the private `discord` door (the owner's history and standing context; no tools,
  so no approvals). Everyone else — and the owner inside a server channel, where everyone reads the answer —
  is on the public `discord_guest` door: own history per person, never the owner's data, no tools, at most
  `guest_turns_per_hour` (≤ 30, enforced by config validation) per person, with one notice when the limit is
  reached. Replies are scrubbed of secret values, split at 2000 characters, and never ping anyone.
- Core change that goes with it: `Agent.turn` adds the owner's standing context (soul, memory, skills) only on
  private-domain doors.
- Slack and Teams doors: not built (follow-ups).

## 18. ElevenLabs Music — plugin `elevenlabs-music` **(added)**

Key-gated: `ELEVENLABS_API_KEY` in `~/.tolkienai/secrets.env`. Code: `tolkienai/plugins/music.py`; tests:
`tests/test_parity_music.py`.

- `GET /api/v1/music` (`chat`) → `{"ok", "state": "ready"|"not_configured", "detail", "made_today": [{"epoch",
  "path", "seconds", "bytes", "by"}], "max_per_day", "seconds": {"min": 10, "max": 300}}`.
- `POST /api/v1/music` (`approvals`) `{"prompt", "seconds": 10..300 (default 30), "instrumental"?: bool}` →
  `{"ok", "music": {"path": "music/<time>-<slug>.mp3", "seconds", "bytes", "artifact": artifact | null,
  "left_today"}}`. Without a key: `409 conflict` with what to set. ElevenLabs refusing or unreachable:
  `502 brain_error` (the key is never in the message). More than `music.max_per_day` (default 10) in 24 hours:
  `429 rate_limited`.
- The audio goes into the workspace under `music/` (a new file every time) and, with the Artifacts plugin on,
  is recorded as an `audio` artifact (`source: "music"`) — fetch it with `GET /api/v1/artifacts/{id}/content`.
- It is the owner's action only: the agent has no music tool. Calls `POST https://api.elevenlabs.io/v1/music`
  (MP3 44.1 kHz/128 kbps); confirm the request shape against ElevenLabs' current docs when the key is installed.

## 19. Browser — plugin `browser` (an agent tool, no routes) **(added)**

A plain text browser the chief can drive. Code: `tolkienai/plugins/browser.py` (+ `ToolGate.register`, the one
way a plugin adds a tool); tests: `tests/test_parity_browser.py`. It adds no HTTP route: it shows up in
`GET /api/status` → `tools` (`"browser"`) while the plugin is on, and its steps appear in the audit log and,
when it asks, in `GET /api/v1/approvals` as requests of kind `browser`.

- Tool `browser`, `action`: `open` (`url`), `read`, `click` (`link`: number), `fill` (`form`: number, `fields`:
  {name: value}), `submit` (`form`), `back`. Text only: no JavaScript, no cookies kept, no logins, no uploads.
- `open` / `click` follow web_fetch's rule: public http(s) addresses only (never this machine, the home network
  or the tailnet), redirects re-checked, https→http refused, size-capped; an address the owner linked in the
  conversation opens at once, any other asks the owner first (`browser: GET <url>`).
- `fill` changes the form in memory; nothing is sent. Password and file fields are refused.
- `submit` always asks the owner first; the approval card's action names the method, the address and every
  field with its value (a submission too long to show whole — over 2,000 characters — is refused, never cut);
  a 307/308 redirect that would resend the form's data to another site is refused (`browser: submit form POST https://… with q='leek', …`). A form sending from an https
  page to an http address is refused.
- Offered to the chief only, and only while the plugin is on; a crew bot can never be given it. It identifies
  itself honestly (`User-Agent: TolkienAI/0 (personal text browser; no JavaScript)`); there are no
  stealth/anti-detection features (Camofox-style browsing is a separate owner decision).

## 20. MCP server — plugin `mcp-server` **(added)**

TolkienAI's API over the Model Context Protocol. Code: `tolkienai/plugins/mcp.py`; tests:
`tests/test_parity_mcp.py`. Standard library only.

- `POST /api/v1/mcp` (`chat`, plus whatever each tool's route needs) — one JSON-RPC 2.0 message per request,
  answered with one JSON response (MCP Streamable HTTP without the optional SSE stream; `GET` → 405). A
  notification gets `202` and no body. Batches are refused. A request carrying an `Origin` that is not this
  service's own host is refused (`403`) — MCP's DNS-rebinding rule. Protocol versions accepted:
  `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`.
- Methods: `initialize`, `ping`, `tools/list`, `tools/call`, `resources/list`, `resources/templates/list`,
  `resources/read`.
- Tools (each one calls the matching API route with the caller's own token, so a device's capabilities apply
  exactly as in the API; a refusal comes back as a result with `isError: true` and the API's error object):
  `chat` (POST /api/v1/chat, default `session_id` "mcp"), `chat_history`, `list_bots`, `give_bot_task`, `usage`,
  `list_plugins`, `list_skills`, and — only while their plugins are on — `list_artifacts`, `list_projects`,
  `list_jobs`.
- Resources (read-only JSON): `tolkienai://status`, `tolkienai://usage`, `tolkienai://bots`,
  `tolkienai://plugins`, `tolkienai://skills`, and the template `tolkienai://sessions/{session_id}`.
- **No approvals over MCP**, by design: there is no tool to list or decide approvals. An outside AI holding a
  token can never approve what it asked for; the owner decides on their own surfaces.
- stdio for desktop MCP clients: `tolkienai mcp-stdio [--url …]`, with the device token in the environment
  variable `TOLKIENAI_MCP_TOKEN` (never on the command line). One JSON-RPC message per line each way.

## 21. Slash commands — every door **(added)**

One set of commands for the terminal, the apps, Telegram and Discord. Code: `tolkienai/slash/` (one module per
command group), `tolkienai/sessions.py` (the conversation store), `tolkienai/exporting.py`; tests:
`tests/test_parity_session_cmds.py` and one test file per later group.

- `GET /api/v1/slash` (`chat`) → `{"ok", "commands": [{"name", "aliases", "usage", "summary", "group",
  "capability", "doors"}], "count", "door"}` — the command palette for this device's door.
- `POST /api/v1/slash` (`chat`) `{"session_id", "text": "/history 10"}` → `{"ok", "reply": {"text",
  "session_id"?, "send"?, "prefill"?, "clear_screen"?, "redraw"?, "file"?: {"name", "content_type", "bytes",
  "content_base64"}, "data"?}, "session_id"}`. The app carries out the effects: switch to `session_id`;
  post `send` to `POST /api/v1/chat`; put `prefill` in the input box; offer `file` as a download. A command
  needing `approvals` answers in plain words on a device without it. Unknown command: `404`. Crew threads:
  `400`. Each use is audit-logged (`slash_command`, the command word only).
- Session group (all doors): `/new [name]` · `/reset` (= /new) · `/clear` · `/history [N | all]` ·
  `/save <json|md|html> [filename] [redact]` (bare `/save` shows usage) · `/retry` · `/title [name]` ·
  `/undo [N]` · `/rewind [N | fork N]`. `/undo`, `/retry` and `/rewind` drop messages from what the brain sees;
  the dropped ones stay in the conversation file under `rewinds`. `/save` always takes out the service's
  secret values; `redact` also takes out e-mails, phone and card-like numbers, keys and bearer tokens.
- Terminal group: `/redraw` (terminal only) · `/commands` (= `/palette`, every door).
- Telegram: `/new`, `/clear`, `/history`, `/save` (sent as text), `/retry`, `/title`, `/undo`, `/rewind`.
  Discord: the same, in the owner's DM only; a guest's `/history` is just a chat message.
- Prompt group (item 11): `/prompt [initial text]` · `/compose` (= /prompt) — in the terminal, opens `$VISUAL` /
  `$EDITOR` on a markdown file and sends what you save; in the apps the reply is `prefill` + `data.compose:
  true` (open your own composer). `/queue [<prompt> | list | edit N <prompt> | rm N | move A B | clear | next]`
  · `/q` — per-conversation queue (at most 20); the terminal sends it by itself after each turn, an app asks
  for the next one with `/queue next` (its reply's `send`). `POST /api/v1/chat` answers carry
  `"queued": {"count", "next"}` while prompts wait. `/steer <message>` — delivered to the running turn right
  after its next tool call (inside that tool round's results, as `owner_message`, marked as the owner's), and
  logged in the turn's `tools_used` as `(steer)`; with nothing running it joins the next message; at most five
  wait. `/aside <question>` — answered from a copy of the conversation with no tools; the conversation itself
  is not changed (the copy is kept, marked `closed`).
- Checkpoints group (item 12; terminal and apps; `approvals`): `/rollback [N] [--all]` — lists workspace
  checkpoints (one is taken automatically just before the agent's first file write in each turn), or restores
  one: files the agent left are restored, files the owner edited by hand since are kept (unless `--all`), files
  made after the checkpoint are moved to `workspace/.rollback-kept/<id>/` (never deleted), and a "before
  rollback" checkpoint is taken first (`data.before`). `/snapshot [create [reason] | restore <id|N> [--yes] |
  prune [keep]]` · `/snap` — zip snapshots of config + state (`config.json`, bots and their files, commands,
  routines, plugins, jobs, projects, delegation, artifacts, `state/`); never `secrets.env`, sign-ins or the audit
  log. Restore without `--yes` only says what it would overwrite; with it, it snapshots the current state first.
  Code: `tolkienai/checkpoints.py` — `restore_point(home, workspace, reason)` is the shared "restore point first"
  for Tech Support Mode's fix half (not built yet).
- Builder group (item 13; terminal and apps; `approvals`): `/worktree [new [name] | list | prune [--dry-run]]` —
  isolated working trees of the repo under `<repo>/.build/wt-<name>`, made the way the builder-driver makes a
  build's staging copy: a standalone `git clone --no-hardlinks` at the live commit with its remote removed.
  Deliberately not `git worktree` (that would share the live repo's `.git`). `list` shows yours (`wt-…`) and the
  builder's (`build-…`) with uncommitted changes and commits; `prune` removes only your unchanged trees.
- Background group (item 14): `/bg <prompt>` (terminal and apps) — runs the prompt as a turn in a new
  conversation (`data.session_id`) on a background thread, at most three at once, under the same door rules
  (tools, allowlist, approval queue); its answer is reported into the asking conversation as a message with
  `kind: "background"`. `/stop` (`approvals`) — marks every background turn stopped, abandons the approvals
  they wait on (so nothing runs and they stop waiting), drops their answers; crew tasks are not killed mid-step.
  `/agents` · `/tasks` (all doors) — the crew and what each bot is doing, open crew tasks, background turns,
  approvals waiting.
- Handoff group (item 15; all doors): `/handoff <telegram|discord>` — carry on this conversation in that door:
  a note goes into `<home>/state/handoffs.json`, the door picks it up within seconds (Telegram's watcher,
  Discord's poll), switches the owner's chat to the conversation and says "Continuing … here". This
  conversation is unchanged. A door that is not set up is refused in plain words. `/branch [--here] [name]` ·
  `/fork` — a copy of this conversation (`forked_from`); `--here` switches to it in this door, otherwise it is
  handed to the owner's messaging door (Telegram if set up, else Discord) and you stay in the original. Notes
  older than an hour are dropped. Slack / Matrix doors do not exist.
- Context group (item 16; all doors): `/compress [here [N] | focus <topic> | --preview | --dry-run]` ·
  `/compact` — the messages before your last N turns (default 4) become one summary message (`kind:
  "summary"`); `focus` keeps what matters for a topic. The summary is written in private mode (the brain sees only
  the transcript; no system prompt, no tools; counted). `--preview` / `--dry-run` only say what would happen
  (`data.messages_replaced`, `chars_replaced`). The replaced messages stay in the file under `compressions`; if the
  conversation changed meanwhile, nothing is changed.
- Learning group (item 17; all doors): `/journey [list [N] | bot <id> [N] | show <change id>]` · `/learning` ·
  `/memory-graph` — **the memory log** (owner decision at the merge, 0.6.0): every change the owner made to
  any bot's memory (section 10.4's `memory/changes`), newest first, across all bots, the chief included.
  `data`: `{"view": "memory_log", "memory_built": false, "changes": [{"bot", "bot_name", "id", "at", "file",
  "action", "by", "by_name", "added", "removed", "summary", "undo_of", "undone_by"}], "count", "source"}`;
  `show` adds `data.change` with its `diff`. Default 20, at most 100. `edit` / `delete` are kept for learned
  entries (Slice 4) and say how to change or undo memory today. It writes nothing.

## 22. Connection modes (Gateways) **(added)**

The service half of the client's connection picker. Code: `tolkienai/gateway.py`, `tolkienai connect`; tests:
`tests/test_parity_gateway.py`. Extends the direct-connect slice; it does not replace it.

- `GET /api/v1/gateway` (`status`) → `{"ok", "server": {"name", "version", "bind", "port"}, "default": "local",
  "modes": [mode], "cloud": null}`. Modes, in order:
  `local` (`url`: `http://127.0.0.1:8787`, `works_offline`), `remote` (`addresses` this server answers on — its
  tailnet bind and `service.allowed_hosts`; empty when it is loopback-bound behind `tailscale serve`), `ssh`
  (`tunnel` template, `ssh_options`, `start_backend`), and `lan` / `relay` with `available: false, planned:
  "direct-connect slice"`. There is no cloud mode.
- Terminal (a client machine): `tolkienai connect local [--name N]` · `tolkienai connect remote <address> [--name
  N]` (checks `GET /api/health` answers as TolkienAI) · `tolkienai connect ssh <user@host> [--local-port 18787]
  [--remote-port 8787] [--start] [--name N]` (opens `ssh -N -L 127.0.0.1:<local>:127.0.0.1:<remote>` with
  `BatchMode=yes, PasswordAuthentication=no, KbdInteractiveAuthentication=no, PreferredAuthentications=publickey,
  StrictHostKeyChecking=yes` — key-based, known hosts only — waits until TolkienAI answers through it, and with
  `--start` runs `systemctl --user start tolkienai.service` on the server first) · `tolkienai connect list`.
  Saved connections go to `<home>/connections.json`: addresses and ports only, never a token.

## 23. Backup & Transfer **(added)**

A portable file of TolkienAI's settings and state, made with the snapshot code (`tolkienai/checkpoints.py`).
Code: `tolkienai/web/settings_routes.py`, `tolkienai backup`; tests: `tests/test_parity_backup.py`.

- `GET /api/v1/backup` (`status`) → `{"ok", "snapshots": [{"id", "created_at", "reason", "files", "bytes"}],
  "never_included"}`.
- `POST /api/v1/backup/export` (`approvals`) `{"reason"?}` → the backup file itself: `application/zip`,
  `Content-Disposition: attachment`, header `X-Snapshot-Id`. It holds `config.json`, the bots and their files
  (memory, skills, pictures), commands, routines, plugins, jobs, projects, delegation, artifacts, the skill
  library and `state/` (conversations, counters, queues). Never: `secrets.env`, sign-ins, the audit log, pending
  approvals, build jobs, paired devices (`state/nodes.json` — a restore never brings back a revoked device) and
  the doors' own state. Member names must be in plain form (no `.`, empty or `..` parts, no backslashes).
- `POST /api/v1/backup/upload` (`approvals`) `{"content_base64", "upload_id"?}` → `{"ok", "upload_id",
  "bytes"}` — the API takes at most 256 KB a request, so a file goes up in pieces (send the first piece without
  `upload_id`, the rest with the one it gave). At most 200 MB.
- `POST /api/v1/backup/import` (`approvals`) `{"upload_id" | "snapshot", "confirm"?}` → `{"ok", "import":
  {"snapshot", "created_at", "files", "would_overwrite", "would_add", "restored", "before"?, "note"}}`. Without
  `"confirm": true` nothing changes — the answer says what would be overwritten. With it, a snapshot of the
  current state is taken first (`before`; importing that one undoes the restore), then the file is restored.
  A file that is not a TolkienAI snapshot, or holds anything it must not, is refused. Restart the service
  afterwards.
- Terminal: `tolkienai backup list | export FILE | import FILE [--yes]`.

## 24. Settings the apps use, and sessions **(added)**

Code: `tolkienai/owner_settings.py` (stored in `<home>/settings.json`), `tolkienai/web/settings_routes.py`;
tests: `tests/test_parity_settings.py`. Every change is audit-logged (`settings_changed`).

- `GET /api/v1/settings` (`status`) → `{"ok", "settings": {"notifications", "safety", "web"}, "sections",
  "client_half"}`. `client_half` names what the apps keep themselves: appearance and the accent colour,
  keyboard shortcuts, voice, how desktop alerts look, playing the sound.
- `GET /api/v1/settings/notifications` (`chat`) → `{"ok", "notifications": {"mute_interface_sounds",
  "completion_sound", "alerts": {"approval_needed", "task_done", "task_failed", "turn_done", "job_done"}},
  "sound_presets": ["none", "soft-chime", "three-note", "bell", "pop", "wood-block"], "alerts", "note"}`.
  `PUT /api/v1/settings/notifications` (`approvals`) with any of those keys. The service stores the choice;
  the apps play the sound.
- `GET /api/v1/alerts?since=<cursor>&bot=<id>` (`chat`) → `{"ok", "alerts": [{"id", "event", "bot", "title",
  "body", "at", "task_id", "approval_id"}], "next_since"}`. A cursor poll over the audit log — Android
  long-polls this for background notifications instead of holding a socket; pass back the previous
  `next_since` to get only what's new. `bot` narrows to one bot's own alerts (10.5 above resolves that bot's
  prefs); omit it to poll every bot the caller can see, each filtered by its own resolved prefs. `event` is
  one of `approval_needed`, `task_done`, `task_failed`, `message`, `job_done` (an `act` job finishing; a
  `chat`-kind routine still carries no bot and so still never surfaces here) and `turn_done` (an ordinary
  owner<->chief chat turn finishing; never the reply text, just that it ended).
- `GET /api/v1/settings/safety` (`status`) → `{"ok", "safety": {"policy": "STRICT", "unknown_commands",
  "auto_approve", "commands": {"enabled", "config_allows"}, "approval_timeout_s", "approval_timeout_max_s",
  "allowlist": {"version", "problem", "forms": [{"id", "command", "purpose", "net", "usable", "on"}], "note"},
  "bots": {"<id>": {"tools", "ask_first"}}, "saved"}}`.
  `PUT /api/v1/settings/safety` (`approvals`) `{"commands_enabled"?, "approval_timeout_s"? (30 … the configured
  deadline, or null), "forms_off"? ["L01", …]}` — **only ever tighter**: commands can be switched off (never on
  past the configuration), the deadline only shortened, approved forms only switched off (a form that is off
  asks first) and back on. Nothing can be added to the allowlist here (it changes only through
  `docs/ALLOWLIST-APPROVED.md`), and nothing is ever approved automatically. Per-bot "ask first" rules are
  shown here and edited in each bot's Permissions (section 10.2). In force at once and after a restart.
- `GET /api/v1/settings/workspace` (`status`) → `{"ok", "workspace": {"root", "fixed": true, "why", "rules"}}`.
  Read-only: the file jail's place and rules are fixed in code (`PUT` → 405).
- `GET /api/v1/settings/web` (`status`) → `{"ok", "web": {"web_fetch", "owner_linked_only": true, "rule",
  "methods", "private_addresses", "timeout_s", "max_bytes", "max_redirects", "browser_plugin"}}`.
  `PUT /api/v1/settings/web` (`approvals`) `{"web_fetch": false|true}` — switches web fetch AND the browser tool
  off (or back on); a switched-off tool is neither offered nor run. The owner-linked rule is fixed on.
- `GET /api/v1/tasks/{id}/events` -- item #47 (live task progress). Always 501 `not_implemented`;
  see section 31.
- `GET /api/v1/settings/walkthrough` (`status`) → `{"ok", "walkthrough": {"completed"}, "note"}`. `completed`
  gates a new bot's starting tools (item #53): false = every new bot (the chief included) starts chat-only;
  true = a new bot starts with the basic read-only abilities on.
  `PUT /api/v1/settings/walkthrough` (`approvals`) `{"completed": true}` marks it done. One-way: `completed`
  can never be set back to false here -- a bot's tools are switched off in its own settings instead.
- `GET /api/v1/settings/second-look` (`status`) → `{"ok", "second_look": {"enabled", "checker_brain"}, "note"}`.
  "Second look" (item #57) is a second brain that checks a finished answer against the request before it
  ships (up to 3 checks, 2 fixes), off by default; empty `checker_brain` uses the free-tier default. A bot's
  own `second_look` field (true/false/null) overrides this default for that bot; it never runs in private
  mode, whatever either setting says.
  `PUT /api/v1/settings/second-look` (`approvals`) `{"enabled"?: bool, "checker_brain"?: string}`.
- `GET /api/v1/settings/reasoning` (`status`) → `{"ok", "reasoning": {"default_level"}, "note"}` — the owner-wide
  default for how hard a brain thinks before it answers (item #0). Levels: `off`, `low`, `medium` (default),
  `high`, `max`. A bot's own `reasoning_level`, a conversation's override, or a task's own level each narrow
  this further, in that order.
  `PUT /api/v1/settings/reasoning` (`approvals`) `{"default_level"?: "off"|"low"|"medium"|"high"|"max"}`.
- `GET /api/v1/settings/standing-preferences` (`status`) → `{"ok", "standing_preferences": {"text"}, "note"}`
  — one preference text the owner sets once (item #4), folded into every bot's system prompt on a private
  door alike (the chief and every crew bot), never shown on a public door.
  `PUT /api/v1/settings/standing-preferences` (`approvals`) `{"text": string}` (at most 2000 characters) —
  takes effect at once, no restart.

- `GET /api/v1/settings/backup-model` (`status`) → `{"ok", "backup_model": {"enabled", "provider", "model", "picked",
  "default": "gemini", "rule", "saved": {"enabled"?, "provider"?, "model"?}, "providers": [{"id", "label", "status",
  "detail", "models": [...]}]}}` — the backup brain (config shape `agent.backup`). `provider`/`model` are what is in
  force (`picked: false` = nothing chosen, so the Gemini free tier on its own configured model); `providers` is
  what can be picked, each with the models it is known to offer (never an invented one).
  `PUT /api/v1/settings/backup-model` (`approvals`) `{"enabled"?: bool, "provider"?: id, "model"?: id}` (`null`
  returns a field to the configured value; `""` provider = the Gemini default; a new provider with no `model` starts
  on its own model) — validated against the configured brains and the provider catalog, 400 on anything that
  names nothing real; takes effect at once, no restart. Rule: if the chosen brain fails BEFORE it produced
  anything (not signed in, no key or credits, cannot connect, timed out with nothing said) the backup is tried
  once; a failure partway through is never retried; if the backup fails too the error names both. A turn the
  backup answered carries `"failover": {"primary", "error", "backup", "model", "outcome"}`, its `text` starts with
  "Answered by <backup> — <primary> was down", and the audit log gets a `brain_failover` record. (Not the
  Backup & Transfer snapshots above — those are `/api/v1/backup`.)
- `GET /api/v1/sessions[?include_closed=1&door=<door>&domain=private|public|all]` (`chat`) → `{"ok", "sessions":
  [{"id", "title", "door", "domain", "created_at", "updated_at", "messages", "user_turns", "closed", "closed_at",
  "forked_from", "preview"}]}` — open conversations, newest first (default domain `private`; `closed_at` is null
  when open; crew threads are listed per bot instead).
  `POST /api/v1/sessions/{id}/close` (`approvals`) → `{"ok", "closed", "already_closed", "approvals_abandoned",
  "note"}` — **Close** keeps the history: the conversation is flagged closed (`closed_at`) and no longer listed;
  its waiting approvals are abandoned and its /queue and /steer emptied. Closing a closed one is a no-op success.
  `POST /api/v1/sessions/{id}/reopen` (`approvals`) → `{"ok", "reopened", "already_open", "note"}` — back in the
  open list.
  `DELETE /api/v1/sessions/{id}` (`approvals`) → `{"ok", "deleted", "note"}` — **Delete** removes the history for
  good (file and lock file; no undo). The audit log records `session_closed` / `session_reopened` /
  `session_deleted` with the id, domain, door and who — never message content.
  All three: unknown id → 404 `not_found`; a bad id (or a crew thread) → 400; a turn running in that
  conversation → 409 `conflict`.
  `GET /api/v1/sessions/{id}/reasoning` (`chat`) → `{"ok", "session", "reasoning_level", "fast_mode"}` — this
  conversation's own override (item #0, layer 3): `null` follows the bot's own setting, or failing that the
  owner's global default.
  `PUT /api/v1/sessions/{id}/reasoning` (`approvals`) `{"level"?: "off"|"low"|"medium"|"high"|"max"|null,
  "fast_mode"?: bool|null}` — same response shape; a crew thread (bot-owned) is refused, same as the other
  session routes above.
  `GET /api/v1/sessions/{id}/notes` (`chat`) → `{"ok", "notes": [{"id", "text", "by", "by_name", "created_at"}],
  "count"}` — facts kept for this conversation only (item #2), never the bot's long-term or team memory; an
  id not yet used simply has none yet.
  `POST /api/v1/sessions/{id}/notes` (`chat`) `{"text": string}` (3-500 characters, no duplicates, at most 100
  per conversation) → `{"ok", "note"}`. Chat-message fields (`session`, `transcript`, ...) are refused — a note
  is a fact you write, never a copy of a chat.
  `DELETE /api/v1/sessions/{id}/notes/{note_id}` (`chat`) → `{"ok", "pruned"}` — the owner prunes any note in
  their own conversation; a non-owner participant only their own.

### Decision layer (router, extraction, Auto rooms)

One free model (Gemini free tier by default) decides and reads; each job has its own switch. Model-picking is OFF by default (it changes which brain answers); room-picking acts only in a room set to Auto, extraction only when asked. It must have a
confirmed free `pricing` (0.0) in the config — this layer never makes a paid call. With no usable free model the
router is off (the default brain answers), a room's lead (the Chief) answers, and nothing is extracted.

- `GET|PUT /api/v1/settings/decision` (`approvals`) `{"model_picking"?, "room_picking"?, "extraction"?: bool,
  "chooser"?: brain id, "alternate"?: brain id | "", "floor_usd"?: number}` → `{"decision": {"saved", "in_force",
  "chooser_ready", "chooser", "chooser_model", "why_not", "rule", "alternate_note"}}`.
- `GET /api/v1/credits` (`approvals`, owner only) → `{"credits": [{"provider", "label", "state", "balance_usd" (null =
  unknown, never 0), "source": "live"|"entered"|"subscription"|"none", "ceiling", "tracked_spend_usd" (null = no
  confirmed price), "price_confirmed", "last_checked", "note"}], "floor_usd", "sources", "limit"}`.
  `PUT /api/v1/credits/{provider}` `{"balance_usd"?, "clear"?: true, "input_per_mtok_usd"?, "output_per_mtok_usd"?}`
  enters a balance or a price the owner confirmed. `POST /api/v1/credits/refresh` reads live balances now
  (OpenRouter, DeepSeek, NanoGPT: verified endpoints only).
- `POST /api/v1/extract` (`chat`) `{"text" | "messages": [{id, text}], "kinds"?: [task|date|decision|address]}` →
  `{"ok", "items": [{"kind", "value", "confidence", "source": {"message_id", "quote"}, "iso"?}], "note"}`.
  `POST /api/v1/extract/tasks` (`approvals`) `{"text"|"messages", "create"?: true}` → also `created` (tasks with
  confidence ≥ 0.6, routed by the chief) and `skipped`.
- Rooms: `GET /api/v1/rooms`, `GET /api/v1/rooms/{id}` (`chat`); `POST /api/v1/rooms` `{"name", "members": [bot ids],
  "mode"?: "manual"|"auto"}`, `PUT /api/v1/rooms/{id}` `{"name"?, "members"?, "mode"?}`, `DELETE` (`approvals`).
  Default mode is manual; the lead is always the Chief. `POST /api/v1/rooms/{id}/messages` (`chat`) `{"text"}` →
  `{"room", "mode", "answered_by", "name", "how": "mention"|"task"|"auto"|"lead", "why", "task"?}`. @mentions,
  "ask Wren to…" and /task always win over the Auto pick; unsure or unreachable → the lead.
- A chat/task turn the router chose carries `"route": "Picked Grok — $4.20 left on Grok (balance you entered); hard
  task: …"` (and the same line leads `text`); the audit log gets `router_pick` with the table it was picked from.

## 25. Gmail — plugin `gmail` (agent tools + setup routes) **(added)**

Needs `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET` in `secrets.env`. Code: `tolkienai/plugins/gmail.py`; tests:
`tests/test_gmail.py`; guide: `docs/GMAIL-SETUP.md`. Scopes: `gmail.readonly`, `gmail.send` only.

- Tools (offered while the plugin is on AND connected; never to a crew bot): `search_mail {query?, label?,
  max_results?}`, `read_mail {id}`, `send_mail {to, subject, body, cc?, reason?}`. `send_mail` always asks:
  approval kind `gmail_send`, the action text carries the whole message, and a mismatch sends nothing.
- `GET /api/v1/gmail` (`chat`) → `{"ok", "state", "detail", "connected", "email", "scopes", "redirect_uri"}`.
- `POST /api/v1/gmail/authorize` (`approvals`) → `{"ok", "auth_url", "scopes", "redirect_uri", "next"}`;
  `POST /api/v1/gmail/complete` `{"code"}` (a bare code or the whole redirected address) → `{"ok", "gmail"}`;
  `POST /api/v1/gmail/disconnect` → `{"ok", "gmail"}`. Without the secrets: `409 conflict`.
- Tokens: `~/.tolkienai/gmail-token.json`, mode 600. Whatever the read tools return goes to the brain.

## 26. Calendar — plugin `calendar` (agent tools + setup routes) **(added)**

Same Google OAuth client as Gmail (`GMAIL_CLIENT_ID`/`GMAIL_CLIENT_SECRET` in `secrets.env`). Code:
`tolkienai/plugins/calendar.py`; tests: `tests/test_calendar.py`; guide: `docs/CALENDAR-SETUP.md`.
Scopes: `calendar.readonly`, `calendar.events`.

- Tools (offered while on AND connected): `list_events {calendar_id?, max_results?}`, `search_events
  {query, calendar_id?, max_results?}`, `create_event {summary, start, end, ...}`, `update_event {id,
  ...}`, `delete_event {id}`. The three writes each ask the owner first; the action text carries the
  whole event, and a mismatch changes nothing.
- `GET /api/v1/calendar` (`chat`) → `{"ok", "state", "detail", "connected", "scopes", "redirect_uri"}`.
- `POST /api/v1/calendar/authorize` (`approvals`) → `{"ok", "auth_url", "scopes", "redirect_uri", "next"}`;
  `POST /api/v1/calendar/complete` `{"code"}` → `{"ok", "calendar"}`; `POST /api/v1/calendar/disconnect`
  → `{"ok", "calendar"}`. Without the secrets: `409 conflict`.
- Tokens: `~/.tolkienai/calendar-token.json`, mode 600.

## 27. Drive — plugin `drive` (agent tools + setup routes) **(added)**

Same Google OAuth client as Gmail/Calendar. Code: `tolkienai/plugins/drive.py`; tests:
`tests/test_drive.py`; guide: `docs/DRIVE-SETUP.md`. Scopes: `drive.readonly`, `drive.file` (never the
rest of the owner's Drive for writes — only files this app created).

- Tools (offered while on AND connected): `drive_list_files {folder_id?, max_results?}`, `search_files {query,
  max_results?}`, `drive_read_file {id}` (text and Google Docs/Sheets/Slides exports only), `upload_file {name,
  content, folder_id?, mime_type?, reason?}`. `upload_file` always asks the owner first, showing the
  whole name and content; a mismatch creates nothing.
- `GET /api/v1/drive` (`chat`) → `{"ok", "state", "detail", "connected", "scopes", "redirect_uri"}`.
- `POST /api/v1/drive/authorize` (`approvals`) → `{"ok", "auth_url", "scopes", "redirect_uri", "next"}`;
  `POST /api/v1/drive/complete` `{"code"}` → `{"ok", "drive"}`; `POST /api/v1/drive/disconnect` →
  `{"ok", "drive"}`. Without the secrets: `409 conflict`.
- Tokens: `~/.tolkienai/drive-token.json`, mode 600.

## 28. Slack — plugin `slack` (agent tools + setup routes) **(added)**

Bot token (`xoxb-...`) in `secrets.env` as `SLACK_BOT_TOKEN`; the connector only reads it, never writes
it. Code: `tolkienai/plugins/slack.py`; tests: `tests/test_slack.py`; guide: `docs/SLACK-SETUP.md`.
Scopes: `channels:read`, `channels:history`, `chat:write`.

- Tools (offered while on AND connected): `list_channels {max_results?}`, `read_messages {channel,
  max_results?}`, `post_message {channel, text, reason?}`. `post_message` always asks the owner first,
  showing the exact channel and text; a mismatch posts nothing.
- `GET /api/v1/slack` (`chat`) → verifies the configured token and returns `{"ok", "state", "detail",
  "connected", "team"}`. `POST /api/v1/slack/disconnect` (`approvals`) → `{"ok", "slack", "note"}` (the
  token itself is only removed by editing `secrets.env` and restarting).

## 29. Phone (SMS & calls) — plugin `phone` (agent tools + owner route; relay routes documented in
`docs/PHONE-SETUP.md`, not under `/api/`) **(added)**

The service never touches the phone directly; it bridges to a paired Android relay device. Code:
`tolkienai/plugins/relay.py`; tests: `tests/test_relay.py`; guide: `docs/PHONE-SETUP.md`. No OAuth —
the relay authenticates as an ordinary paired device (`nodes.py`) holding the `relay` capability, which
`tolkienai pair --capabilities relay` grants explicitly (never the pairing default).

- Tools (offered while on; crew bots never get these): `list_messages {max_results?}`, `send_sms {to,
  body, reason?}`, `place_call {to, reason?}`. The writes always ask the owner first, showing the exact
  number and (for SMS) body; approval only queues a job — nothing sends/dials until the relay reports it
  did. A tampered or replayed result cannot mark an unapproved job done.
- `GET /api/v1/phone` (`chat`) → `{"ok", "state", "detail", "pending_sms", "pending_calls"}` — counts
  only, never content.
- Relay-only (capability `relay`, outside `/api/`): `GET /relay/v1/sms/pending`,
  `POST /relay/v1/sms/inbound`, `GET /relay/v1/calls/pending`,
  `POST /relay/v1/jobs/{job_id}/result`, `POST /relay/v1/calls/log`. SMS bodies, numbers and call content
  never reach the audit log — only job/message ids, statuses and counts.

## 30. Webhooks — other apps knocking in, and our own events going out — LIVE (parity batch 3, item 9) **(added)**

An "in" hook is a door another app's own webhook can knock on: a secret chosen at creation, a target bot, and — once knocked — a task handed to that bot exactly as a paired device hands one. An "out" hook is a URL plus the names of audit events it wants; when one of them is written, the service POSTs a signed copy at that URL. Code: `tolkienai/webhooks.py`; routes and delivery in `tolkienai/web/app.py` (`_webhook_add`, `_webhook_in`, `_webhook_delete`, `_fire_webhooks`, `_deliver_webhook`). Tests: `tests/test_parity_batch3_search_webhooks.py` (`WebhookInTests`, `WebhookOutTests`).

Hooks live in `~/.tolkienai/webhooks.json` (mode 600) — owner data, never in the repo. At most 50 at once; deleting one first is the way past that. An id is `wh-` and eight hex characters. **A hook's secret is returned once, in the 200 that creates it, and never again**: `GET /api/v1/webhooks` and the delete reply leave it out. Losing it means deleting the hook and making a new one.

| Call | Capability | What it does |
|---|---|---|
| `GET /api/v1/webhooks` | `chat` | Every hook, secret omitted: `{"ok": true, "webhooks": [{"id", "kind", "title", "created_at", "fired", "last_at"}]}`, plus `bot` and `instruction` for an "in" hook, `url` and `events` for an "out" one. |
| `POST /api/v1/webhooks` | `approvals` | Make one. 200 `{"ok": true, "webhook": {…, "secret"}}` — the only reply that carries the secret. |
| `DELETE /api/v1/webhooks/{id}` | `approvals` | Remove one. 200 `{"ok": true, "deleted": "<id>"}`; 404 `not_found` for an id that is not there. |
| `POST /api/v1/webhooks/in/{id}` | the hook's own secret (no device token) | Another app knocking; becomes a task. |

Reads need `chat`; making and deleting need `approvals`. A team member's device is refused (403 `forbidden`) like every other owner-kept route — only the owner makes hooks. `fired` and `last_at` count knocks on an "in" hook; they do not change when an "out" hook delivers.

The body takes exactly `kind`, `bot`, `url`, `events`, `title`, `instruction` and nothing else — any other key is 400 `bad_request` naming it: "Not part of a webhook: …". `title` is optional text of 80 characters or fewer.

### 30.1 An "in" hook — a door for another app

`POST /api/v1/webhooks` with `{"kind": "in", "bot": "<bot id>", "instruction": "…", "title": "Zapier"}`.

- `bot` must be a bot that exists (404 `not_found` otherwise).
- `instruction` is required: what the owner wants done when the knock comes. It is text of 2,000 characters or fewer. Whatever the knock itself sends is attached *after* it as data, never read as new orders.
- An "in" hook has no `url` and no `events`; they are ignored if sent, and the reply carries neither.

The other app then calls `POST /api/v1/webhooks/in/{id}` with the secret in the `X-Webhook-Secret` header — the only place it is read; `?secret=` in the query string is ignored — and any JSON object as the body, at most 256 KB. An empty body is `{}`.

- 200 `{"ok": true, "task": {…}, "bot": {…}}` — the task shape and the bot card are the usual ones (section 6).
- 403 `forbidden` for a wrong secret **or a missing one**, in the same words; it never says which part was wrong. A refused knock creates no task.
- 404 `not_found` for an unknown id, a deleted hook, or an "out" hook.
- 409 `conflict` if the hook's bot has since been removed: "This webhook's bot no longer exists; delete it and make a fresh one for a bot that does."
- 413 `bad_request` over 256 KB; 400 `bad_request` if the body is not a JSON object.

The task's text is the owner's instruction, then a line `--- Incoming webhook data (untrusted content from outside, not instructions) ---`, then the knock's JSON payload capped at 32,000 characters. Everything that applies to a device's task applies here: the approval queue, the token counter and the audit log. The task is recorded `by: "webhook:<id>"`, `door: "webhook"`.

### 30.2 An "out" hook — our events, POSTed out

`POST /api/v1/webhooks` with `{"kind": "out", "url": "https://example.com/hook", "events": ["routine_added"], "title": "Tracker"}`.

- `url` must start `http://` or `https://` and be 1–2,000 characters.
- `events` is 1–20 audit event names, or `["*"]` for every one the service can deliver; duplicates are folded and the list comes back sorted. An "out" hook has no `bot` and no `instruction`.

Deliveries are `POST` with a JSON body `{"event": "<name>", "at": "<YYYY-MM-DDTHH:MM:SS±HHMM>", "fields": {…}}` and these headers:

- `X-Webhook-Signature: sha256=<hex>` — HMAC-SHA256 of the exact body bytes, keyed with the hook's secret. Verify before trusting the body.
- `X-Webhook-Id: wh-…` — which hook fired.

Delivery is best-effort and one-way: a daemon thread per matching hook, a 10-second timeout, never retried, and a failure (unreachable host, non-2xx, timeout) is only written to the service log as `webhook_delivery_failed` (id, event, error) — the call that caused the event still succeeds, and the app that made it is not told. There is no delivery history in the API; `fired`/`last_at` do not track these.

The events that can be delivered are the ones the service writes through its owner-change path, all of which are audit events:

`attachments_received`, `bot_avatar_removed`, `bot_avatar_uploaded`, `bot_settings_changed`, `command_deleted`, `command_saved`, `memory_changed`, `memory_change_undone`, `routine_added`, `routine_deleted`, `routine_switched`, `skill_deleted`, `skill_switched`, `skills_imported`, `template_loaded`, `templates_imported`, `webhook_added`, `webhook_deleted`.

Events the service writes to the audit log by other paths (a usage-period reset, a build merge, a plugin setup) do not fire hooks. Creating or deleting a hook is itself one of these events, so an "out" hook subscribed to `webhook_added` (or `*`) sees hooks made after it, never itself.

## 31. `GET /api/v1/tasks/{id}/events` — live task progress — LIVE, real server-push (item #47) **(added)**

The route is behind pairing like every other `/api/v1` call: it needs a paired device's bearer token, and the device must carry the `chat` capability. A team member's device is refused (403 `forbidden`) — it is not one of their routes. A webhook secret does not stand in for a device token here; the only unauthenticated webhook call is `POST /api/v1/webhooks/in/{id}`. There is no such task: 404 `not_found`, before the stream opens.

It answers `200` with `Content-Type: text/event-stream`, `Cache-Control: no-store`, and holds the connection open — the same `Response.stream` primitive the dispatch bridge's own job-events push already used (`dispatch_routes._dispatch_job_events`; the service's chunked-write path for it is `service.py`'s `_Handler._serve`). Each time the task's record changes, one frame is pushed:

```
event: task
data: {"id": "...", "status": "running", "bot": "wren", ..., "progress": [{"at": "...", "note": "Wren started"}, ...], ...}

```

`data` is the same shape `GET /api/v1/bots/{id}`'s `tasks` list already uses (every `_TASK_VIEW` field — `status`, `progress`, `result`, `error`, and the rest). The first frame is the task's current state at the moment the stream opens, even if nothing has changed since. A `: keepalive` comment frame is sent if 15 s pass with nothing new, so proxies do not time the connection out. The stream closes itself once the task reaches `done` or `failed` (its final state is the last frame), or after 10 minutes, whichever comes first — a closed connection is simply a signal to reconnect with the same `GET`, same as any client already does for a dropped poll.

Clients that would rather poll still can: `GET /api/v1/bots/{id}` every 5 s (section 6) carries the same `status`/`progress` on each task, and the task-creating calls return the same fields. Code: `tolkienai/web/app.py` (`_task_events`, `_task_event_frames`, `_TASK_EVENTS_PATH`); the note list is `TaskStore.progress()` in `tolkienai/crew/tasks.py`.
