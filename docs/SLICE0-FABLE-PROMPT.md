You are building TolkienAI, a personal AI agent owned by Errin Tolkien ("Dreamed by Tolkien · Coded by Muse & Claude"). Before writing anything, read SPEC.md in this repo (/home/errin/tolkienai/SPEC.md) — it is the spec (the PLAN) and it outranks this prompt. Also read docs/PROTOCOL.md and docs/BEST-OF-HERMES-OPENCLAW.md in this repo before designing the skeleton.

You are running ON the server itself (Debian 13, user errin). The repo /home/errin/tolkienai is local and is the source of truth. Ignore any older instruction about working via SSH from a Dell.

Standing rules, no exceptions:
- Python 3, systemd USER service (linger is on), tailnet-only networking. No port is ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases, ever. Brains are the owner's existing ChatGPT subscription (Codex OAuth route, NOT the billed OpenAI API) and the free Gemini API tier.
- License discipline: dependencies must be MIT / BSD / Apache-2.0. If a dependency is copyleft, unclear, or missing a license, STOP and flag it in your report instead of adding it. All code you write is original — never copy code from MausBot or the Hermes desktop app. Reading the MIT Hermes Agent source on this box to understand protocols/auth flows is allowed.
- Secrets never pass through chat and never get committed. The Gemini key ALREADY EXISTS at /home/errin/.tolkienai/secrets.env (mode 600, contains GEMINI_API_KEY) — your secrets loader must read THAT file. Never print its value in logs or reports.
- Non-negotiables from the spec: the live token counter for ALL brains, and the abliterated-brain warning system, are core architecture, not features to add later.
- Behaviour rails: never confidently invent an identification for an input that can't be read clearly (say it's unclear and ask); the agent's system prompt names its job narrowly and pivots off-scope asks back to its job.
- STRICT command policy is decided. The approved v1 allowlist is docs/ALLOWLIST-APPROVED.md (28 read-only diagnostic forms) — it governs a LATER slice; Slice 0 builds no command execution, but the skeleton's config must encode STRICT as the default policy.
- One slice per session. When the slice's acceptance tests pass, STOP: commit, write the report, and wait. Do not start the next slice.
- Report format at the end: what was built · acceptance test results (pass/fail each, with output) · every dependency added + its license · anything that deviates from SPEC.md and why · what the owner needs to do next, if anything. Write the report to docs/SLICE0-REPORT.md in the repo AND print it as your final message.

OWNER'S DESIGN LAW (decided Nov 10, 2026): COMBINE THE BEST OF THEM — TolkienAI synthesizes the best patterns of three systems into this lean Python build:
- From Hermes: the brain/gateway/session shape documented in docs/PROTOCOL.md.
- From OpenClaw: the node model — per-device pairing, per-capability consent, fail-closed sandboxing (see docs/BEST-OF-HERMES-OPENCLAW.md).
- From MausBot: the pairing UX, chief/delegation model, and approvals UX (tap-to-approve).
Apply these at the architecture level in Slice 0's skeleton (module boundaries, config shape, session handling) where they belong; do not gold-plate beyond the slice.

TASK — Build Slice 0 from SPEC.md: the skeleton everything else hangs on.

Deliverables:
1. Repo + package layout at /home/errin/tolkienai: agent core, a `brains/` package with a Brain interface (send message → streamed reply + usage), config loader, secrets loader (reading /home/errin/.tolkienai/secrets.env), structured log file. The repo already contains docs/ and logs/ — preserve them. Copy of the spec is at SPEC.md in the repo root.
2. TWO brain implementations behind that interface:
   a. Gemini free API (HTTPS, key from secrets.env — the key IS present, so this brain must actually answer).
   b. ChatGPT subscription via the Codex OAuth route. Investigate the clean supported path on this machine FIRST (the Hermes source on this box implements it — read how; the official Muse as a subprocess with its own on-machine login is the other candidate). Implement the cleanest one. If NEITHER is clean, build the interface + a stub and put the decision in your report — do not hack around an auth wall, and never ask the owner to paste a token into chat.
3. A systemd user service `tolkienai.service`: starts at boot, Restart=on-failure, logs to the repo's log dir.
4. A minimal local test chat: a CLI entry point (`tolkienai test-chat`) the owner can run on the server to talk to either brain, switchable by a flag.
5. THE TOKEN COUNTER, from line one: every brain call records input/output/total tokens per turn and per session, stored in a plain JSON file the owner can open, printed after every test-chat reply. Estimated cost field exists and is $0.00 for these two brains.

Acceptance tests (run them, show output in the report):
- Service survives `systemctl --user restart tolkienai` and comes back healthy.
- Test chat: Gemini answers "What is 2+2?"
- Test chat: ChatGPT-sub brain answers the same (or the auth decision is escalated per above).
- Token counter increments correctly across two turns and a service restart (session totals persist).
Commit + report per the master format.
