"""Error classes for the Claude legs (CLI + API) and the router.

Both legs draw from the same monthly credit pool, so the router must know WHY
a leg failed before it decides whether the other leg is worth trying. Every
failure is classified into one of these classes; the classes live here so the
legs and the router can never drift apart.

* auth           — the CLI is not signed in (or the sign-in was rejected).
* pool_exhausted — the monthly credit pool is out (or the error says so).
* transient      — a rate limit with a retry-after, an overload, a network
                   error, a timeout. Worth retrying after a back-off.
* cli_broken     — the CLI binary is missing, crashed, or hung.
* api_key_bad    — the API key was rejected (401/403).
* unknown        — anything else. The router does not fall back on it and
                   does not penalise the leg for it (a turn that is simply
                   too big for the per-run cap lands here).
"""

from __future__ import annotations

AUTH = "auth"
POOL_EXHAUSTED = "pool_exhausted"
TRANSIENT = "transient"
CLI_BROKEN = "cli_broken"
API_KEY_BAD = "api_key_bad"
UNKNOWN = "unknown"

_POOL_WORDS = ("credit", "billing", "spend limit", "spend_limit", "spend-limit",
               "balance is too low", "insufficient credit", "payment required",
               "over the limit", "quota exceeded", "out of credits")
_AUTH_WORDS = ("log in", "log-in", "login", "sign in", "sign-in", "signed in",
               "not signed", "authentication", "unauthorized", "unauthenticated")


def _contains(text: str, words: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(w in low for w in words)


def classify_cli_text(text: str, subtype: str = "") -> str:
    """Classify a `claude -p` failure from its result text and result subtype."""
    if subtype == "error_max_budget_usd":
        # The turn was too big for the per-run cap, not a leg problem: no
        # fallback, no cooldown. The owner retries with a shorter turn.
        return UNKNOWN
    if subtype == "error_max_turns":
        return UNKNOWN
    if _contains(text, _AUTH_WORDS) or "401" in text:
        return AUTH
    if _contains(text, _POOL_WORDS):
        return POOL_EXHAUSTED
    if _contains(text, ("timed out", "timeout", "timedout", "rate limit", "rate_limit", "overloaded",
                        "529", "503", "502", "500")):
        return TRANSIENT
    if _contains(text, ("could not start", "no such file", "not found", "exited with code",
                        "crashed", "killed", "broken pipe")):
        return CLI_BROKEN
    return UNKNOWN


def classify_api_error(status: int | None, body_text: str, retry_after: str | None) -> str:
    """Classify an Anthropic Messages API failure from its HTTP status, the
    error body, and whether the response carried a retry-after header."""
    text = body_text or ""
    if status in (401, 403) or _contains(text, _AUTH_WORDS):
        return API_KEY_BAD
    if status == 402 or _contains(text, _POOL_WORDS):
        return POOL_EXHAUSTED
    if status == 429:
        # A rate limit that says when to retry is transient. One that does
        # not is treated as pool-out (the spec's rule); the router checks
        # the shared ledger before believing it and tries the other leg once.
        return TRANSIENT if retry_after else POOL_EXHAUSTED
    if status in (500, 502, 503, 529):
        return TRANSIENT
    return UNKNOWN


def classify_transport_error(exc: BaseException) -> str:
    """A failure before any HTTP response arrived (DNS, connect, timeout):
    transient — the network, not the account."""
    return TRANSIENT
