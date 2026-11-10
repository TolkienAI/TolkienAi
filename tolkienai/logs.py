"""Structured log: one JSON object per line in logs/tolkienai.log.

Records what happened (events, counts, timings) — never message text and
never secret values.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import time
from typing import Callable

from . import paths

_STD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def __init__(self, redact: Callable[[str], str] | None = None):
        super().__init__()
        self._redact = redact or (lambda s: s)

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created))
            + f".{int(record.msecs):03d}" + time.strftime("%z", time.localtime(record.created)),
            "level": record.levelname,
            "component": record.name,
            "event": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STD_ATTRS and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return self._redact(json.dumps(entry, ensure_ascii=False, default=str))


def setup_logging(redact: Callable[[str], str] | None = None, level: int = logging.INFO) -> logging.Logger:
    paths.LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("tolkienai")
    root.setLevel(level)
    root.propagate = False
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.handlers.RotatingFileHandler(
        paths.LOG_FILE, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(JsonFormatter(redact))
    root.addHandler(handler)
    return root


def get(component: str) -> logging.Logger:
    return logging.getLogger(f"tolkienai.{component}")
