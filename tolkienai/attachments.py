"""Attachments on a chat/task message (item #55): small files kept beside the session, never in a shared
pool. "Accepted" here means validated and stored; only a text-type attachment's content actually reaches
the brain in this build -- an image or document is stored and listed for the turn, but no vision brain is
wired to see image bytes yet (see the report: that needs a change to every brain adapter's request
shape, not just this layer).

Client contract (POST /api/v1/chat, POST /api/v1/bots/<id>/tasks):
    "attachments": [{"name": str, "mime_type": str, "size_bytes": int, "data_base64": str}, ...]
`size_bytes` must match the decoded length exactly (defence against a lying client, not an optimisation).
"""

from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024           # per attachment
MAX_COUNT = 10                         # per message
TEXT_CONTEXT_MAX = 50_000              # bytes of a text attachment actually read into the turn
_NAME = re.compile(r"^[^/\\\x00]{1,200}$")
IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
TEXT_MIMES = {"text/plain", "text/markdown", "text/csv", "application/json"}
DOC_MIMES = {"application/pdf", "application/msword",
             "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
ALLOWED_MIMES = IMAGE_MIMES | TEXT_MIMES | DOC_MIMES


class AttachmentError(Exception):
    pass


def _check(att: object) -> tuple[str, str, bytes]:
    if not isinstance(att, dict):
        raise AttachmentError("Each attachment is an object: name, mime_type, size_bytes, data_base64.")
    name, mime, size, data = att.get("name"), att.get("mime_type"), att.get("size_bytes"), att.get("data_base64")
    if not isinstance(name, str) or not _NAME.match(name):
        raise AttachmentError("An attachment needs a plain `name` (no slashes), at most 200 characters.")
    if not isinstance(mime, str) or mime not in ALLOWED_MIMES:
        raise AttachmentError(f"{name!r}: not an accepted type ({mime!r}). Accepted: images (png/jpeg/webp/gif), "
                              "plain text/markdown/csv/json, pdf and Word documents. Executables are refused.")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise AttachmentError(f"{name!r}: `size_bytes` must be a non-negative whole number.")
    if size > MAX_BYTES:
        raise AttachmentError(f"{name!r} is {size:,} bytes; the cap is {MAX_BYTES:,} bytes (10 MB) per attachment.")
    if not isinstance(data, str) or not data:
        raise AttachmentError(f"{name!r}: `data_base64` must be a base64 string.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError(f"{name!r}: `data_base64` is not valid base64.") from None
    if len(raw) != size:
        raise AttachmentError(f"{name!r}: `size_bytes` ({size}) does not match the decoded data "
                              f"({len(raw)} bytes).")
    if len(raw) > MAX_BYTES:
        raise AttachmentError(f"{name!r} is {len(raw):,} bytes; the cap is {MAX_BYTES:,} bytes (10 MB).")
    return name, mime, raw


def validate(attachments: object) -> list[tuple[str, str, bytes]]:
    """All-or-nothing: raises AttachmentError on the first thing wrong, never stores part of a bad batch."""
    if attachments is None:
        return []
    if not isinstance(attachments, list):
        raise AttachmentError("`attachments` must be a list.")
    if len(attachments) > MAX_COUNT:
        raise AttachmentError(f"At most {MAX_COUNT} attachments per message.")
    return [_check(a) for a in attachments]


def store(session_dir: Path, session_id: str, turn_id: str, checked: list[tuple[str, str, bytes]]) -> list[dict]:
    """Writes each attachment's bytes beside the session file. Returns metadata only (name/mime/size) for
    the response and the audit log -- content is never logged, never echoed back."""
    if not checked:
        return []
    folder = Path(session_dir) / f"{session_id}.attachments" / turn_id
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for name, mime, raw in checked:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:200] or "file"
        (folder / safe).write_bytes(raw)
        out.append({"name": name, "mime_type": mime, "size_bytes": len(raw)})
    return out


def text_context(checked: list[tuple[str, str, bytes]]) -> str:
    """What a text-type attachment adds to the turn's own message, bounded and decoded best-effort."""
    parts = []
    for name, mime, raw in checked:
        if mime not in TEXT_MIMES:
            continue
        text = raw[:TEXT_CONTEXT_MAX].decode("utf-8", errors="replace")
        note = "" if len(raw) <= TEXT_CONTEXT_MAX else f"\n... (truncated at {TEXT_CONTEXT_MAX:,} bytes)"
        parts.append(f"\n\n--- Attached file {name!r} ---\n{text}{note}")
    return "".join(parts)


def unsupported_note(checked: list[tuple[str, str, bytes]]) -> str:
    """Plain-language note for anything attached that this build cannot act on directly (never silent)."""
    images = [n for n, m, _ in checked if m in IMAGE_MIMES]
    docs = [n for n, m, _ in checked if m in DOC_MIMES]
    bits = []
    if images:
        bits.append(f"{', '.join(images)} stored, but not shown to the brain -- no vision brain is wired "
                    "to attachments in this build.")
    if docs:
        bits.append(f"{', '.join(docs)} stored for this turn; a bot with the files ability can open it, "
                    "otherwise it is not read automatically.")
    return " ".join(bits)
