"""The audit log: one JSON object per line, append-only.

Every tool call, approval request, decision and result lands here — the web
face renders it in Slice 3. Rules:
* Appended, never rewritten, rotated or pruned by this program.
* Each record carries the hash of the one before it, so an edited or removed
  line shows up in `tolkienai audit --verify`.
* It records WHAT happened (exact action, decision, exit status, byte counts,
  a checksum of the output) — not the output text itself, and never a secret.
* If a record cannot be written, the caller must not act: nothing runs unlogged.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from . import hostos, paths
from .storage import locked

VERSION = 1
_GENESIS = "0" * 64
_HASH_TAIL = re.compile(r',"hash":"([0-9a-f]{64})"\}$')
_MAX_FIELD = 4000


class AuditError(Exception):
    pass


def _utc() -> str:
    now = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now % 1 * 1000):03d}Z"


def _clip(value: Any) -> Any:
    """Keep records bounded: long strings are cut and marked, not dropped silently."""
    if isinstance(value, str) and len(value) > _MAX_FIELD:
        return value[:_MAX_FIELD] + f"…[cut, {len(value)} chars in all]"
    if isinstance(value, dict):
        return {str(k): _clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v) for v in value]
    return value


class AuditLog:
    def __init__(self, path: Path | None = None, redact: Callable[[str], str] | None = None):
        self.path = Path(path) if path else paths.audit_file()
        self._redact = redact or (lambda s: s)

    def _last(self) -> tuple[int, str]:
        """(seq, hash) of the last record; (0, genesis) for a new log."""
        try:
            with open(self.path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                end = handle.tell()
                if end == 0:
                    return 0, _GENESIS
                block = b""
                pos = end
                while pos > 0 and block.count(b"\n") < 2:
                    step = min(65536, pos)
                    pos -= step
                    handle.seek(pos)
                    block = handle.read(step) + block
        except FileNotFoundError:
            return 0, _GENESIS
        lines = [ln for ln in block.split(b"\n") if ln.strip()]
        try:
            last = json.loads(lines[-1])
            return int(last["seq"]), str(last["hash"])
        except (ValueError, KeyError, IndexError, TypeError):
            raise AuditError(f"{self.path} ends in a damaged record; refusing to append after it") from None

    def write(self, event: str, **fields: Any) -> dict:
        """Append one record. Raises AuditError if it could not be written."""
        try:
            paths.ensure_private_dir(self.path.parent)
            with locked(self.path):
                seq, prev = self._last()
                record = {"v": VERSION, "seq": seq + 1, "ts": _utc(), "event": event}
                record.update(_clip({k: v for k, v in fields.items() if v is not None}))
                record["prev"] = prev
                body = self._redact(json.dumps(record, ensure_ascii=False, default=str))
                digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
                line = body[:-1] + f',"hash":"{digest}"}}\n'
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | hostos.O_CLOEXEC | hostos.O_BINARY,
                             0o600)
                try:
                    os.write(fd, line.encode("utf-8"))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                record["hash"] = digest
                return record
        except AuditError:
            raise
        except (OSError, TypeError, ValueError) as exc:
            raise AuditError(f"audit log could not be written ({exc.__class__.__name__}: {exc})") from None

    def records(self) -> list[dict]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        out = []
        for line in text.splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append({"event": "DAMAGED_LINE"})
        return out

    def tail(self, count: int = 20) -> list[dict]:
        return self.records()[-count:]

    def verify(self) -> tuple[bool, str]:
        """Check the hash chain end to end."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return True, "no audit log yet"
        prev, seq = _GENESIS, 0
        for number, line in enumerate(text.splitlines(), 1):
            match = _HASH_TAIL.search(line)
            if not match:
                return False, f"line {number}: not a complete record"
            body = line[:match.start()] + "}"
            if hashlib.sha256(body.encode("utf-8")).hexdigest() != match.group(1):
                return False, f"line {number}: contents do not match the record's checksum (edited)"
            try:
                record = json.loads(line)
            except ValueError:
                return False, f"line {number}: not valid JSON"
            if record.get("prev") != prev or record.get("seq") != seq + 1:
                return False, f"line {number}: chain broken (a record before it was removed or changed)"
            prev, seq = match.group(1), seq + 1
        return True, f"{seq} record(s), chain intact"
