"""The local PII filter: what leaves the home before any message reaches a cloud model.

Runs before every brain call that is not already local-only (Ollama still gets scanned, for consistency, even
though nothing it sees leaves the machine) and before a private (Q&A-only) turn too -- private mode is about
not storing the exchange, not about what is safe to hand to a cloud provider. The owner's own stored words are
never touched; only what the brain is sent is.

Two tiers, both redact-and-tell rather than block-the-turn, so an ordinary message with no personal data in it
is never slowed down or re-worded:

  never send     passwords, API keys and other secrets (the existing `Secrets.redact`), and any canary token
                 the owner planted (`CanaryStore`) -- a canary is blocked exactly like a secret.
  redact (MVP)   Social Security numbers, credit card numbers (Luhn-checked, so an ordinary long number is left
                 alone), phone numbers, email addresses, street addresses, and dates of birth (a date is only
                 treated as a DOB near a birth-related word -- otherwise every date in a message would vanish).

A separate `find_canary_leak` scans a model's reply, a tool result, or anything else headed back to the owner
(or into a log) for a canary token that should never have appeared there -- that is the leak the canary exists
to catch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

# 13-19 digits, optionally grouped by spaces or dashes (how a person actually types a card number).
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

_PHONE = re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)")

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_STREET_SUFFIX = (r"Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Place|Pl|Way|"
                  r"Terrace|Ter|Circle|Cir|Parkway|Pkwy|Highway|Hwy|Square|Sq|Trail|Trl")
_ADDRESS = re.compile(r"\b\d{1,6}\s+(?:[A-Za-z0-9.'-]+\s+){1,4}(?:" + _STREET_SUFFIX + r")\b\.?", re.I)

_DATE = re.compile(
    r"\b(?:0?[1-9]|1[0-2])[/-](?:0?[1-9]|[12]\d|3[01])[/-](?:19|20)\d{2}\b|"              # 1/2/1990, 01-02-1990
    r"\b(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b|"                       # 1990-01-02 (ISO)
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+"
    r"\d{1,2},?\s+(?:19|20)\d{2}\b", re.I)                                                 # January 2, 1990
_BIRTH_CONTEXT = re.compile(r"\b(?:born|birth(?:day)?s?|dob|d\.o\.b\.?)\b", re.I)
_DOB_WINDOW = 40  # characters of context before a date that make it a date of birth, not just any date


def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _redact_cards(text: str) -> tuple[str, int]:
    count = 0

    def repl(m: re.Match) -> str:
        nonlocal count
        digits = re.sub(r"[ -]", "", m.group(0))
        if len(digits) < 13 or len(digits) > 19 or not _luhn_ok(digits):
            return m.group(0)
        count += 1
        return "[REDACTED]"
    return _CARD.sub(repl, text), count


def _redact_dob(text: str) -> tuple[str, int]:
    count = 0
    out, shift = [], 0
    pos = 0
    for m in _DATE.finditer(text):
        start, end = m.start(), m.end()
        before = text[max(0, start - _DOB_WINDOW):start]
        out.append(text[pos:start])
        if _BIRTH_CONTEXT.search(before):
            out.append("[REDACTED]")
            count += 1
        else:
            out.append(m.group(0))
        pos = end
    out.append(text[pos:])
    return "".join(out), count


@dataclass
class PIIResult:
    text: str                                  # what the brain should be sent
    removed: list[str] = field(default_factory=list)   # plain-words labels, one per category that fired
    canary_hit: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.removed)


def note_for(removed: list[str]) -> str:
    """'I removed a phone number and an email address before sending this to the cloud model.' Empty when
    nothing was found."""
    uniq = list(dict.fromkeys(removed))
    if not uniq:
        return ""
    what = uniq[0] if len(uniq) == 1 else ", ".join(uniq[:-1]) + " and " + uniq[-1]
    return f"I removed {what} before sending this to the cloud model."


def scan_and_redact(text: str, *, secrets=None, canaries=None) -> PIIResult:
    """Everything the brief calls for, in order: secrets and canaries first (never sent, whatever else is in
    the message), then the regex categories. `secrets` is a `Secrets` instance (its own `.redact`); `canaries`
    is a `CanaryStore`. Either may be omitted (tests exercise the regex side alone)."""
    if not text:
        return PIIResult(text)
    out = text
    removed: list[str] = []

    if secrets is not None:
        redacted = secrets.redact(out)
        if redacted != out:
            removed.append("a password, API key or secret")
            out = redacted

    canary_hit = False
    if canaries is not None:
        hits = canaries.find(out)
        if hits:
            canary_hit = True
            for token in hits:
                out = out.replace(token, "[REDACTED]")
            removed.append("a canary token")

    out, n = _SSN.subn("[REDACTED]", out)
    if n:
        removed.append("a Social Security number")

    out, n = _redact_cards(out)
    if n:
        removed.append("a credit card number")

    out, n = _PHONE.subn("[REDACTED]", out)
    if n:
        removed.append("a phone number")

    out, n = _EMAIL.subn("[REDACTED]", out)
    if n:
        removed.append("an email address")

    out, n = _ADDRESS.subn("[REDACTED]", out)
    if n:
        removed.append("a street address")

    out, n = _redact_dob(out)
    if n:
        removed.append("a date of birth")

    return PIIResult(out, removed, canary_hit)


def find_canary_leak(text: str, canaries) -> list[str]:
    """Which planted canary tokens appear in `text` (a model reply, a tool result, a log line) -- never empty
    by design unless something leaked."""
    if not text or canaries is None:
        return []
    return canaries.find(text)
