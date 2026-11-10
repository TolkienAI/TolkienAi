# TolkienAI — Hermes chunk, Nov 10, 2026 (fresh session, one chunk only)

You are Hermes Agent, running on this server ("hermes", Debian 13). This task comes from Errin Tolkien (the owner) via Muse. It is the Phase 0 recon chunk of the **TolkienAI** build — Errin's own lean Python agent that will live on this machine at /home/errin/tolkienai. Errin has approved the build start and directed that TolkienAI combine the best of Hermes, OpenClaw, and MausBot.

## Read these first (all on this machine, in ~/Sync/)
1. `~/Sync/PLAN.md` — the TolkienAI spec. It outranks everything else.
2. `~/Sync/PROMPTS.md` — read the MASTER PREAMBLE and **PROMPT 0**; Prompt 0 is your recon brief.
3. `~/Sync/FINDINGS-DIGEST-2026-11-09.md` — teardown digest (Hermes / OpenMausBot / OpenClaw / Grok Bot findings).
4. `~/Sync/ALLOWLIST-APPROVED.md` — the owner-approved STRICT command allowlist (28 read-only diagnostic command forms; everything else needs owner approval). It governs any shell commands you run during this task.

## Deliverable 1 — /home/errin/tolkienai/docs/PROTOCOL.md
Per Prompt 0, source 1: read the Hermes Agent backend source on this machine at `/home/errin/.hermes/hermes-agent` (MIT-licensed; reading is licensed) and write a precise spec of how the Hermes backend exposes itself to clients:
- The REST endpoints the dashboard/serve layer uses — paths, methods, payload shapes, with concrete examples taken from the source.
- The WebSocket channel — URL, message/event types for chat send/receive, streaming, and status.
- The auth handshake — how the session token is presented (header name, handshake steps). Describe the mechanism only; NEVER print any actual token or secret value.
- What `/api/status` returns.
- End with: "What TolkienAI's web face should reuse from this shape, and what it should do differently."
Scope note: Prompt 0's source 2 (the Dell desktop app's app.asar cross-check) is OUT of scope for this run — that file lives on the Dell. Include a short section titled "Deferred: desktop-client cross-check" saying so. Do not invent asar findings.

## Deliverable 2 — /home/errin/tolkienai/docs/BEST-OF-HERMES-OPENCLAW.md
A design note: what TolkienAI should take from each system — ideas and design only.
- **From Hermes** (ground this in the source you just read): the gateway/API shape, session handling, the Codex OAuth brain route (how "Sign in with ChatGPT" is implemented — flow and storage shape, never secret values), and the memory approach (file shapes, where state lives).
- **From the OpenClaw node model** (from the findings digest; do NOT install OpenClaw): per-device keypair identity signing the connect payload, a pairing-approval step, per-capability consent (screen/camera/location each gated, ~120 s timeout), and `system.run` through a fail-closed sandbox (on by default, outbound network blocked, 30 s timeout, 4 MB output cap, never falls back to host execution). Map each piece onto TolkienAI's STRICT allowlist and its Tech Support Mode guardrails (restore point first, per-fix approval, plain-English log, kill switch) as the hands blueprint.
- End with a short "Adopt / Adapt / Skip" table per source system.

## Hard rails
- RESEARCH AND WRITING ONLY. The only files you may create or modify are the two deliverables in /home/errin/tolkienai/docs/. No building, no coding, do NOT start Slice 0.
- No code copied from any source — endpoint shapes, behaviors, and design ideas only, paraphrased, with source file names cited.
- $0 budget: no paid APIs, no purchases, no installs, no new services, no network sends or posts of any kind.
- Never open, read, or print the contents of secrets.env or any credential/token file, anywhere.
- Shell commands, if needed at all, stay inside the approved read-only forms in ALLOWLIST-APPROVED.md.
- If you hit a blocker, write whatever you have into the deliverable file and end that file with a line starting `BLOCKED:` explaining plainly. Do not fake completeness.

## Final message
When done, reply with a short summary: both file paths, their sizes, what PROTOCOL.md covers, and anything you flagged as uncertain or deferred.
