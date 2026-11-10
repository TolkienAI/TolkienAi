# Hermes backend connection protocol — Phase 0 recon

Date: November 10, 2026. Owner: Errin Tolkien. Research and writing only; Slice 0 has not started.

## Evidence, scope, and provenance

Authority: `/home/errin/Sync/PLAN.md`, MASTER PREAMBLE and Prompt 0 in `/home/errin/Sync/PROMPTS.md`, and this chunk's explicit constraints. The only investigated implementation is the local source at `/home/errin/.hermes/hermes-agent/`. File references below are relative to that source root unless an absolute path is given.

The source's `install-stamp.json` declares base/display version `0.23.0`, revision `2bd378ed1b8d6bf2192cb26e0a55ff3091e6bd19`, and build time `2026-11-09T06:40:34.685100+00:00`. These are stamp claims, not an independently checked Git working-tree fingerprint. No Git or other shell commands were run. The source license is MIT, copyright Nous Research (`LICENSE`). This document paraphrases behavior and specifies wire shapes; it copies no implementation code.

This is a static connection specification, not a live compatibility certification. No server was launched, no endpoint called, no network request sent, and no credential/token file or environment-secret file opened. JSON examples below instantiate field names and enum values found in the source with deliberately invented, non-secret example text/identifiers; they are not captured responses. Bracketed credential labels are placeholders only.

The detailed REST catalog covers connection, chat/session browsing and management, profiles, config/model selection, OAuth setup, memory status, and logs: the surfaces relevant to TolkienAI's web face. The backend has a much larger optional administration API; its extension map is identified below rather than pretending this is a complete OpenAPI export. The source dashboard client was cross-read at `web/src/lib/api.ts`; that is not the Dell Electron client.

## 1. Which server and which transport?

`hermes_cli/web_server.py` assembles FastAPI, auth middleware, and the routers in `hermes_cli/web_routers/` (especially lines 780–863). `hermes_cli/web_server_app.py` distinguishes standalone process ownership from HTTP hosted by an existing gateway runner. Therefore "dashboard", standalone headless "serve", and gateway-hosted "Webapp" share machinery but must not be assumed to have identical auth/session semantics.

* REST performs management, browsing, settings, and bootstrap operations.
* `/api/ws` is the structured chat channel: JSON-RPC 2.0 over WebSocket, delegated to `tui_gateway/ws.py`.
* `/api/pty` is an alternative terminal-byte stream for the embedded TUI, not the structured chat API.
* `/api/events` and `/api/pub` form a channel-scoped event fanout for the PTY sidecar. They are not a second chat-submit protocol.
* `/api/console` is a curated console with its own JSON frame format, not a general chat or unrestricted host shell.

Sources: `hermes_cli/web_routers/chat_ws.py:1–26,118–125,650–760`; `hermes_cli/web_server_chat.py:29–52`.

### Address construction

Use the operator-selected origin and port, not a guessed universal port. For an illustrative loopback listener at port 8080:

    HTTP origin: http://127.0.0.1:8080
    structured socket: ws://127.0.0.1:8080/api/ws?token=[SESSION_TOKEN]
    gated socket: wss://[APPROVED_HOST]/api/ws?ticket=[ONE_USE_TICKET]

These URLs describe shapes, not a live listener discovered on this machine. With a reverse-proxy prefix such as `/hermes`, add it to REST and WS paths alike. The dashboard injects `window.__HERMES_BASE_PATH__`; the client resolves `ws:` versus `wss:` from the page origin. Do not put a credential in a shareable URL or diagnostic log.

Sources: `web/src/lib/api.ts:50–67,300–392`; `hermes_cli/web_server_dashboard.py:107–114,187–218`.

Headless `serve` does not serve the full browser SPA. In the legacy non-gated, non-withheld case, exact `GET /` still serves a tiny token-bootstrap HTML page; other unmatched headless paths return 404. A gated/withheld headless root does not disclose that token. A missing dashboard bundle returns a frontend-not-built error, not a chat protocol change. Source: `hermes_cli/web_server_dashboard.py:100–179`.

## 2. Authentication: three different kinds of session

Do not confuse (a) the dashboard process's browser/API token, (b) a chat session ID, and (c) a model provider's OAuth grant. None substitutes for another.

### 2.1 Legacy loopback dashboard/serve token handshake

1. The process resolves a token from `HERMES_DASHBOARD_SESSION_TOKEN`, or generates a random process-start token if unset. The environment setting can name a `file:` source; this recon did not follow any such path.
2. In the permitted dashboard HTML-bootstrap mode, `GET /` includes `window.__HERMES_SESSION_TOKEN__` and `window.__HERMES_AUTH_REQUIRED__=false`. The token is not fetched from a separate token REST endpoint.
3. Protected REST calls present the exact header `X-Hermes-Session-Token: [SESSION_TOKEN]`. Legacy `Authorization: Bearer [SESSION_TOKEN]` is also accepted. Comparison is constant-time.
4. The browser opens `/api/ws?token=[SESSION_TOKEN]`; WebSocket upgrades cannot simply inherit the custom REST header from browser JavaScript.
5. Most `/api/` routes require authentication. A failed token check returns HTTP 401 with `{"detail":"Unauthorized"}`. Host/client/origin restrictions still apply independently.

Sources: `hermes_cli/web_server_session_token.py:1–38`; `hermes_cli/web_server.py:224–225,297–350,456–475`; `hermes_cli/web_server_dashboard.py:187–218`; `web/src/lib/api.ts:77–95,197–208,326–332`.

The shared public-path set is `/api/health`, `/api/status`, `/api/config/defaults`, `/api/config/schema`, `/api/model/info`, `/api/dashboard/themes`, `/api/dashboard/plugins`, and `/api/cron/fire`. The last route is not anonymous authorization to fire jobs: its handler uses a separate short-lived JWT. "Public" here means exempt from these dashboard gates, not safe to invoke under this task's no-network/no-effects rules. Source: `hermes_cli/dashboard_auth/public_paths.py`.

### 2.2 Gated dashboard authentication

A non-loopback bind or configured non-loopback public URL engages the auth gate unless an explicit insecure configuration overrides it. This is a different mode, not a promise that the legacy injected token works remotely.

1. Inspect `GET /api/health` and/or `/api/status` for `auth_required`; status also advertises `auth_providers` and `auth_flows`.
2. Interactive browser sign-in is routed through `/login`, `GET /api/auth/providers`, `GET /auth/login?provider=...&next=...`, and `GET /auth/callback`. A configured password provider instead uses `POST /auth/password-login`. These are dashboard-owner login routes, not ChatGPT-brain login routes.
3. The server verifies a session and uses HttpOnly session cookies; same-site and HTTPS-sensitive cookie attributes are set centrally. Protected requests use the verified session. The legacy process token is withheld from HTML and cannot bypass the gate. `GET /api/auth/me` exposes identity metadata only.
4. For each browser socket attempt, authenticated `POST /api/auth/ws-ticket` (no JSON body) returns the shape `{"ticket":"[ONE_USE_TICKET]","ttl_seconds":30}`. Open `/api/ws?ticket=[ONE_USE_TICKET]`. Tickets are in-memory, identity-bound, single-use and expire after 30 seconds. Fetch a new one on reconnect.
5. `POST /auth/logout` clears browser sign-in. Gateway Webapp bindings additionally tie its sockets to sign-out; do not generalize that behavior to every legacy standalone socket.

Sources: `hermes_cli/web_server.py:368–379,328–350,446–453`; `hermes_cli/dashboard_auth/routes.py:204–230,356–358,464–465,513–585`; `hermes_cli/dashboard_auth/cookies.py:63–120`; `hermes_cli/dashboard_auth/ws_tickets.py:1–64`; `hermes_cli/web_server_chat.py:204–362`.

HTTP failure and WS failure are different: the `/api/ws` pre-accept gate uses 4401 for bad auth, 4403 for disabled/disallowed chat or host/origin/client boundary failure. A framework may surface a pre-accept rejection as an HTTP upgrade refusal rather than an already-open socket's close frame. Source: `hermes_cli/web_routers/chat_ws.py:102–115`.

### 2.3 Native-client and gateway-Webapp variants

The backend also implements native system-browser/loopback PKCE login: `GET /auth/native/authorize`, `POST /auth/native/token` with `{code,code_verifier}`, and `POST /auth/native/refresh` with `{refresh_token,provider}`. These return bearer credentials rather than setting cookies. `/api/status.auth_flows` advertises `native_pkce` only when an interactive session provider supports it; `cookie` remains the gated browser route. These are gateway-owner auth credentials, still not the ChatGPT provider grant. Sources: `hermes_cli/dashboard_auth/routes.py:305–307,588–646`; `hermes_cli/web_routers/status.py:383–407`.

A provider-verified user access token can also be supplied as `?token=` on a gated socket; it is verified by session providers, not compared to the legacy process token. The gateway Webapp restricts which native sign-in tokens can work alone. Server-spawned sidecars have a separate private `?internal=` credential, never injected into the SPA. Do not expose or adopt that internal bypass as TolkienAI's user login.

Local native Desktop code has a separate one-use `X-Hermes-Gateway-Ticket` REST grant seam; the core socket's direct-header handling is deliberately not a universal substitute for socket tickets. Gateway-hosted Webapp routes also have socket-specific `/api/webapp/socket-ticket` and gateway-subprotocol ticket paths. These are additional source-observed mechanisms, not verified Dell client behavior. Sources: `hermes_cli/web_server.py:328–350,479–493`; `hermes_cli/web_server_chat.py:204–362`; `hermes_cli/web_routers/chat_ws.py:650–707`.

## 3. REST contracts used by the web/dashboard face

General rules: UTF-8 JSON unless an endpoint explicitly streams a file; query strings are URL-encoded; examples are illustrative and were not executed. Most profile-aware reads take `?profile=default` or a named profile; absence generally selects the serving process's home, not "all profiles". `web/src/lib/api.ts:98–194` stamps the management profile onto selected endpoint families. Body-profile precedence exists on several writes. Destructive multi-profile operations can require an explicit profile; never infer ownership from the last visible tab.

### 3.1 Connection and identity

| Method and path | Request | Response shape / meaning |
|---|---|---|
| GET `/api/health` | No body | `{ok,version,displayVersion,commit,auth_required}`. Cheap process readiness, not proof a brain answers. |
| GET `/api/status` | Optional `profile` query | Detailed health/status object in section 5. |
| GET `/api/auth/me` | Authenticated | `{user_id,email,display_name,org_id,provider,expires_at}`. Legacy verified token returns synthetic local identity: user_id `local`, display_name `Local`, provider `loopback`, expires_at 0. |
| POST `/api/auth/ws-ticket` | Gated verified session, no body | `{ticket,ttl_seconds:30}`. Not available merely because a loopback token exists: the route requires a session. |
| GET `/api/host/identity` | Protected, no body | `{ok:true,protocolVersion:1,pid,role,servesSpa}`. Port-owner attach proof. |
| GET `/api/ssh/ownership` | Protected, only when SSH ownership active | `{ok:true,sshOwnerNonce,protocolVersion:1,runtimeIntact}`; 404 otherwise. Nonce is sensitive; never log it. |

Sources: `hermes_cli/web_routers/status.py:109–149`; `hermes_cli/dashboard_auth/routes.py:541–585`.

### 3.2 Stored sessions and profile ownership

| Method and path | Input | Output / behavior |
|---|---|---|
| GET `/api/sessions` | `limit=20` (0–100), `offset=0`, `min_messages=0`, `archived=exclude|only|include`, `order=created|recent`, optional `source`, comma-separated `sources` / `exclude_sources`, `cwd_prefix`, `full=false`, `profile` | `{sessions:[row...],total,limit,offset,storage:{...}}`. Rows are owned/profile-stamped; booleans include archived/pinned/is_active. Default rows omit large system_prompt/model_config blobs. |
| GET `/api/sessions/search` | `q`, `limit=20` (clamped 1–100), optional profile/source filters | `{results:[...]}`; blank query gives empty results. ID matches plus FTS message search, deduplicated by compression lineage, not unrelated branches. |
| GET `/api/sessions/{id}` | Optional profile | Session metadata object with `profile` and `is_default_profile`, or 404. Not an envelope containing all messages. |
| GET `/api/sessions/{id}/messages` | Optional `profile`, `limit`, `offset=0`, `order=oldest|latest`, `include_compacted=false`, `inline_images=true` | `{session_id,profile,messages:[...],pagination:{limit,offset,order,returned}}`; capped at 500. Omitted limit selects the latest 500; explicit limit without order selects oldest. Reads include compression ancestors. |
| GET `/api/sessions/{id}/latest-descendant` | Optional profile | `{requested_session_id,session_id,path:[...],changed}`; resolves compression lineage tip. |
| GET `/api/sessions/{id}/mutation-snapshot` | Optional profile, authenticated | `{session_id,exists,runtime_revision,runtime_generation}`. Supports optimistic concurrency before mutations. |
| PATCH `/api/sessions/{id}` | Body fields: optional `request_id`, `expected_revision`, `expected_generation`, `profile`; supplied changes among `title`, `archived`, `hidden`, `pinned`, `unread` | Routed through authoritative sidebar mutation/receipt handling. Not simply a rename-only endpoint or guaranteed bare `{ok:true}`. |
| GET `/api/sessions/{id}/export` | Optional profile | `application/json` streamed metadata object plus `messages` array; not chat streaming/SSE. |
| GET `/api/profiles/sessions` | `profile=all`, `limit=20` (0–500), `offset=0`, `order=recent`, archive/source filters and full flag | `{sessions,total,profile_totals,limit,offset,errors,storage}` aggregated across profile stores. Preserve errors rather than treating an unreadable store as empty. |
| GET `/api/profiles` | No body | `{profiles:[{name,path,is_default,model,provider,has_env,skill_count,gateway_running,description,description_auto,display_name,bot_title,distribution_name,distribution_version,distribution_source,has_alias},...]}`. |
| GET `/api/profiles/active` | No body | `{active,current}`; sticky CLI default versus current serving profile. |
| POST `/api/profiles/active` | `{"name":"default"}` | `{ok:true,active}`; changes future CLI default, does not retarget this backend. |
| POST `/api/profiles` | `name` required; optional `soul`, `clone_from`, clone flags, `no_skills`, description/model/provider, MCP/skill selections | `{ok,name,path,model_set,model_error,mcp_written,skills_disabled,hub_installs,soul_set}`. Partial post-create setup failures can occur even when creation succeeded. |

Sources: `hermes_cli/web_routers/sessions.py:180–266,286–303,560–609,743–787,930–978`; `hermes_cli/web_routers/profiles.py:84–100,455–520,809–919`; `hermes_cli/web_models.py:270–290,454–489`.

Concrete read examples, with artificial IDs and empty data rather than invented live history:

    GET /api/sessions?profile=default&limit=20&offset=0&order=recent&archived=exclude
    X-Hermes-Session-Token: [SESSION_TOKEN]

    {"sessions":[],"total":0,"limit":20,"offset":0,"storage":{}}

    GET /api/sessions/example-session/messages?profile=default&limit=50&order=latest&inline_images=false

    {"session_id":"example-session","profile":"default","messages":[],"pagination":{"limit":50,"offset":0,"order":"latest","returned":0}}

The empty messages example describes response fields, not evidence that a real empty session exists. A mutation body shape is `{"profile":"default","request_id":"example-rename","expected_revision":3,"title":"Recon notes","pinned":true}`; the revision must come from the actual target, never this illustrative number.

Additional destructive routes exist (`DELETE /api/sessions/{id}`, `POST /api/sessions/bulk-delete`, `/import`, `/prune`, and `DELETE /api/sessions/empty`). TolkienAI must not equate backend authentication with owner approval to perform them. Session pruning's `dry_run` is explicitly distinct from mutation. Sources: `hermes_cli/web_routers/sessions.py:466–519,850–892,981–991`.

### 3.3 Settings, brains, memory, and audit display

| Method and path | Input | Output / semantics |
|---|---|---|
| GET `/api/config` | Optional `profile`, `include_defaults=true` | Normalized config object, without underscore-prefixed internal root keys. `include_defaults=false` reads saved choices. |
| GET `/api/config/defaults` | No body | Default config object. |
| GET `/api/config/schema` | Optional profile | `{fields,category_order}` for visual forms. |
| PUT `/api/config` | `{"config":{"dashboard":{"theme":"default"}},"profile":"default"}` | `{ok:true}`. Deep-merges over readable existing config under a mutation lock; not whole-file replacement. |
| GET `/api/model/info` | Optional profile | `{model,provider,auto_context_length,config_context_length,effective_context_length,capabilities}`. Unknown detection may be zero/empty; not an inference test. |
| GET `/api/model/options` | Optional profile, `refresh=false`, `include_unconfigured=false`, `explicit_only=false` | Shared provider/model picker payload. May refuse with 503 if backend code changed and restart is required. Exact provider rows are inventory-driven, not a fixed model list. |
| POST `/api/model/set` | Body includes `scope:main|auxiliary`, `provider`, `model`; auxiliary uses task; optional profile/reasoning/base URL/credential/warning-confirmation fields | Persists assignment. A selection warning can instead return `{ok:false,scope,provider,model,confirm_required:true,confirm_message}`. Applies to new sessions; do not mistake it for switching an existing PTY/chat. |
| GET `/api/memory` | Optional profile | `{active,providers,builtin_files:{memory:<bytes>,user:<bytes>}}`. Reports provider status and sizes, not memory text. |
| PUT `/api/memory/provider` | `{"provider":"built-in"}` or configured external provider name; optional profile query | `{ok:true,active}` after readiness validation. |
| POST `/api/memory/reset` | `{"target":"memory"}`; target `all|memory|user`, optional explicit profile query | `{ok:true,deleted:[filename...]}`. This deletes memory files; it is not a harmless refresh. |
| GET `/api/logs` | `file=agent`, `lines=100`, optional `level`, `component`, `search`, `profile` | `{file,lines:[text...]}`; display capped at 500, unknown file/component yields 400. Missing log gives empty array. |
| GET `/api/dashboard/themes` | Optional profile | `{themes:[...],active}`. |
| PUT `/api/dashboard/theme` | `{"name":"default"}`, optional profile | `{ok:true,theme}`. |
| GET `/api/dashboard/font` | Optional profile | `{font}`. |
| PUT `/api/dashboard/font` | `{"font":"system-sans"}`, optional profile | `{ok:true,font}`; unknown font coerces to `theme`. |

Sources: `hermes_cli/web_routers/config_env.py:81–161`; `hermes_cli/web_models.py:11–13`; `hermes_cli/web_routers/models.py:90–168,376–427`; `hermes_cli/web_routers/ops.py:495–555`; `hermes_cli/web_routers/status.py:894–934`; `hermes_cli/web_routers/dashboard_ui.py:53–108`.

Model selection body example: `{"scope":"main","provider":"openai-codex","model":"[MODEL_FROM_PICKER]","profile":"default"}`. This is wire documentation, not an executed or approved settings change.

Do not invent `/api/memory` as a Markdown editor. Built-in content lives in profile-local `memories/MEMORY.md` and `memories/USER.md`; the source's general file APIs have separate security policies. For example `GET /api/files/read?path=...` returns `{name,path,size,mime_type,data_url,root,locked_root,can_change_path}` with base64 data, not a plain `{content}` memory response. TolkienAI should implement its own small, workspace-constrained memory editor. Sources: `hermes_cli/web_routers/ops.py:495–509`; `hermes_cli/web_routers/files.py:673–687`; `web/src/lib/api-files.ts`.

### 3.4 Brain-provider OAuth setup REST (not dashboard-owner auth)

Source: `hermes_cli/web_routers/oauth.py:718–998`, request type in `hermes_cli/web_models.py:266–268`.

* GET `/api/providers/oauth?profile=default`: provider catalog/status used for account setup; do not infer model-provider login from the dashboard login cookie.
* POST `/api/providers/oauth/openai-codex/start?profile=default`: protected, no request body. Starts device flow; returns `{session_id,flow:"device_code",user_code,verification_url,expires_in,poll_interval}`. The OpenAI route uses a 900-second effective expiry and a provider poll interval. No token is returned to the browser.
* GET `/api/providers/oauth/openai-codex/poll/{session_id}?profile=default&wait=25`: checks local in-memory worker state. Response keys: `session_id,status,error_message,expires_at,reason,account_email,model,handoff,handoff_status,retryable,retry_after`; unrelated provider fields may be null. Status is normally `pending|approved|denied|expired|error`. The optional long-poll wait is capped at 25 seconds. Unknown/expired session: 404; provider/profile mismatch: 400.
* DELETE `/api/providers/oauth/sessions/{session_id}?profile=default`: protected cancellation; marks cancelled before removing the in-memory entry so the worker cannot silently finish login afterwards.
* DELETE `/api/providers/oauth/openai-codex?profile=default`: disconnects stored provider authorization, not a chat session.
* POST `/api/providers/oauth/{provider_id}/submit` accepts the declared body `{session_id,code}` but currently returns 400 `submit not supported for ...`; its name/docstring is not proof an active dashboard PKCE-submit flow exists.

Never print an actual user code, token, cookie, account identity, or credential from this machine. Here only field names are specified. The poll handler's comment says "no auth" but the endpoint is not in the shared public-path set; route-local lack of `_require_token` does not defeat enclosing middleware. This is why gates must be read as a whole.

### 3.5 Optional administration extension map

Not needed for a lean transition client, but important not to mistake the core catalog for the whole backend: `web_server.py` additionally mounts routers for files/uploads, git, local models, audio/display, cron, MCP, messaging/relay, skills/toolsets, analytics, delegation, shared metrics, dashboard plugins, Webapp access and UI preferences. Examples are `/api/cron/jobs` (GET/POST), `/api/cron/jobs/{job_id}` (GET/PUT/DELETE), `/api/mcp/servers` (GET/POST/PUT), `/api/messaging/platforms` (GET), `/api/tools/toolsets` (GET), and `/api/analytics/usage` (GET). Their detailed payloads are outside this connection-focused catalog; source owners are respectively `web_routers/cron.py`, `mcp.py`, `messaging.py`, `tools.py`, and `analytics.py`. Disabled surface-policy features can be denied even though a route is registered. Do not implement those APIs by guesswork or carry their mutation/network powers into TolkienAI v1.

## 4. Structured WebSocket chat wire

### 4.1 Common framing and first event

`/api/ws` calls `tui_gateway.ws.handle_ws`. Each text frame contains a JSON-RPC request, response, server request, or notification. Requests have `jsonrpc:"2.0"`, a caller-chosen `id`, `method`, and `params`. Results echo the ID; failures use an `error` object. Notifications use method `event`, with the event name in `params.type`, not in `method`.

First server frame, as a field-shape example:

    {"jsonrpc":"2.0","method":"event","params":{"type":"gateway.ready","payload":{"skin":{},"change_events":true,"heartbeat":true,"replay_epoch":"[PROCESS_EPOCH]"}}}

The actual skin object is resolved by the server. If a session authority owns this listener, ready additionally advertises `session_authority:true`; clients must negotiate that wire instead of assuming the standalone contract below.

Heartbeat example:

    client: {"jsonrpc":"2.0","id":1,"method":"gateway.ping","params":{}}
    server: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}

Invalid JSON produces JSON-RPC error code `-32700` (parse error). Sources: `tui_gateway/ws.py:637–708`; `tui_gateway/server.py:587–590`; `tui_gateway/contracts/events.py:51–64`.

### 4.2 Standalone serve/dashboard session lifecycle

Contracts: `tui_gateway/contracts/sessions.py:73–151,179–215,724–742`; `tui_gateway/contracts/prompt_voice.py:26–84`.

1. Create: `{"jsonrpc":"2.0","id":2,"method":"session.create","params":{"profile":"default","source":"gui","idempotency_key":"example-create-1"}}`.
   Result fields: `session_id` (live runtime ID), `stored_session_id` (durable history identity), `message_count`, `messages`, `info`. Optional create fields include cwd, title, model/provider, reasoning_effort, fast/service_tier and close_on_disconnect. The row is normally persisted on the first prompt, not merely because a draft session exists. Reusing idempotency_key avoids duplicated creation after a lost response.
2. Submit using the returned runtime ID: `{"jsonrpc":"2.0","id":3,"method":"prompt.submit","params":{"profile":"default","session_id":"[LIVE_SESSION_ID]","text":"Hello"}}`.
   A normal receipt includes `status:"streaming"`; busy-session receipts can instead say `queued`, `steered`, or `redirected`, and optional `user_row_id` proves persistence only when supplied. This receipt is not the assistant's final answer.
3. Consume message/status/tool events for that session until `message.complete`.
4. Reattach a stored conversation with `session.resume` using the stored ID; result is a live snapshot with session IDs, message_count/messages/info and optional running/inflight/pending approval/open_requests/queued fields. `session.activate` focuses a live session without closing the previous one.
5. Disconnection need not mean deletion or immediate cancellation: close_on_disconnect sessions are reaped; others can detach for grace-window recovery. Keep durable IDs separately from socket IDs.

### 4.3 Streaming and status events

Every session event's envelope follows:

    {"jsonrpc":"2.0","method":"event","params":{"type":"message.delta","session_id":"[LIVE_SESSION_ID]","payload":{"text":"Hello"},"seq":7}}

The sequence value above is artificial. Source adds per-session sequence/replay metadata; order and terminal status matter more than an assumed fixed sequence number.

| Event type (`params.type`) | Payload / UI behavior |
|---|---|
| `message.start` | Usually `{}`; optional turn_id and automation display fields. Start a new streaming turn. |
| `message.delta` | `text` plus optional `rendered`, `verbose`, `turn_id`, `segment`, `offset`. Null text can mark a segment boundary, not printable "null". Offset is UTF-16 units within the segment when supplied. |
| `message.interim` | `{text,already_streamed}` plus optional turn/segment. Seal commentary; do not append it twice. |
| `message.complete` | `text`, optional `usage`, `status:complete|error|interrupted`, reasoning/warning/error/recoverable/error_surface, persisted_turn and response_reused flags. Final text reconciles streamed text rather than blindly adding a duplicate bubble. A complete event means the turn ended, not necessarily success. |
| `status.update` | `{kind,text}`; transient status/lifecycle/compacting/process line, not chat content. |
| `session.usage` | `usage` view and/or optional counters/model/provider/context fields. Mid-turn display, not a substitute for terminal usage. |
| `session.title` | `{session_id,title}`; payload ID is the stored key. |
| `error` | `{message}`; session failure outside a normal turn. |
| `notice` | `{message}`; informational notice. |

Sources: `tui_gateway/contracts/events.py:114–195,198–204,263–364`; `tui_gateway/server.py:570–597`. Additional reasoning and tool events exist; keep them typed and separate from user-visible final text. A client must not assume every notification is a text delta.

### 4.4 Reconnect and approval/control

Resume/activate then `session.events.since` with `{session_id,last_seen}`. Standalone replay returns `{events,latest_seq,truncated,count,epoch,open_requests}`; events are recorded notification `params` objects. Compare epoch with ready; if restarted, truncated, or history unavailable, refetch authoritative snapshot/history rather than append an incomplete replay. Sources: `tui_gateway/contracts/sessions.py:724–742`; `tui_gateway/ws.py:648–655`.

The standalone approval methods include `approval.pending`, `approval.received` (request_id acknowledges a card is visible), and `approval.respond` with `{session_id,request_id,choice}`; offered choices may include once/session/always/deny. This is Hermes behavior, not TolkienAI's permission policy. TolkienAI's STRICT per-fix approval must not inherit broad session/always approvals. Source: `tui_gateway/contracts/prompt_voice.py:305–346`.

### 4.5 Canonical gateway authority variant — do not mix contracts

When ready advertises `session_authority:true`, read `runtime.describe` for instance/profile identity and capabilities, then use the canonical contracts. Source: `tui_gateway/contracts/canonical.py` (`RuntimeDescribeResult`); `tui_gateway/contracts/canonical_sessions.py`.

* Canonical `session.create` takes `request_id` (not standalone idempotency_key), source among cli/tui/gui/acp/tool/oneshot, profile/cwd/model/provider and explicit launch settings. Do not forward provider secrets from a browser just because optional fields exist.
* Create/resume returns a canonical snapshot: session_id, stored_session_id, messages/message_count, running, authority_epoch, replay_epoch, last_sequence, subscription_id, revision, execution_generation, pending admissions, prompts and info; optional open_requests/pending_connection/todo state.
* `prompt.submit` takes string text, optional submission_id/input_id/queued/attachments and display controls; its normal admission receipt has `admission_id`, `ref`, `sequence`, `status:queued|started|unknown|terminal`, nullable `outcome`, `authority_epoch`, and nullable `execution_generation`, not the standalone `status:"streaming"` contract. A typed voice-stop phrase can instead return `{voice_stopped:true}`. Use submission_id for retry identity, not an invented duplicate turn.
* `session.interrupt` includes execution_generation. Canonical `approval.respond` requires execution_generation, prompt_id and choice, not the standalone request_id/all shape.
* Canonical replay supports last_sequence/last_seen/replay_epoch and returns events plus latest_seq/last_sequence/epoch/replay_epoch/truncated/snapshot_required/count. Epoch/generation fences prevent stale approvals and replay from controlling a replacement run.

A transition client must branch on capabilities; it must not choose wire semantics from version `0.23.0` alone. This variant is source-observed, not a claim that the currently running service uses it.

### 4.6 Embedded PTY and event sidecar, separately

`/api/pty` accepts input text/bytes and emits binary terminal output; complete resize frames have the escape shape `ESC[RESIZE:<cols>;<rows>]` and are consumed rather than typed into the child. An optional attach identity enables keep-alive registry behavior. The registry is bounded (16 sessions, 30-minute TTL, 1 MiB buffer in this source). This is terminal rendering, not `message.delta` JSON.

`/api/pub?channel=example-channel&...` accepts publisher text and forwards it to `/api/events?channel=example-channel&...` subscribers. The channel grammar is 1–128 ASCII letters/digits/dot/underscore/hyphen. Subscribers are receive-only by convention; publishers are server-side sidecars. `/api/console` instead begins with `{type:"ready",profile,prompt:"hermes> "}` and emits output/error/complete/confirm_required frames for its curated engine. None should be rebranded as TolkienAI's allowlisted-command runner.

Sources: `hermes_cli/web_server_chat.py:29–52,64–125`; `hermes_cli/web_routers/chat_ws.py:88–115,160–218,241–269,475–637,710–760`.

## 5. What `/api/status` returns

This public route is broader than `/api/health` and has mode-dependent redaction. Source: `hermes_cli/web_routers/status.py:383–635`; dashboard component snapshot: `hermes_cli/web_server.py:499–543`.

Normal standalone/dashboard object keys:

* Version/config: `version`, `release_date`, `config_version`, `latest_config_version`, `can_update_hermes`.
* Gateway: `gateway_running` boolean; `gateway_state`; `gateway_platforms` map; `gateway_exit_reason`; `gateway_updated_at`; `gateway_heartbeat_stale_s` (null unless heartbeat stale while alive); `gateway_shared_with` (profile-name array or null).
* Work/lifecycle: `active_agents`, `gateway_busy`, `gateway_drainable`, `restart_drain_timeout`, `active_sessions`. Active session count is best-effort (recent activity within 300 seconds, sampling up to 50 rows); failure/timeout returns zero, not proof no work exists.
* Auth: `auth_required`, `auth_providers` array, `auth_flows` array, `nous_session_valid`. The last is Nous bootstrap-auth validity, not Codex/Gemini inference success.
* Identity/advisory: optional `install_id` only when available; `shared_profile_warning`; `memory` and `disk` advisory objects (fallback `{pressure:"unknown"}`); optional `fts_rebuild` progress. No secret values.
* Components: `components.gateway:{status,state}`; `components.dashboard:{status,recent_unhandled_errors,last_error_at,selftest}`; `components.storage:{status}` and optional `reason:"corrupt"`; `components.platforms:{status,configured,connected}`. `overall` is `ok` only if all component statuses are ok, otherwise degraded. Memory/disk pressure is advisory and does not itself flip overall.
* Topology: `profiles`, `parked_profiles`, `gateway_mode`, `multiplex_standalone_reason`.
* Only when auth_required is false: `hermes_home`, `config_path`, `env_path` (path only, never file contents), `gateway_pid`, `gateway_health_url`, `gateways` with deployment topology. They are omitted on a gated bind even for this route's broad standalone response.

Gateway-hosted Webapp, signed out: an explicit smaller projection permits only `version`, `release_date`, `gateway_running`, `gateway_state`, `overall`, `components`, `auth_required`, `auth_providers`, `auth_flows`. Its signed-out `profile` query is ignored to prevent profile-name discovery. The standalone dashboard deliberately retains a broader public response for its management integration. Do not conflate the two surfaces.

A partial, illustrative status projection (not a full object and not a measurement):

    {"version":"0.23.0","auth_required":true,"auth_flows":["cookie"],"gateway_running":false,"gateway_state":"stopped","overall":"degraded"}

The source's `release_date` literal is `2026.9.24` in `hermes_cli/__init__.py:5`, whereas the install stamp's build date is November 9, 2026. These are different fields, not conflicting observations of today's date. No assumption that this endpoint proves both TolkienAI brains reachable is warranted.

## 6. Deferred: desktop-client cross-check

The Dell's Microsoft Store Hermes `app.asar` is on the Dell and explicitly out of scope for this server run. It was not opened, copied, unpacked, or analyzed. No asar findings, official-client request traces, or source-versus-asar disagreements are asserted. Source comments about Electron/bootstrap are implementation evidence, not an independent desktop-client confirmation.

Prompt 0's contextual Dell bug report was not supplied here or examined. OAuth misdetection and SSH-bootstrap divergences remain unverified client-side questions. The next approved Dell pass should check the actual auth mode, root/bootstrap handling, native versus token auth, profile ownership, session-authority negotiation, send/reconnect semantics, and client version/commit matching without exposing secrets.

## 7. What TolkienAI's web face should reuse from this shape, and what it should do differently.

Reuse the separation of cheap health, detailed authenticated status, REST management, and typed streaming chat; explicit profile/session ownership; correlated receipts separate from final text; stable durable history IDs; replay epochs/sequence deduplication; and non-duplicating final reconciliation. Preserve provider usage events as the basis of the always-visible token counter, with a durable ledger across restarts and manual-only counter resets.

Do differently: keep one lean Python service and one private owner, not Hermes's full administration/plugin/PTY universe. Bind only to approved loopback/tailnet surfaces and authenticate there too. Prefer bounded one-use socket tickets to persistent URL tokens; never expose brain refresh tokens to a browser. Show process readiness separately from last verified brain health and configured-but-not-tested status. Keep private and public try-it doors in separate data/tool authority domains. Use visual settings and a constrained Markdown memory editor, not a generic host-file API. Fail closed on unknown events/capabilities, expired approvals, stale revisions and missing sandbox isolation. Route every command through the exact STRICT allowlist plus per-action approval rules; a logged-in socket is never permission to repair a machine. This recon authorizes no implementation, diagnostics, provider sign-in, live endpoint testing, or Slice 0 work.
