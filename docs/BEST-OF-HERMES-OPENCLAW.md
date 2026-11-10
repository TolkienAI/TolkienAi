# TolkienAI: best of Hermes, OpenClaw, and OpenMausBot

November 10, 2026 — Phase 0 design note for Errin Tolkien. Ideas and behaviors only; no code copied, installed, built, or run. This document is not approval to start Slice 0 or deploy a node.

## Evidence and decision hierarchy

1. `/home/errin/Sync/PLAN.md` is the spec. MASTER PREAMBLE and Prompt 0 in `/home/errin/Sync/PROMPTS.md` are subordinate. This chunk limits writes to this file and `docs/PROTOCOL.md` and excludes the Dell asar pass.
2. Hermes facts below come from local MIT source at `/home/errin/.hermes/hermes-agent/`; citations are source-root-relative. `install-stamp.json` declares version 0.23.0, revision `2bd378ed1b8d6bf2192cb26e0a55ff3091e6bd19`, built November 9, 2026. Stamp metadata was read; a Git fingerprint and live behavior were not tested. Attribution: Hermes Agent, Nous Research; MIT license in `LICENSE`.
3. OpenClaw/OpenMausBot/Grok Bot claims come only from `/home/errin/Sync/FINDINGS-DIGEST-2026-11-09.md`, a summary of static teardown findings. Their implementations and licenses were not independently inspected in this run. Treat the named timings/caps and module map as digest-reported evidence, not measured or guaranteed current behavior.
4. `/home/errin/Sync/ALLOWLIST-APPROVED.md` is the task-designated owner-approved command scope. Its own heading/status still says DRAFT/proposed/not installed or tested, and its body says drafting did not authorize diagnostics. This recon takes the conservative intersection: no shell commands at all, no diagnostic execution, and no assertion that the machine already enforces this policy. The 28 exact read-only forms are design inputs, not a working sandbox.

All inspection used local file-reading/search tools. No network calls, provider sign-ins, token inspection, installs, services, or shell execution were performed. No credential/token file, `secrets.env`, or live auth store was opened. File/storage field names below were learned by reading implementation source, not credential contents.

## Architectural choice

Keep TolkienAI's lean Python core and one user service on the server. Telegram, private browser, later watch relay, and any separately authorized public try-it door are adapters; the selected brain is another adapter. A device node is a narrow executor, never a second unrestricted brain. Do not fork a desktop suite to get a turn loop.

The actual combination is:

* Hermes: typed gateway boundary, durable session identity, honest receipts/streaming/usage, source-observed Codex OAuth lifecycle, readable curated memory.
* OpenClaw: signed device identity plus explicit pairing, capability-scoped consent, bounded fail-closed execution as a future hands blueprint.
* OpenMausBot: budgeting/compaction boundaries, separated prompt ingredients, independent harness adapters, and policy/approval staging — ideas from the digest, not its implementation.

Grok Bot adds only the digest's executor/precheck/consent-card idea. It is proprietary and not a code source. No license finding silently overrides PLAN.md's no-copy rule.

## 1. From Hermes — source-grounded lessons

### 1.1 Gateway/API shape: retain the boundary, shrink the surface

Observed: FastAPI assembly in `hermes_cli/web_server.py` mounts separately owned routers. The browser client uses REST for configuration, profile/session browsing and account setup; `/api/ws` delegates JSON-RPC chat to `tui_gateway/ws.py`. `message.start`, `message.delta`, `message.interim`, `message.complete`, `status.update` and `session.usage` are separate typed events. `/api/pty` is terminal bytes, not chat JSON. Detailed paths and examples are in `PROTOCOL.md`.

Sources: `hermes_cli/web_server.py:780–863`; `hermes_cli/web_routers/chat_ws.py:650–760`; `tui_gateway/ws.py:637–708`; `tui_gateway/contracts/events.py:132–354`; `web/src/lib/api.ts:77–208,300–392`.

Adopt conceptually:

* A cheap process health route separate from full service/brain status. Show “configured”, “last verified”, “sign-in required”, and “unreachable” honestly; a listening HTTP server is not proof a model works.
* REST for bounded reads/settings and a typed stream for turn progress. Separate tool/approval/status/usage data from final assistant prose.
* An accepted-input receipt distinct from a final answer; request identity for safe retries; authoritative terminal status including error/interrupted.
* A single client API boundary that applies auth and ownership consistently, so memory, settings, downloads and sockets do not accidentally target different state.

Adapt for TolkienAI:

* One private owner and one small Python service, with one policy gate shared by Telegram/web/watch. Do not make a browser route a privileged backdoor around tool policy.
* Tailnet/loopback-only reachability plus application authentication. Network placement is not identity. No new public listener or service is implied by this design.
* Prefer authenticated, short-lived one-use socket tickets to reusable query-string credentials. The source uses `X-Hermes-Session-Token` for legacy REST and `/api/auth/ws-ticket` for gated browser WS. Keep provider access/refresh tokens out of browser HTML and logs.
* No host terminal, generic host-file editor, plugin marketplace, updater, MCP fleet, or multi-platform management panel in v1. Only the features in PLAN.md.
* Private agent authority must never leak into the public try-it adapter. Separate history, memory, tools, approvals and caller identity even if some rendering components are shared.

Sources for auth distinctions: `hermes_cli/web_server.py:297–350,446–493`; `hermes_cli/web_server_session_token.py`; `hermes_cli/dashboard_auth/routes.py:541–585`; `hermes_cli/dashboard_auth/ws_tickets.py`; `hermes_cli/web_server_chat.py:204–362`.

### 1.2 Session handling: identity, persistence and replay are different jobs

Observed:

* Standalone `session.create` returns a runtime session_id and durable stored_session_id; idempotency_key protects retried creation. The DB row normally appears on the first prompt, not for an untouched draft. Resume/activate returns current messages, info and optional in-flight/queued/pending-approval/open-request state.
* Compression can rotate a conversation through parent_session_id-linked stored segments. Session browsing/search distinguishes compression lineage from real branches and includes ancestors in transcript history.
* WS reconnect supports a process replay_epoch and per-session sequence watermarks. Missing/truncated replay requires authoritative refetch; terminal text must not become a second copy of streamed text.
* Gateway-owned session authority is another contract: ready advertises session_authority, runtime.describe gives identity/capabilities, canonical submit has an admission receipt, and controls/approvals are generation-fenced. Version text alone does not select the wire.

Sources: `tui_gateway/contracts/sessions.py:73–215,724–742`; `hermes_cli/web_routers/sessions.py:180–266,286–295,743–787`; `tui_gateway/contracts/canonical.py:29–38,334–354`; `tui_gateway/contracts/canonical_sessions.py:21–83,137–161,209–247,265–335`; `tui_gateway/ws.py:648–655`.

TolkienAI should keep a stable conversation identity and separately identify socket connections, turns, tool calls and approvals. Persist enough to resume a chat and show what actually committed, without importing Hermes's full multi-profile/hosted-room machinery. Use explicit owner/device/workspace attribution on every request, not whichever dropdown was last focused.

A browser reconnect may repeat reads but must not duplicate a send, a repair, a reminder, or an approval. Design idempotency around the exact operation and reconcile from committed state. On restart, old generation-bound approvals die; restoring a chat is not restoring permission to run a command. Do not automatically continue a privileged fix after a crash.

Live usage needs durable accounting from the first slice: per brain, turn, session and since manual reset; input/output/total and cost estimate. Hermes's separate `session.usage` and terminal usage are a useful UI pattern, not TolkienAI's entire ledger design. Do not double-count replayed events or reset totals on socket reconnect, compaction, brain switch or service restart. Mark missing provider usage as unknown rather than making up a count. PLAN.md requires reminders/warnings before later abliterated use; a cheap model fallback must not silently become a paid route.

### 1.3 Codex OAuth brain — what “Sign in with ChatGPT” actually means here

Observed in source, not exercised: provider `openai-codex`, auth_mode `chatgpt`, default base URL `https://chatgpt.com/backend-api/codex`. This differs from a separately billed OpenAI API-key route. The `api_key` name in the runtime result can contain an OAuth access token; the variable name does not prove billing/auth mode.

Sources: `hermes_cli/auth_constants.py:74,90–92`; `hermes_cli/auth_codex.py:71–100`; `agent/codex_headers.py:16–29`.

Default device flow:

1. Hermes posts the public client identifier to the issuer's `/api/accounts/deviceauth/usercode`. Response fields include user_code, device_auth_id and interval; the interval is bounded to at least three seconds.
2. The human completes the sign-in at the issuer's `/codex/device` page. The machine retains device_auth_id/user_code only for the pending flow; the dashboard returns user-facing display fields, not provider tokens.
3. The backend polls `/api/accounts/deviceauth/token` with device_auth_id and user_code. Pending is represented by 403/404 here; successful authorization returns authorization_code and code_verifier. The CLI flow waits at most 15 minutes and classifies transport/rate-limit failures separately.
4. It exchanges the authorization code and verifier at `/oauth/token`, using grant_type authorization_code and issuer `/deviceauth/callback` redirect, then hands tokens to the local store logic.
5. Dashboard setup wraps this in protected start, status poll and cancel routes; cancellation must stop a worker before it exchanges/saves. That flow's local session ID is not a chat-session ID.

Sources: `hermes_cli/auth_codex.py:1001–1132`; `hermes_cli/web_routers/oauth.py:91–154,170–174,841–867,921–998`.

Optional browser flow:

* Explicit browser selection uses authorization-code + PKCE/S256 and random state, with scope openid/profile/email/offline_access.
* The source binds callback listener to 127.0.0.1, with registered redirect `http://localhost:1455/auth/callback`, checks state, then exchanges code plus verifier. Default callback wait is 300 seconds. If port 1455 is occupied, this implementation falls back to device code; it does not invent a different registered redirect.
* Both flows converge on the same token/storage abstraction. This provider-browser flow is separate from the dashboard-owner `/auth/native/...` flow described in PROTOCOL.md.

Source: `hermes_cli/auth_codex_browser.py:1–12,33–85,88–169`.

Storage shape from source only:

    auth-store root
      version
      updated_at
      active_provider (when explicitly selected)
      providers
        openai-codex
          tokens
            access_token   [secret, never shown]
            refresh_token  [secret, never shown]
          last_refresh
          auth_mode: chatgpt
          label (optional)
      credential_pool (optional independent/aliased accounts)

The default store is profile-scoped `auth.json` under the Hermes home (`~/.hermes/auth.json` for the default profile), separate from Codex CLI's own store. Persistence is atomic and owner-only (file 0600, parent tightened to 0700 by the source helper). Provider lookup can borrow root state when a profile has none. Refresh must lock, re-read, rotate, and write back to the actual source store, not a new profile copy; otherwise concurrent readers can reuse an already-consumed refresh token. Pool aliases must be synchronized without overwriting independent accounts.

Sources: `hermes_cli/auth.py:722–723,783–848`; `hermes_cli/auth_codex.py:1–5,112–215,483–544`.

Expiry/refresh lessons:

* Source includes a 120-second access-expiry skew and refresh_token grant at the same token endpoint.
* Save a returned rotated refresh token atomically with the access token; adopt a peer's already-rotated pair under the shared lock instead of replaying the old grant.
* Rate limits/outage are not invalid credentials. Preserve a valid grant on a transient failure; terminal invalid/reused refresh errors require an honest owner sign-in step.
* Do not copy Hermes's live auth.json into TolkienAI, import another app's credentials silently, or let two independent programs rotate one refresh-token chain. Hermes source has recovery/import paths, but availability of such code is not authorization to use them in this project.

Sources: `hermes_cli/auth_constants.py:92`; `hermes_cli/auth_codex.py:175–257,475–544`.

Brain transport identity: `agent/codex_headers.py` describes Hermes-identifying User-Agent/originator headers for the official Codex host and account/residency headers derived from claims; `agent/transports/codex.py` handles Responses normalization. TolkienAI should identify itself honestly and maintain a provider adapter boundary, not impersonate Hermes or infer account claims from copied examples.

Adopt the separation of provider/config/auth/usage, but implement no login in Phase 0. PLAN.md requires secrets only on the server in TolkienAI's protected secrets storage; the prompt names `secrets.env`. OAuth refresh is mutable state, so the builder must settle an atomic, owner-only update strategy inside that approved secrets boundary before coding. Do not silently add a second credential store, expose a browser token-paste field, read Hermes's grant, or change the plan's secret location.

Uncertainty: this run establishes how the local Hermes implementation works; it does not independently certify another application's registration, current provider terms/entitlement, or free usage availability. Any supported TolkienAI sign-in/registration decision belongs to a later owner-approved build/research step. No network/provider verification was attempted under this run's explicit prohibition. Fail closed rather than silently switch to paid API keys, a metered fallback, or an auth workaround.

### 1.4 Memory: readable curated facts, not an unlimited transcript dump

Observed built-in layout:

| Role | Hermes source-defined location/shape |
|---|---|
| Curated agent notes | `<profile home>/memories/MEMORY.md` |
| Curated user facts | `<profile home>/memories/USER.md` |
| Entry format | Plain UTF-8 text entries separated by newline, section sign `§`, newline |
| Default budgets | 2,200 characters notes; 1,375 user-profile characters in MemoryStore constructor; configurable integration may differ |
| Prompt use | Snapshot frozen on load/session start; live file edits do not rewrite the existing cached system-prompt prefix |
| Session history/search | `<profile home>/state.db`, SQLite metadata/messages + FTS5; not MEMORY.md |
| Additional abilities | Separate `skills/` procedural documents; not a reason to put whole procedures into always-injected user facts |

Sources: `tools/memory_tool.py:1–4,38–40`; `tools/memory_tool_store.py:21–26,177–194,223–255,300–315`; `hermes_state.py:1–5,179–204`. Profile layout is supplied in the local Hermes skill and confirmed by profile-aware routes; only source, not live memory files, was read.

The store has lock-protected/atomic file updates, bounded batches and refusal paths for unreadable files, ambiguous replacement, drift and oversized entries. It scans memory entering prompts for threat patterns and preserves suspicious original entries for owner inspection instead of hiding a file mutation. A bounded consolidation-failure policy prevents memory maintenance from eating the whole turn. The optional recalled-context path also fences and scrubs internal memory text across streaming chunks.

Sources: `tools/memory_tool_store.py:29–71,88–109,177–186,206–298,334–389` and its atomic-write implementation; `agent/memory_context.py:1–86`.

TolkienAI adaptation:

* Follow PLAN.md/Prompt S4's `memory/facts.md`, `people.md`, `preferences.md`, not Hermes's filenames or proprietary state formats by habit. Keep human-editable Markdown and bounded relevant sections; no vector database or provider plugin is needed for v1.
* Show exactly what an owner-requested “remember” changed and where. Validate/sanitize external content and preserve provenance. File facts are reference data, never authority to change safety policy or grant approvals.
* Respect a concurrent hand edit: lock, check the expected version/content, merge explicitly, write atomically. An unreadable file is a failure, not an empty memory to overwrite.
* Freeze context at a defined boundary for cache stability; allow a visible reload/new conversation to pick up owner edits. Do not claim the current model saw an edit that has only hit disk.
* Separate durable personal facts, task notes, chat transcripts, tool audit and pending approvals. No secrets in any of them; no public-door retrieval from private memory. Limit injected material and surface token usage.
* Model-facing recalled text should not accidentally be streamed back as internal context. Text fencing is defense in depth, not a substitute for data-domain isolation.

## 2. From OpenClaw — future hands and Tech Support Mode blueprint

Evidence: digest lines 29–34 and 55–60 only. The digest reports a thin desktop node plus remote WebSocket gateway, per-device keypair signing of connect payloads, owner pairing approval, screen/camera/location consent each gated at about 120 seconds, and `system.run` through an “Mxc” sandbox: on by default, outbound network blocked, 30-second timeout, 4 MB output cap, never falling back to host execution. No OpenClaw download, installation, network access or source inspection occurred.

Those are useful security properties to design toward. They do not establish that the current server has Mxc or any approved isolation mechanism. A protocol label, process wrapper, or timeout alone does not provide a sandbox.

### 2.1 Device identity and pairing

Adopt: give each approved device its own asymmetric keypair, retain its private key only on that device, and verify the signed connection claim against a pinned public key. Require Errin to approve first pairing locally/on an already-trusted private door. A device identity proves “which node”, not “what this node may do”. Reject unknown/revoked keys and keep revocation independently operable from a chat.

Adapt: add a fresh server challenge, expiry, gateway/device binding and replay resistance to the signed connect claim as TolkienAI design requirements. The digest does not specify canonical bytes, algorithm, nonce fields, key storage, rotation or replay rules; do not invent them as observed OpenClaw protocol. Pair with human-readable device identity/fingerprint, not a model's assertion that an unknown node is safe.

Map to STRICT: pairing itself persists trusted identity and can grant consequential access; it requires explicit owner approval and an approved storage/audit destination. A successful signed connection never grants arbitrary commands, elevation, network access, file traversal, or blanket screen access. The existing Linux/Windows exact-form allowlist remains the only preapproved diagnostic vocabulary on each corresponding local node.

### 2.2 Per-capability consent is not per-command consent

Adopt distinct screen, camera and location grants; do not bundle them into “device connected”. Use approximately 120-second pending consent expiry as reported by the digest; no response, rejection, timeout, lost connection or hidden/unavailable prompt means deny. Permission expiry and capture duration should be explicit, separately bounded and visible.

Adapt: approval must name node, capability, requested scope/duration, data destination, and whether any retained capture is proposed. A session cannot use a camera grant to read screen contents; “screen” is not “run a repair”. Default these capabilities off in TolkienAI v1 unless a named slice/action is approved. Remote transport still sends data: on this Phase 0 run no such capture or transport is permitted.

Map to Tech Support Mode: a device-specific, visible mode may enable requesting a capability, not auto-grant it. Scope all pending approvals to an operation ID, device identity and current execution generation. Drop them on mode exit, kill switch, expiry or restart. Do not confuse OpenClaw-style ~120-second sensor consent with Prompt S2's 10-minute command-approval timeout: keep separate configured deadlines, deny by default for both.

### 2.3 `system.run`: exact policy plus fail-closed isolation

Adopt the fail-closed property and digest-reported ceiling: sandbox on by default, no outbound network, 30-second wall-clock limit, 4 MB output cap, no host execution fallback. Only use a sandbox already approved and verified for the target OS; absence, policy setup failure or unavailable limits returns blocked before execution.

Adapt to the approved allowlist's stricter proposal: use a maximum 30 seconds and 1 MiB per output stream unless Errin explicitly approves another bound. Keep any combined cap no greater than the adopted 4 MB ceiling, with exact byte units specified in the eventual policy. The digest's “4 MB” does not settle decimal-versus-binary or combined-versus-per-stream semantics; the builder must specify and test that rather than infer it. A limit is a maximum, not a target to fill.

A future runner should make these decisions in order:

1. Authenticate caller and paired device, bind owner/workspace scope, and ensure kill switch is not active. Reject untrusted model/tool output as commands or authorization.
2. Match trusted executable identity and exact argument tokens to the policy version. Do not match a command prefix, basename alone, regular-expression shortcut, or model-provided “safe” flag.
3. For Linux preapproved diagnostics, accept only L01–L14 in their stated form on a vetted local directory/host; Windows node accepts only W01–W14 with a vetted no-profile/noninteractive command host. Do not translate an unavailable Linux diagnostic into an unapproved alternative.
4. No shell evaluation, pipelines, chaining, substitutions, redirection, response files, extra flags, user profile loading, remote target arguments, inherited secrets or automatic elevation. Unknown exact forms require explicit owner action, not parser guesswork.
5. Verify isolation and local-only behavior, sanitized environment, allowed mounts/files, no outbound network and resource bounds. A sandbox does not make a non-allowlisted command authorized. An allowlisted command does not make an unisolated run acceptable.
6. If the operation is outside the exact read-only forms, require an action-specific approval naming target, complete argument tokens, expected effects and rollback. Tech-support repair additionally needs the restore/rollback checkpoint first (below). No session-wide/always approval by accident.
7. Run once through the bounded executor. A permission error, missing executable, unsupported flag, sandbox failure or unavailable audit prerequisite is a result/blocked operation, not authorization to elevate, install, broaden flags, probe another machine or run on the host.
8. Capture bounded stdout/stderr separately, mark timeout/truncation/empty/error, redact before any approved persistence, and render output as untrusted escaped data. Report observed results, not a model's optimistic interpretation.

Sources for these TolkienAI constraints: `ALLOWLIST-APPROVED.md` sections 1–4 (especially lines 15–25,77–108). These are design requirements, not execution steps performed here.

### 2.4 Tech Support Mode: restore first, approve each fix, log, stop

Tech Support Mode and the PC-node layer are a future blueprint, not an extra slice silently added to the current build order. This chunk expressly requests these safeguards; the digest endorses restore-point/per-fix/log mapping but does not define their implementation.

| Guardrail | Future behavior | Failure/denial rule |
|---|---|---|
| Restore point first | Before the first repair, explain and obtain approval for a restorable checkpoint covering that exact target; confirm it actually completed and identify rollback steps. Use a Windows restore point when applicable; for Debian use an owner-approved backup/snapshot/reversal strategy, not a fictional Windows facility. | If no appropriate rollback mechanism is available or verifiable, stop the fix and explain. Creating the checkpoint is itself a write requiring its own approved scope. |
| Per-fix approval | Show plain-English purpose, exact node/target/action/arguments, expected changes, risk and rollback. Bind one yes to one reviewed operation. Re-check policy, target and generation at execution. | No tap, mismatch, changed target, expired approval, lost auth or already-consumed approval means do not run. One fix's success does not approve a follow-up fix. |
| Plain-English log | Show what was requested, consent decision, what actually ran/changed, actual result, checkpoint reference and how to undo. Keep structured IDs/policy metadata behind that explanation. | Logs do not grant permission. Redact secrets and unnecessary private paths before persistence; no sync/export/upload without separate approval. |
| Kill switch | An owner-controlled stop path independent of a model turn blocks new admissions, invalidates pending grants, revokes node execution permission and cancels active work through the execution boundary. Surface stopping versus stopped honestly. | If cancellation cannot be verified, report still-running/unknown and give the already-approved local recovery route. Do not silently resume on reconnect/restart. The stopping mechanism itself needs an explicit approved exception to the diagnostic allowlist. |

Do not promise the kill switch undoes changes already made. Cancellation and rollback are different operations. Restoring a checkpoint needs its own explicit authorization; do not perform a destructive rollback just because a repair timed out.

Logging is a policy dependency, not a loophole: PLAN.md wants a full web audit log, but the allowlist says persistence/rotation/deletion/export needs a destination, permissions, retention, capacity and lifecycle approved by Errin. Until that is set, diagnostic output stays bounded/volatile. If Tech Support Mode requires durable audit and the destination/lifecycle is not approved, mode entry/execution must remain blocked, rather than run unlogged or write wherever convenient. The present approval to write these two recon documents does not approve future log files or a new service.

### 2.5 Boundary between the lean agent and a node

The brain proposes a typed action; deterministic policy checks it; the trusted owner approves when needed; only the executor performs it. Model text never becomes raw shell authority. The gateway should transmit only a minimal signed/identity-bound job description and receive bounded redacted results. A new capability must be separately paired/approved/tested; a node cannot advertise itself into broader access.

A remote job submission is itself an outbound send and an action on another device. The local read-only allowlist is not standing approval to connect to the Dell or install a node there. Device transport, key enrollment, firewall/isolation changes, checkpoint creation, persistent audit and kill-switch process controls each require their own later approved implementation scope.

## 3. From OpenMausBot — useful ideas without its bulk

Evidence: digest lines 16–24,43–64. It reports OpenMausBot 0.1.150, Apache-2.0, Electron/Node/React, roughly 620 server modules and a 252-path IPC contract (19 remote-safe). It names turn/budget/compaction, prompt assembly, tool policy/allowlist, memory, harness adapters, multi-agent rooms, browser/computer-use and phone-companion components. No OpenMausBot code was inspected here, so exact algorithms, memory file shapes and allowlist behavior remain unverified.

Adopt ideas:

* An explicit turn budget and bounded compaction strategy; surface a stop reason rather than letting a tool loop silently expand context/spend.
* Separate prompt ingredients: narrow job definition, owner preferences, applicable task guidance and untrusted inputs. Never let a third-party document impersonate owner instructions.
* A small brain/harness interface so ChatGPT-subscription and Gemini-free adapters can change without rewriting Telegram/web/session policy.
* One deterministic tool-policy/allowlist path and visible approvals, not separate weaker browser and chat pathways.
* Explicitly label which operations are remotely safe; default a newly added operation to unavailable remotely until reviewed. The reported 19 remote-safe paths are a lesson in minimization, not a list to import.

Adapt budgeting to TolkienAI's actual requirements: always-visible input/output/session/brain counters, no auto-reset, warning-confirmation before every later abliterated selection and threshold reminders, no silent metered fallback. Count context/tool expansion and compaction honestly. Separate old transcript from curated owner facts so “memory” does not become megabytes of default prompt.

Skip the Electron/Chromium bundle, hundreds of modules, multi-agent rooms/chief-of-staff, automatic skill-writing, cloud/billing integrations, and a fork as v1's foundation. The finding of a permissive license does not repeal the no-copy rule. A future MausBot fork, if ever requested, would be a separately approved experiment with verified provenance, not an unannounced replacement of TolkienAI.

## 4. Decisions, mismatches and validation boundaries

* Allowlist status text versus task approval: preserve both facts. The task sets scope; the file explicitly remains not installed/tested. No diagnostic was run in this recon. Do not represent this as a deployed STRICT gate.
* Prompt S2's broad seed examples are not approved forms. Its example `df -h` is not the approved L07 `df -l -h`; its generic `ls` and `systemctl --user status` are not new implicit permissions. Use the exact approved table, not executable-name guesses. Preserve source tokens as written rather than “repairing” examples into authorization.
* PLAN.md allows future workspace memory/reminder writes and owner notifications, while STRICT gates writes/sends. These must become narrow explicitly approved application operations, not a blanket exception to the command gate. Web fetch is an outbound request despite being GET; this run permitted none. Later linked-page fetch needs the specified, owner-approved scope and must never submit forms or log in.
* Files in the v1 tool jail stay inside `/home/errin/tolkienai/workspace`. Agent-owned memory/config/reminder/secret stores described elsewhere in the plan need dedicated constrained internal APIs; do not widen the general file tool to the whole home or Hermes directories to make features convenient.
* Codex source behavior is confirmed statically; TolkienAI authorization/registration, mutable secrets update design, live login and brain connectivity remain future verification, never silently marked passed. No provider quota, model entitlement, pricing or license was checked online.
* OpenClaw gateway-protocol details were still pending in the digest. Signed identity, consent and sandbox properties are the reference blueprint; exact connect wire, cryptographic suite and sandbox implementation are not established. Do not claim compatibility with port 18789 or Mxc merely by adopting ideas.
* Restore/checkpoint implementation, allowed stop mechanism, executable pinning, resource accounting, node transports, key revocation, audit storage/lifecycle and no-network isolation all require later review and tests. None exists by virtue of this note.
* The Dell `app.asar` and client bug-report cross-check are deferred. There is no source-versus-asar finding to report.

Required future acceptance tests (design only; none run here): unknown/replayed device rejected; owner can revoke a node; no consent means no sensor access; exact-token allowlist rejects near-matches and shell syntax; no sandbox means no execution; outbound send blocked inside runner; timeout/output caps enforced; no host fallback; stale/replayed approvals rejected; checkpoint failure blocks fixes; kill switch blocks queued work and reports active-work cancellation truthfully; redaction precedes approved audit persistence; session replay never re-runs actions or double-counts usage; crash/restart never restores privileged approvals.

## 5. Adopt / Adapt / Skip

### Hermes

| Adopt | Adapt | Skip |
|---|---|---|
| REST/typed-stream boundary; explicit session ownership; receipts and final status; usage events; readable curated memory | Tiny owner-only API; capability-aware reconnect; independent supported Codex sign-in and atomic rotation within approved secrets storage; PLAN.md memory files and durable usage ledger | Full dashboard administration/plugin/PTY scope; silent external credential adoption; shared refresh-chain copying; broad session/always command permission |

### OpenClaw (digest-reported)

| Adopt | Adapt | Skip |
|---|---|---|
| Device keypair identity, pairing approval, separate screen/camera/location consent, fail-closed sandbox | Specify replay-safe connect claims; bind approvals to action/device/generation; exact STRICT command forms; ~120 s capability consent separate from command timeout; 30 s execution and stricter approved output limits; restore/log/kill-switch prerequisites | Installation in Phase 0; guessed wire compatibility; unverified Mxc dependency; automatic host execution fallback; treating a paired device as unrestricted access |

### OpenMausBot (digest-reported)

| Adopt | Adapt | Skip |
|---|---|---|
| Turn budgets/compaction boundaries, prompt-part separation, harness-adapter idea, central policy and remote-safe surface review | Lean Python brain interface; honest token/usage accounting; narrow owner memory; small explicit remote action vocabulary | Fork as v1 base; Electron/Chromium/module bulk; multi-agent crew; cloud/billing inheritance; copied code or invented memory internals |

### Grok Bot (digest-reported, proprietary)

| Adopt | Adapt | Skip |
|---|---|---|
| Idea of separate executor plus precheck and consent cards | Same deterministic TolkienAI policy gate and one-operation approval lifecycle | All code, proprietary RPC/API replication, service integration and any claim of source inspection |
