"""The watcher's eyes: direct checks on a builder run, no narration trusted.

Pure helpers used by driver.py: is the process alive, what do the logs end
with, which model did Claude Code really use, how did the run end, and was it a
usage-limit stop (a resume candidate, not a failure).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

LIMIT_WORDS = re.compile(r"usage limit|5-hour|hit your [\w\- ]{0,20}limit|limit reached|usage_limit_reached", re.I)
RESETS = re.compile(r"\bresets?\b[^\n\"\\]{0,80}", re.I)


def process_info(pid: int | None) -> tuple[str, str] | None:
    """(start tick, state letter) of a process, or None if it does not exist."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as handle:
            rest = handle.read().rsplit(b")", 1)[1].split()
        return rest[19].decode(), rest[0].decode()
    except (OSError, IndexError, TypeError, ValueError):
        return None


def is_alive(pid: int | None, start: str | None) -> bool:
    """Alive = the same process we started (not a recycled pid) and not a zombie."""
    try:
        os.waitpid(int(pid), os.WNOHANG)      # reap it if it was our own child
    except (ChildProcessError, OSError, TypeError, ValueError):
        pass
    info = process_info(pid)
    return bool(info and info[0] == start and info[1] != "Z")


def tail(path: str | Path, lines: int = 12, max_bytes: int = 8192) -> list[str]:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [line[:400] for line in text.splitlines()[-lines:]]


def read_text(path: str | Path, max_bytes: int = 4_000_000) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read(max_bytes).decode("utf-8", "replace")
    except OSError:
        return ""


def parse_result(out_text: str) -> dict | None:
    """Claude Code's `--output-format json` result object, or None."""
    try:
        data = json.loads(out_text)
    except ValueError:
        return None
    if isinstance(data, list):
        data = next((item for item in reversed(data) if isinstance(item, dict) and item.get("type") == "result"), None)
    return data if isinstance(data, dict) else None


def detect_limit(result: dict | None, out_text: str, err_text: str) -> tuple[bool, str | None]:
    """(is a usage-limit stop, the reset time quoted from the log).

    A run that Claude Code itself reports as finished without error is never a
    limit stop, whatever words its final message contains."""
    if result is not None:
        if not result.get("is_error"):
            return False, None
        haystack = f"{result.get('api_error') or ''}\n{result.get('result') or ''}\n{err_text}"
    else:
        haystack = f"{out_text}\n{err_text}"
    if not LIMIT_WORDS.search(haystack) and not (re.search(r"\blimit\b", haystack, re.I) and RESETS.search(haystack)):
        return False, None
    reset = RESETS.search(haystack)
    return True, reset.group(0).strip(" .·") if reset else None


def main_model(result: dict | None) -> str | None:
    """The model that did the work: the one with the most output tokens."""
    usage = (result or {}).get("modelUsage") or {}
    best = max(usage.items(), key=lambda item: int((item[1] or {}).get("outputTokens") or 0), default=None)
    return best[0] if best else None


def transcript_model(control_dir: str | Path, session_id: str) -> str | None:
    """The model named in the live session transcript's first real reply —
    lets the watcher check the model while the builder is still running."""
    projects = Path(control_dir) / "claude-home" / "projects"
    try:
        files = list(projects.glob(f"*/{session_id}.jsonl"))
    except OSError:
        return None
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"assistant"' not in line:
                        continue
                    try:
                        model = (json.loads(line).get("message") or {}).get("model")
                    except ValueError:
                        continue
                    if model and not model.startswith("<"):
                        return model
        except OSError:
            continue
    return None


_USAGE_KEYS = (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens"),
               ("cache_read_input_tokens", "cacheReadInputTokens"),
               ("cache_creation_input_tokens", "cacheCreationInputTokens"))


def transcript_usage(control_dir: str | Path, session_id: str) -> dict | None:
    """Tokens counted from the session transcript Claude Code writes as it goes,
    in the shape of its own `modelUsage` block. This is what a run that never
    wrote a result (stopped by the chief, crashed) is known to have spent.

    A reply is written as several lines that repeat one message id, so each id
    is counted once (its largest figures). Transcripts of helper agents started
    by the session are included. None if nothing usable is there."""
    projects = Path(control_dir) / "claude-home" / "projects"
    try:
        files = sorted(set(projects.glob(f"*/{session_id}.jsonl")) | set(projects.glob(f"*/{session_id}/**/*.jsonl")))
    except OSError:
        return None
    replies: dict[str, tuple[str, dict]] = {}
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle):
                    if '"usage"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue          # a half-written last line: the run was stopped mid-write
                    if not isinstance(record, dict) or record.get("type") != "assistant":
                        continue
                    message = record.get("message")
                    if not isinstance(message, dict):
                        continue
                    usage, model = message.get("usage"), message.get("model")
                    if not isinstance(usage, dict) or not model or str(model).startswith("<"):
                        continue
                    key = str(message.get("id") or f"{path}:{number}")
                    counts = replies.get(key, (model, {}))[1]
                    for theirs, _ in _USAGE_KEYS:
                        try:
                            counts[theirs] = max(int(counts.get(theirs) or 0), int(usage.get(theirs) or 0))
                        except (TypeError, ValueError):
                            pass
                    replies[key] = (str(model), counts)
        except OSError:
            continue
    totals: dict[str, dict] = {}
    for model, counts in replies.values():
        bucket = totals.setdefault(model, {ours: 0 for _, ours in _USAGE_KEYS})
        for theirs, ours in _USAGE_KEYS:
            bucket[ours] += counts.get(theirs, 0)
    return totals or None


def count_lines(path: str | Path) -> int:
    try:
        with open(path, "rb") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return 0
