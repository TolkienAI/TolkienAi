# Templates slice — service half — report

Branch: `slice-templates` (service repo, local only, branched from `main` at ba7c505). Clients repo untouched.
Live `tolkienai` service not restarted or touched.

## What was built
- `tolkienai/crew/templates.py` — the format, checker, store, loader, GitHub/folder importer and exporter.
  JSON files, one per template; kinds `bot` and `team`. Format is documented at the top of that file and in
  `docs/API-CONTRACT.md` §10.11.
- Five endpoints in `tolkienai/web/app.py` (routes, 405s, audit events `template_loaded`, `templates_imported`):
  `GET /api/v1/templates`, `GET …/{id}`, `POST …/{id}/load`, `POST …/import`, `GET …/{id}/export`.
  Reads need `chat`; load/import need `approvals` (same as creating a bot).
- Starter files in `templates/`: bots **Roam** (travel planner), **Cram** (study buddy), **Sprout** (plant care log);
  teams **App Workshop** (Blueprint / Forge / Lens, 3 playbooks) and **Money Desk** (Ledger / Tally / Nudge,
  4 playbooks). Our own names and copy; a test checks none of MausBot's names appear.
- `tests/test_templates.py` — 40 tests.

## Tests
Full service suite: **421 tests, all OK** (381 before + 40 new). All tests run in throwaway folders.

## Spec vs. TEMPLATES-API-ASSUMED.md
Wire shapes follow the clients' file everywhere. The spec and the file did not conflict on shapes; the file
adds the `?from=bot` / `?from=team` export convention, which is implemented as the file describes
(`/templates/{bot id}/export?from=bot`, `/templates/team/export?from=team`). Extra fields the clients ignore
are added: `warnings`, `playbooks` (created skill names), `skipped`, `repo` on import; `tools`, `model`, `skills`,
`routines` per member in the detail. The load answer carries both `bots` (full cards) and `created` (ids).

## Decisions I made myself
- **Playbooks** had no store in the crew backend. They load as the chief's skills named `play-<title>`, so the
  chief reads one when a message is about it (existing skill matching). Steps name bots as `@id`. Export reads
  them back from those skills.
- **Routines always load paused**, whatever the file says — a template never starts a schedule unasked.
- **All or nothing**: names are checked first; a taken name (or no room) → 409 and nothing is made; a failure
  mid-load removes what was just made.
- **No YAML**: the service has no YAML reader (stdlib only). `.yaml`/`.yml` files in an import are skipped with a
  message rather than failing the whole import. Loadable format is JSON.
- **Unknown `model`** falls back to the default brain with a warning, instead of refusing.
- **Imported ids** never replace a starter or earlier import (`roam` → `roam-2`).
- **Export** carries the bot's soul, tools, permissions, access, skills and routines; never memory, logs, picture
  or history. The chief cannot be exported as a bot.
- **No connectors are claimed** in any starter (`connectors: []`) — the service has none to point at.
- Starter bots' tools: Roam `web` (asks first), Sprout `files` (asks before writing), Forge `files`+`commands`
  (asks first); the finance bots never touch an account — they work from what the owner gives them.
- A team load sets each bot's `group` to the team's name.

## Not done / notes
- `?from=team` export names the team "My crew" (id `my-crew`); there is no field for a name in the request.
- Live service needs a restart (by Errin) to serve these routes; not done per the guardrails.
