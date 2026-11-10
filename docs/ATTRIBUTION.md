# Attribution and provenance

All code in this repository is original to TolkienAI.

**Read for understanding, nothing copied:**

- Hermes Agent (Nous Research, MIT license), the copy installed on the server. Read to understand its
  gateway/session shape and how its Codex sign-in works; summarised in `docs/PROTOCOL.md` and
  `docs/BEST-OF-HERMES-OPENCLAW.md`. TolkienAI does not use Hermes's sign-in route, its credentials, or its code.

**Used as a separate program, not bundled in this repo:**

- OpenAI Codex CLI (`@openai/codex`, Apache-2.0), installed in `~/.tolkienai/tools/codex`. TolkienAI runs it as a
  subprocess for the ChatGPT-subscription brain. It is not vendored, modified or redistributed here.

**Python dependencies:** none beyond the Python standard library (PSF license).

Nothing was taken from MausBot / OpenMausBot, OpenClaw, Grok Bot, or the Hermes desktop app.
