# TolkienAI HTTP API (v1) — as served

*Dreamed by Tolkien · Coded by Muse.*

This is the server's side of the contract the two clients (Android, Windows) were written against
(`tolkienai-clients/docs/API-CONTRACT.md`, Nov 11 2026). Everything that document marked PROPOSED is
**LIVE** from service version 0.4.0. The web page (`/`) is a third client and uses exactly these endpoints.
Code: `tolkienai/web/app.py` (routes), `tolkienai/nodes.py` (pairing), `tolkienai/web/net.py` (who may connect).
Tests: `tests/test_slice3.py`, `tests/test_api.py`.

Where the server differs from the clients' document, or adds to it, the line is marked **(differs)** or
**(added)** — section 8 lists them all in one place.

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
| `not_found` | 404 | no such endpoint, approval or build |
| `conflict` | 409 | request no longer pending; a turn is already running in that conversation |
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
- A device can only do what its capabilities allow (`403 forbidden` otherwise): `chat` (chat, history),
  `approvals` (list, approve, deny, counter reset), `status` (status, usage, audit, nodes, builds).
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

## 7. Versioning

Path-versioned (`/api/v1`). `/api/health` and `/api/status` keep their unversioned paths. Added fields
are not breaking; clients ignore fields they do not know.

## 8. What the clients' document did not say (one list)

1. `platform` may also be `web`; the pair reply also carries `name`.
2. `decided_by` reads `node:<id>`, not the bare id.
3. Chat replies also carry `model` and `status`; `tools_used` items also carry `tool`.
4. Chat can answer `409 conflict` (a turn already running in that conversation) and `429 rate_limited`.
5. The abliterated-warning handshake (`needs_confirmation` / `confirm_warning`).
6. Approving a `build_merge` returns a `merge` object, or `409` if it cannot be started from the service.
7. `/api/v1/me`, `/usage`, `/usage/reset`, `/audit`, `/nodes`, `/builds` exist.
8. `internal_error` (500) exists; `405` and `413` use `bad_request`.
9. `GET /api/status` without a token is answered on the server itself only.
