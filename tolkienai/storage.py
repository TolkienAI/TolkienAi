"""Small helpers for plain JSON files the owner can open: locked, atomic writes."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterator

from . import hostos


class StorageError(Exception):
    pass


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """Cross-process lock, so the service and a chat never clobber each other."""
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as handle:
        with hostos.file_lock(handle):
            yield


def read_json(path: Path, default: Any) -> Any:
    """Missing file -> default. Unreadable or corrupt file -> error, never 'empty'."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise StorageError(f"{path} is corrupt and was left untouched: {exc}") from None


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        if hostos.IS_WINDOWS:
            hostos.restrict_to_owner(tmp, directory=False)     # before any content is written
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if not hostos.IS_WINDOWS:                              # (on Windows the ACL was set before any write)
            os.chmod(tmp, 0o600)
        hostos.replace_file(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
