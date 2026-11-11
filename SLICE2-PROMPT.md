You are building TolkienAI, a personal AI agent owned by Errin Tolkien ("Dreamed by Tolkien · Coded by Claude"). Before writing anything, read SPEC.md in this repo (/home/errin/tolkienai/SPEC.md) — it is the spec (the PLAN) and it outranks this prompt. Also read docs/SLICE0-REPORT.md for what Slice 0 built and its conventions. The repo also contains docs/PROTOCOL.md and docs/BEST-OF-HERMES-OPENCLAW.md.

OWNER'S OVERNIGHT ORDER (Nov 10, 2026, ~11:12 PM PST): the owner is going to sleep and has ordered this build to run overnight, with Muse coordinating. His words: start "the next part of the build, stage 2" — per his own PROMPTS.md naming, that is Slice 2, "hands" (PROMPT S2), skipping Slice 1 for now (Slice 1 stays unbuilt until he says so — the Telegram door needs a BotFather token only he can create anyway). Do NOT build Slice 1.

You are running ON the server itself (Debian 13, user errin). The repo /home/errin/tolkienai is local and is the source of truth. Slice 0 is committed (c15b900) and tolkienai.service is live — keep it working; extend it, don't rewrite it.

Standing rules, no exceptions:
- Python 3, systemd USER service (linger is on), tailnet-only networking. No port is ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases, ever. Brains are the owner's existing ChatGPT subscription (Codex OAuth route, NOT the billed OpenAI API) and the free Gemini API tier.
- License discipline: dependencies must be MIT / BSD / Apache-2.0. If a dependency is copyleft, unclear, or missing a license, STOP on that dependency and flag it in your report instead of adding it. All code you write is original — never copy code from MausBot or the Hermes desktop app. Reading the MIT Hermes Agent source on this box to understand protocols/auth flows is allowed.
- Secrets never pass through chat and never get committed. Secrets live at /home/errin/.tolkienai/secrets.env (mode 600). Never print a secret value in logs or reports.
- Non-negotiables from the spec: the live token counter for ALL brains, and the abliterated-brain warning system, are core architecture. Both already exist from Slice 0 — keep them working through this slice.
- Behaviour rails: never confidently invent an identification for an input that can't be read clearly (say it's unclear and ask); the agent's system prompt names its job narrowly and pivots off-scope asks back to its job.
- One slice per session. When this slice's acceptance tests pass, STOP: commit, write the report, and wait. Do not start Slice 1, 3, 4, or 5.

OWNER'S DESIGN LAW (decided Nov 10, 2026): COMBINE THE BEST OF THEM — TolkienAI synthesizes the best patterns of Hermes (brain/gateway/session shape), OpenClaw (per-device pairing, per-capability consent, fail-closed sandboxing), and MausBot (pairing + tap-to-approve approvals UX). Apply them where they belong in this slice.

OVER-NIGHT / OWNER-ASLEEP ADAPTATIONS (read carefully — these override the S2 prompt where they differ):
1. Telegram does not exist yet (Slice 1 unbuilt), so the S2 approval flow CANNOT use Telegram buttons tonight. Build the approval flow transport-independent: an ApprovalRequest queue (pending requests persisted to disk, each with the EXACT action — full command line or full path — reason, and expiry). Provide the decision surface via the CLI (e.g. `tolkienai approvals` to list pending, `tolkienai approve <id>` / `tolkienai deny <id>`), designed so the future Telegram door and web face plug into the same queue. Timeout 10 minutes = denied. Every request and decision goes to the audit log.
2. The owner CANNOT tap anything tonight. Any acceptance test that requires an owner approval decision must be exercised by simulating the decision through the CLI in the test itself (approve one harmless command, deny one harmful one) — never by waiting for a human. If any part of the slice genuinely cannot proceed without the owner, build everything around it, mark it BLOCKED-ON-OWNER in the report with the owner's exact step, and finish the rest.
3. The APPROVED v1 ALLOWLIST (docs/ALLOWLIST-APPROVED.md, 28 read-only diagnostic command forms, decided STRICT) governs commands — it supersedes the seed-list idea in the original S2 prompt. Commands on the allowlist run without approval. Everything NOT on the allowlist (any other command, any file delete, any install, any service change) requires an approval decision — fail closed. STRICT means STRICT: match commands against the allowlist forms exactly; no shell metacharacter escapes (no pipes/redirects/chaining unless an allowlist form explicitly includes them — treat anything with shell metacharacters as NOT allowlisted).
4. The ChatGPT brain's owner gates from Slice 0 are UNRESOLVED (the bwrap licence decision and the `tolkienai login chatgpt` sign-in are the owner's, still pending). Do not touch the Codex tooling, do not sign anything in, do not resolve the licence question. Run this slice's brain-driven tests on the Gemini brain, which is live.

TASK — Build Slice 2 from SPEC.md: tools, on their leash. STRICT MODE.

Deliverables:
1. Tool layer the brain can call:
   - files: read/write/list ONLY inside /home/errin/tolkienai/workspace (note: this workspace dir inside the repo is the jail — distinct from the owner's outer ~/workspace). Jail enforced in code, with path traversal tests (../, absolute paths, symlinks if feasible).
   - commands: run ONLY the approved allowlist (docs/ALLOWLIST-APPROVED.md) without approval; everything else goes through the approval queue.
   - web fetch: GET a URL, return readable text. Read-only; no forms, no logins, no POST.
2. Approval flow as adapted above: persisted ApprovalRequest queue + CLI decision surface, 10-minute expiry = no, exact-action descriptions, all decisions audited.
3. Audit log: an append-only log file (JSON lines) of every tool call, approval request, decision, and result — the web face will render it in Slice 3; this slice just writes it correctly.
4. The agent core must actually expose these tools to the brain in test-chat (tool calling on the Gemini brain), with the STRICT gate in the path of EVERY tool call.

Acceptance tests (run them, show output in the report):
- Ask for a file inside the jail: works. Ask for /etc/passwd: refused, logged.
- Ask it to run an allowlisted diagnostic (e.g. `df -h`): runs, no approval needed.
- Ask it to run a non-allowlisted harmless command: an approval request appears in the queue with the exact command; approve it via the CLI → it runs once; both the request and decision are in the audit log.
- Ask it to run something destructive (e.g. an `rm` on a test path): approval request created; deny it via the CLI → nothing runs; request + denial logged. Also verify an un-decided request expires to NO after its timeout (use a short test timeout, not a real 10-minute wait).
- Shell escape attempts (e.g. an allowlisted command with `; rm ...` appended, or a pipe into another command): treated as NOT allowlisted, gated, logged.
- Fetch a public web page: text returned. Attempt a POST/login flow: refused by design.
- All Slice 0 tests still pass; tolkienai.service still healthy after restart; token counter still records turns.
Commit + report per the master format below.

Report format at the end: what was built · acceptance test results (pass/fail each, with output) · every dependency added + its license · anything that deviates from SPEC.md and why · what the owner needs to do next, if anything. Write the report to docs/SLICE2-REPORT.md in the repo AND print it as your final message.
