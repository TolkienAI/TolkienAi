# CLI-Hub tool discovery — design (DRAFT, awaiting Sable's gate)

**Branch:** `feature/cli-hub-discovery` off main `d9579fb`, worktree `/home/errin/tolkienai-wt-clihub` on hermes.
**Phase:** design only. No implementation, no install, no allowlist edit until Sable PASSes this doc.

## Why this shape

TolkienAI's tool gate (`tolkienai/tools/__init__.py`) is one door: every ask goes to
`ToolGate.execute`, which audits, checks STRICT policy, asks the owner when policy says to, runs
through a leashed executor, audits the result. `run_command` only ever runs an exact allowlisted
form (`commands.py: Allowlist.match`) — token-for-token against `policy/allowlist.v1.json`, which
must hash-match the table in `docs/ALLOWLIST-APPROVED.md` — or it is sent to the `ApprovalQueue`
with a 10-minute deadline, fail-closed. `AuditLog` is append-only, hash-chained; nothing runs
unlogged.

CLI-Hub (`cli-hub list` / `cli-hub search <term>` / `cli-hub install <name>`, verified live on
hermes at 0.4.1, registry of 103 community harnesses — npm/pip/uv/go/script runtimes) is a second,
larger door onto the same machine if it is wired in carelessly: `cli-hub install` runs an
installer's own code with the agent's permissions (toolkit's own caution note). The design below
treats CLI-Hub purely as a **catalog the bot can read**, and makes every consequence of acting on
that catalog pass through the *existing* allowlist/approval/audit path — no second gate, no
bypass.

## 1. Discovery: what a bot sees

A new read-only tool, `cli_hub_search`, added to `SPECS` next to `web_search`:

```
ToolSpec("cli_hub_search", "Search the CLI-Hub registry of agent-ready CLI tool harnesses. "
         "Read-only: lists what exists and whether it is installed; installs nothing.",
         _obj({"query": {"type": "string", "description": "What kind of tool you're looking for."}}, ["query"]))
```

Implementation runs the pinned `cli-hub search <query>` / `cli-hub list` binary the same way
`network_tools` runs its fixed diagnostics today: through `CommandRunner`, sandboxed, output-capped,
no shell — but it is **not** added to the STRICT allowlist table, because it needs no approval: it
only reads a local registry file CLI-Hub already maintains, makes no install, touches no account.
It is its own `ToolSpec`, always-on, exactly like `web_search` is always-on while `web_fetch` of an
unlinked URL needs approval.

The bot sees per result: name, category, runtime tag (npm/pip/uv/go/script — the registry already
shows this, per the live `cli-hub search video` output), one-line purpose, and the `●` installed
marker. It never sees the harness's source code or install script through this tool — that's step 2.

## 2. Capability classification

Every harness in the registry gets one of three labels, assigned **by Sable, once, at review time**
— never by the requesting bot and never inferred automatically from the registry's own metadata
(the registry is an external, unaudited input: §6 of `ALLOWLIST-APPROVED.md`'s boundary — "unknown
forms default to approval required" — applies to unknown harnesses too):

| Label | Meaning | Example from hermes registry |
|---|---|---|
| `read-only` | Cannot mutate state outside its own output files; touches no network account | a local renderer run with fixed args (e.g. `blender --background`) |
| `write-capable` | Can change local state (files, OS config) but touches no remote account | `audacity` (sox-backed local edits) |
| `account-touching` | Holds or uses a credential, OAuth token, or API key against a remote service | `elevenlabs`, `zoom`, `feishu`, `generate-veo-video` |

The classification is recorded in a new file, `policy/cli-hub-classification.json`, in the same
shape discipline as `allowlist.v1.json` — one entry per harness, `{"name", "label", "reviewed_by":
"sable", "reviewed_at", "notes"}`. A harness with no entry is **unclassified**. Per Sable's gate on this design, this is
**code-enforced, not a documentation expectation**: the classification lookup has no silent
fallback value. An unclassified harness is refused the same way a doc/JSON hash mismatch refuses
the whole allowlist in `Allowlist._load` (`commands.py:171,213`) — `cli_hub_search` must not even
surface it in results, and any `run_command` path touching it is denied before the `ApprovalQueue`
is reached, so there is no route (search result, allowlist row, or approval prompt) where an
unclassified harness becomes visible or runnable. Classifying it is the only way to unblock it.

## 3. The install gate

`cli_hub_search` never installs anything. A bot that wants a harness *installed* must ask the
owner — there is no `cli_hub_install` tool at all in this phase. Concretely:

1. Bot calls `cli_hub_search`, finds a harness, and if it wants it installed, it says so in its
   reply; the owner decides whether to pursue it (same pattern as today's "I found X, want me to
   install it?" — no new mechanism needed, because install isn't a tool call yet).
2. If the owner says yes, **a human (Errin or whoever reviews) runs the actual `cli-hub install
   <name>` manually, outside the bot's tool gate**, the same way allowlist forms themselves are
   added today: by editing `ALLOWLIST-APPROVED.md` and `allowlist.v1.json` together and committing.
   This phase does not give any bot the ability to run `pip install`/`npm install`/`go install`
   itself, classified or not — that is a separate, later design decision (install-as-a-tool), not
   part of this one.
3. Once a harness is installed and classified, turning its CLI into something a bot can actually
   *call* is step 4 below — a second, separate gate, so install and allowlisting are two distinct
   human approvals, not one.

This keeps "discover" (free, read-only, always-on) and "acquire" (human-only, manual, outside the
gate) fully separate, so no discovery path can itself become an installer.

## 4. From installed harness to allowlisted tool form

Only `read-only`-classified, installed harnesses are eligible to become callable tool forms in
this phase. `write-capable` and `account-touching` harnesses are **not** turned into tool forms
under this design — that needs its own future gate (owner-approval-per-call, secrets handling,
etc.) and is explicitly out of scope here, per Muse's brief.

For an eligible harness:
- Errin (or Sable, under his standing grant) adds exact command-form rows to
  `docs/ALLOWLIST-APPROVED.md` — e.g. `| L15 | \`cli-hub run blender --background --python-expr
  "..."\` |` — **but only if the harness's own invocation needs no free-text argument**; a harness
  whose only useful calls take arbitrary strings (most of them) stays approval-required rather than
  getting a loose form, per the existing "exact tokens, no patterns" rule in `Allowlist.match`.
  Realistically this means most CLI-Hub harnesses end up as `run_command` requests that always hit
  the `ApprovalQueue` rather than new allowlist rows — the allowlist stays reserved for truly fixed,
  args-free diagnostics, consistent with the 28 existing entries.
- `policy/allowlist.v1.json` is regenerated to match, hash-checked against the doc (`Allowlist._load`
  already refuses to run anything if the two disagree).
- The resulting calls are logged by the same `AuditLog`, with the same WHAT-happened-not-output-text
  rule; no new audit path.

So in practice: CLI-Hub discovery mostly feeds the **existing** `run_command`-with-approval flow,
not the allowlist. The allowlist only grows for the rare harness with a genuinely fixed,
argument-free invocation.

## 5. Revocation

- **Classification revoke:** Sable (or Errin) flips a harness's entry in
  `policy/cli-hub-classification.json` to a more restrictive label, or deletes the entry. Takes
  effect on the next tool-gate load — no running approval is retroactively affected (consistent
  with `approvals.py`'s "abandoned if the turn is gone" rule; nothing is revoked mid-flight because
  nothing runs mid-flight without a fresh `ApprovalQueue` decision each time).
- **Allowlist revoke:** remove the row from `ALLOWLIST-APPROVED.md` and `allowlist.v1.json`
  together, same mechanism as today's allowlist maintenance. `Allowlist._load` fails closed
  (`self.problem` set, `self.forms = []`) if the two files ever disagree, so a half-finished edit
  can't leave a stale form reachable.
- **Hard revoke (uninstall):** manual, outside the gate, same as install — a human removes the
  harness from the machine. The classification file entry should be deleted in the same change so
  it doesn't linger as a dangling approval for a tool that no longer exists.

## 6. Offline / registry unreachable

`cli_hub_search` calls the real `cli-hub` binary; if the registry fetch fails (network down, Hub
API error), the tool returns the command's own error text through the same `clean_text` path other
`run_command` output uses, and the bot reports "the CLI-Hub registry isn't reachable right now" —
**no cached/offline fallback list, no silent empty-result-looks-like-success.** This matches the
"a permission error or unsupported option is a logged result, not permission to repair" rule in
`ALLOWLIST-APPROVED.md` §required-execution-guardrails: a failed read is reported, not papered over
with stale data a bot might otherwise mistake for current.

## Questions resolved at Sable's gate

1. **No extra approval for search itself.** `cli_hub_search` follows the existing `web_search`
   precedent (`tools/__init__.py:71`): an always-on `ToolSpec` that skips `ask_first` by default
   but still gets unconditional `audit.write("tool_call"...)`/`"tool_result"` coverage
   (`tools/__init__.py:181,209`), plus the existing per-bot "ask every time" lever. No new
   approval mechanism needed.
2. **No hash-chained tamper-evidence required for the classification file.** It never authorizes
   execution by itself (§4 still requires a separate allowlist row or approval), so a plain
   reviewed/signed JSON is sufficient.
3. **Settled: unclassified is code-enforced, not policy-only** (see §2 above) — the gate refuses to
   surface or act on an unclassified harness in code, matching the fail-closed posture
   `Allowlist._load` already holds itself to on a doc/JSON mismatch.

Implementation-time reminder carried from the gate: when `cli_hub_search` shells out to
`cli-hub search <query>`, the query goes in as a literal argv element through `CommandRunner` — no
shell, no string interpolation — same discipline `SHELL_METACHARACTERS` enforces elsewhere.
