# Slice 1 merge report — Telegram door live

Merged Sat Nov 14, 2026, ~23:54 PST. Branch `slice1-telegram` (aa54c94)
into `main` as merge commit 010d09c.

## What was merged

Slice 1: the Telegram door — long-polling inside the service, one-time-code
pairing to a single owner id, /brain, /usage, /new, /help, streamed + split
replies, and approval cards with ✅/❌ for every pending request from any
door. Also `tolkienai telegram [unpair]` and the command-runner exit-wait
fix in tools/commands.py.

## Conflicts

Five, all additive (each side added an independent block at the same spot).
Both sides kept in full, nothing dropped:

- config.default.json: kept both top-level "telegram" and "crew" blocks.
- tolkienai/config.py: kept both validators (telegram.owner_id; crew
  max_tasks_running + private crew door).
- tolkienai/service.py: docstring names both the Telegram door and the crew
  loop. serve() auto-merged: one `stop` event (created before
  start_telegram), crew loop keeps its own crew_stop.
- tolkienai/usage.py: kept slice1's format_bucket and main's _minus /
  bot_buckets.
- tolkienai/__init__.py: both sides already said 0.5.0; comment now names
  both slices.

Auto-merged overlaps reviewed: agent.py and approvals.py (slice1 side is
docstring/comments only), cli.py (telegram subcommand + crew routing and
per-bot usage; _bucket now aliases format_bucket, same output), README.

## Verification

- Full test suite on merged main: **336 tests, all pass**
  (`python3 -m unittest discover -s tests`, 39.9s).
- Scratch Slice 1 test service killed and /tmp/tolkienai-slice1 removed
  before the restart — verified gone, no second poller.

## Service restart

Live service restarted 23:54:25 PST, pid 625707, v0.5.0. Log confirms:

- `service_started`, brains gemini + chatgpt ready, secrets loaded
  (GEMINI_API_KEY, TELEGRAM_BOT_TOKEN).
- `telegram_started`, bot tolkienaibot, mode long-polling, **paired: false**.

The Telegram door is live on the production service.

## Still needs the owner

1. **Re-pair on Telegram.** The pair code is one-time and lasts 10 minutes,
   so it is generated on demand: run `tolkienai pair` on hermes when ready,
   then send the code to @tolkienaibot. (Scratch pairing does not carry
   over.)
2. **Live test** after re-pairing: /brain chatgpt, /usage, then approval
   deny (❌) and approve (✅) on `touch hello.txt`.

## Notes

- The merge run (Opus, Pro) was stopped partway when the owner switched
  the job to Max; the merge, tests, restart, and this report were verified
  and completed after the stop. Nothing was lost.
- No remote exists; nothing pushed. The clients repo was not touched. The
  credit line is unchanged (separate job, runs after this merge).
