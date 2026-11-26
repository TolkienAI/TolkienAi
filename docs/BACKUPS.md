# Daily backups

One file a day of everything the service keeps on this machine, and the way back.
Shipped **off**. This is separate from Backup & Transfer (`tolkienai backup`), which carries settings only.

## What is saved

| In the file | From | Notes |
| --- | --- | --- |
| `data/` | `~/.tolkienai` | Everything: config, secrets, vault, sign-ins and tokens, bots, conversations, state, audit log. |
| `workspace/` | the repo's `workspace/` | The file jail. |
| `code-plugins/` | `~/.local/share/tolkienai/code-plugins` | When present. |
| `extra/` | the shared Claude spend ledger, the systemd unit | When present. |

Left out: the downloaded Codex CLI (`tools/`), scratch, temp and empty lock files, Codex's own logs,
`snapshots/` and `checkpoints/` (copies the service made itself), the repo's `logs/` and `.build/`, links
(listed in the file's manifest; the unit file is followed if it is a link), and sign-ins other programs own (such
as `~/.claude`).

## Where it lands

`~/tolkienai-backups/tolkienai-YYYYMMDD.zip`, owner-only. **It holds your secrets, unencrypted** (the vault stays
encrypted inside it). Commands and plugins the agent runs cannot see that folder. `TOLKIENAI_BACKUP_DIR` moves it;
set it for the service and your terminal alike. It is on the same disk as the data, so it does not protect against
that disk failing.

## Switching it on

In `~/.tolkienai/config.json`, then restart the service:

    "daily_backup": {"enabled": true, "hour": 3, "keep": 14}

One backup a day from `hour`; a machine that was off then catches up when it starts. The newest `keep` files are
kept, plus the newest one that had no problems.

## By hand

    tolkienai daily-backup list
    tolkienai daily-backup run [--replace]
    tolkienai daily-backup verify 20261126

## Restoring

Look first, without touching anything. Unpack inside the backup folder, which the agent's commands cannot see,
and delete the copy afterwards (it holds your secrets):

    tolkienai daily-backup restore 20261126 --to ~/tolkienai-backups/look

Put it back:

    systemctl --user stop tolkienai          # and close any terminal chat
    tolkienai daily-backup restore 20261126 --apply          # shows the plan
    tolkienai daily-backup restore 20261126 --apply --yes
    systemctl --user start tolkienai

What was there is moved to `~/tolkienai-backups/before-restore-<time>/`, never deleted (and never pruned: remove it
yourself once you are satisfied).

A restore keeps the **current** audit log, pending approvals, build jobs, paired devices and spend ledger. On a
machine that has none, the audit log and ledger come from the backup; old approvals and build jobs are only saved
under `held-back/`; devices too, unless you add `--with-devices` (otherwise `tolkienai pair` again).

Everything else goes back to how it was: **anything revoked or switched off since that backup comes back**:
the Telegram and Discord owner pairing in `config.json` (those doors can have tools), webhooks, team members,
plugin switches and deleted keys (including a `secrets.env` you removed). Check those before starting the service.

Only restore a file you made: the check proves a backup is undamaged, not who made it.

Use the installed `tolkienai` command: the workspace restored is the one belonging to the code you run.
