# Standing rules for every TolkienAI build

*Owner: Errin Tolkien ("Dreamed by Tolkien · Coded by Muse & Claude"). The builder-driver adds this file, unchanged, to every builder prompt. The plan (SPEC.md) outranks any prompt.*

- Python 3, systemd USER service, tailnet-only. No port is ever exposed to the open internet.
- $0 budget: no paid APIs, no new subscriptions, no purchases, ever. The builder is the owner's existing Claude subscription, driven through Anthropic's own Claude Code CLI on the server — that is the only Claude route in this project. Never call the Anthropic API directly with a key, and never ask the owner to paste a token.
- License discipline: dependencies must be MIT / BSD / Apache-2.0. If a dependency is copyleft, unclear, or missing a license, STOP on that dependency and flag it in the report instead of adding it. All code you write is original — never copy code from MausBot or the Hermes desktop app.
- Secrets never pass through chat and never get committed. Secrets live at `~/.tolkienai/secrets.env` (mode 600) on the server. A builder run and its staging copy never receive secrets and cannot read `~/.tolkienai`, `~/.ssh`, `~/.gnupg` or `~/.hermes`. Never print a secret value in logs or reports.
- Non-negotiables: the live token counter for ALL brains and the abliterated-brain warning system exist since Slice 0 — keep them working. Builder usage is recorded separately and never mixed into the brain counter.
- Behaviour rails: never confidently invent an identification for an input that can't be read clearly; the agent's system prompt names its job narrowly and pivots off-scope asks back to its job.
- One slice per build. When the slice's acceptance tests pass, STOP and write the report. Do not start another slice.
- Owner's design law (Nov 10, 2026): COMBINE THE BEST OF THEM — Hermes (brain / gateway / session shape), OpenClaw (per-device pairing, per-capability consent, fail-closed sandboxing), MausBot (pairing, chief / delegation model, tap-to-approve approvals). The chief commissions a builder, the builder works in its own space, and the chief verifies and presents — the chief never takes the builder's word for it.
