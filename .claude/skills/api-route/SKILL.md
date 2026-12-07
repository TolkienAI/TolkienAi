---
name: api-route
description: "Use when adding or changing an HTTP endpoint in tolkienai/web/app.py, so the contract doc, error shape, and the standard denial tests all stay consistent."
---

# API route checklist

## Contract doc

Update `docs/API-CONTRACT.md` for the route. Mark the line `(added)` for a new
endpoint/field or `(differs)` where the server's behavior diverges from the clients'
original document (`tolkienai-clients/docs/API-CONTRACT.md`). Section 9 lists every
`(added)`/`(differs)` line in one place — add the entry there too.

## Error shape

Every non-2xx response is `{"ok": false, "error": "<human text>", "code": "<machine_code>"}`.
Reuse one of the existing codes (`unauthorized` 401, `forbidden` 403, `not_found` 404,
`conflict` 409, `rate_limited` 429, `bad_request` 400/405/413, `brain_blocked` 503,
`brain_error` 502, `internal_error` 500) rather than inventing a new one. A new failure
mode needs sign-off before it gets its own code.

## Required denial tests

Any new endpoint needs tests for all three standard denials, matching the existing
pattern in `tests/test_api.py`:

1. **No token** — omit `Authorization` entirely (for routes that require one) → 401 `unauthorized`.
2. **Missing capability** — a paired device/token without the needed capability → 403 `forbidden`.
3. **Non-tailnet caller** — a peer address outside the tailnet → 403 `forbidden`.

For the non-tailnet case, use an address in `100.64.0.0/10` (or `fd7a:115c:a1e0::/48`)
when the test needs to look like a *real* tailnet peer, since that's the range the
service actually binds to and accepts (`docs/API-CONTRACT.md` Transport section).
`203.0.113.x` (TEST-NET-3) is fine to use as a deliberate *stranger* address precisely
because it is guaranteed non-tailnet — that's correct, not a bug. The Dec 4 failures
came from the opposite mistake: tests that needed a believable tailnet peer and used
`203.0.113.x` for it, which the real tailnet check correctly rejects. Checked on
2026-12-06: none of `tests/test_api.py`, `tests/test_pair_qr.py`, or `tests/test_dispatch.py`
currently make that mistake — their `203.0.113.x` uses are either a deliberate stranger
(`test_api.py`), a plain URL-format sample with no tailnet check involved
(`qr.check_address` in `test_pair_qr.py`), or flavor text in mock log/output strings
(`test_dispatch.py`). Re-check this when adding new tests with that address.
