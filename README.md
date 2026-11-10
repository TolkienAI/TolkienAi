# TolkienAI

A lean personal agent. Dreamed by Tolkien · Coded by Muse. The plan is `SPEC.md`.

**Slice 0 (this build):** the service runs, two brains sit behind one interface, and the token counter is on.

## Everyday commands (on the server)

| Command | What it does |
|---|---|
| `tolkienai test-chat` | Chat from the terminal. `--brain gemini` or `--brain chatgpt`; inside the chat, `/brain <name>` switches. |
| `tolkienai test-chat -b gemini -m "What is 2+2?"` | One question, one answer, then the token counter. |
| `tolkienai brains` | Is each brain ready, and if not, what to do. |
| `tolkienai login chatgpt` | One-time "Sign in with ChatGPT" (runs OpenAI's own Codex CLI sign-in). |
| `tolkienai usage` | The token counter. `tolkienai usage-reset` is the manual reset. |
| `tolkienai status` | Is the service healthy. |
| `systemctl --user restart tolkienai` | Restart the service. |

## Where things live

| What | Where |
|---|---|
| Code | this repo (`tolkienai/`) |
| Default settings | `config.default.json` (your overrides go in `~/.tolkienai/config.json`) |
| Secrets | `~/.tolkienai/secrets.env` (mode 600; never in the repo) |
| Token counter | `~/.tolkienai/state/usage.json` (plain JSON, open it any time) |
| Conversations | `~/.tolkienai/state/sessions/` |
| ChatGPT sign-in | `~/.tolkienai/codex-home/` (owned by the Codex CLI; TolkienAI never reads the tokens) |
| Logs | `logs/tolkienai.log` (one JSON line per event; no message text, no secrets) |

## Layout

    tolkienai/agent.py      the core: every door calls Agent.turn()
    tolkienai/brains/       Brain interface + gemini + chatgpt (Codex CLI)
    tolkienai/usage.py      the token counter
    tolkienai/safety.py     abliterated-brain warning gate + STRICT command policy
    tolkienai/sessions.py   durable conversations
    tolkienai/service.py    the systemd service (loopback health/status only)
    tolkienai/cli.py        the `tolkienai` command
    systemd/                the user service unit
    tests/                  python3 -m unittest discover -s tests

No third-party Python packages: standard library only. See `docs/ATTRIBUTION.md`.
