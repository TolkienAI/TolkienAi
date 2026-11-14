# TolkienAI HTTP API (v1) — as served

*Dreamed by Tolkien · Coded by Muse.*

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
  `avatar` `{color: "#rrggbb", glyph}`, `personality` (≤ 2,000 — the owner's own words, added to the bot's
  prompt), `brain` (a configured brain's name, or `null`), `tools` (a list of tool names; default `[]`),
  `group` (≤ 40). → `{"ok": true, "bot": card + "personality"}`. A name already in use → `409 conflict`.
- `PATCH /api/v1/bots/{id}` (`approvals`) — change any of the same fields; send only what changes
  (`avatar` may carry just `color` or just `glyph`). → `{"ok": true, "changed": ["role", …], "bot": …}`.
  The chief accepts `avatar` and `group` only (`400` otherwise): its brain is the default brain and its
  tools are the ones every bot's are cut from.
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
