"""Build jobs: the chief's bookkeeping.

One plain JSON file per commissioned build in ~/.tolkienai/state/builds/, next
to the token counter. Builder usage goes to its own file, builder-usage.json:
it is Claude-subscription window spend and is never added to the brain counter.
"""

from __future__ import annotations

import contextlib
import fcntl
import re
import time
from pathlib import Path
from typing import Iterator

from .. import paths
from ..storage import locked, read_json, write_json

QUEUED, RUNNING, PASSED, FAILED, LIMIT, BLOCKED = "queued", "running", "passed", "failed", "limit", "blocked"
AWAITING, MERGED, DENIED, EXPIRED = "awaiting-approval", "merged", "denied", "expired"
ROLLED_BACK, MERGE_FAILED = "merged-with-rollback", "merge-failed"
_ID = re.compile(r"^build-\d{8}-[a-z0-9][a-z0-9.-]{0,40}$")


class JobError(Exception):
    pass


def iso(epoch: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch if epoch is not None else time.time()))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-.")[:32] or "build"


def report_name(slice_name: str) -> str:
    """slice-3 -> docs/SLICE3-REPORT.md (the Slice 0 / Slice 2 naming); anything
    else keeps its words: proving-run -> docs/PROVING-RUN-REPORT.md."""
    match = re.fullmatch(r"slice[-_ ]?([a-z0-9]+)", slice_name.strip(), re.I)
    stem = f"SLICE{match.group(1).upper()}" if match else slug(slice_name).upper().replace(".", "-")
    return f"docs/{stem}-REPORT.md"


def new_job(job_id: str, **fields) -> dict:
    job = {
        "id": job_id, "slice": "", "prompt_path": "", "staging_dir": "", "control_dir": "",
        "base_commit": "", "status": QUEUED, "status_detail": "", "merge": None,
        "pid": None, "pid_start": None, "started_at": None, "finished_at": None,
        "log_path": "", "err_path": "", "report_path": "", "command": "",
        "model": None, "model_usage": None, "diff_stat": None, "tests": None,
        "created_at": iso(),
    }
    job.update(fields)
    return job


class JobStore:
    def __init__(self, directory: Path | None = None):
        self.dir = Path(directory) if directory else paths.builds_dir()

    def _file(self, job_id: str) -> Path:
        if not _ID.match(job_id):
            raise JobError(f"{job_id!r} is not a build id (they look like build-20261111-slice3)")
        return self.dir / f"{job_id}.json"

    def new_id(self, slice_name: str, now: float | None = None) -> str:
        base = f"build-{time.strftime('%Y%m%d', time.localtime(now))}-{slug(slice_name)}"
        candidate, n = base, 1
        while self._file(candidate).exists():
            n += 1
            candidate = f"{base}-{n}"
        return candidate

    def save(self, job: dict) -> None:
        paths.ensure_private_dir(self.dir)
        write_json(self._file(job["id"]), job)

    def load(self, job_id: str) -> dict:
        job = read_json(self._file(job_id), None)
        if job is None:
            raise JobError(f"No build job with id {job_id!r}.")
        return job

    def all(self) -> list[dict]:
        if not self.dir.is_dir():
            return []
        jobs = [read_json(path, None) for path in self.dir.glob("build-*.json")]
        return sorted((j for j in jobs if j), key=lambda j: (j.get("created_at") or "", j["id"]))

    @contextlib.contextmanager
    def job_lock(self, job_id: str) -> Iterator[bool]:
        """One process works on a job at a time. Yields False if another one
        already is (the caller then only reads the stored record)."""
        paths.ensure_private_dir(self.dir)
        with open(self.dir / f"{job_id}.lock", "w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


# -- builder usage accounting ----------------------------------------------

def _zero() -> dict:
    return {"runs": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0, "duration_ms": 0}


def summarise_model_usage(model_usage: dict | None) -> dict:
    """Claude Code's `modelUsage` block -> plain token counts per model and in total."""
    models, total = {}, {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                         "cache_creation_input_tokens": 0}
    for name, raw in (model_usage or {}).items():
        if not isinstance(raw, dict):
            continue
        one = {"input_tokens": int(raw.get("inputTokens") or 0),
               "output_tokens": int(raw.get("outputTokens") or 0),
               "cache_read_input_tokens": int(raw.get("cacheReadInputTokens") or 0),
               "cache_creation_input_tokens": int(raw.get("cacheCreationInputTokens") or 0)}
        models[name] = one
        for key, value in one.items():
            total[key] += value
    return {**total, "models": models}


class BuilderUsage:
    """Plain JSON the owner can open. A job is recorded once, however often it is re-read."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.builder_usage_file()

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": 1,
                    "note": ("TolkienAI builder usage (Claude Code on the owner's Claude subscription). "
                             "Separate from the brain token counter in usage.json. Builder runs share the "
                             "subscription's 5-hour window with the owner's own Claude Code sessions."),
                    "total": _zero(), "runs": []}
        return data

    def record(self, job: dict) -> None:
        usage = job.get("model_usage") or {}
        with locked(self.path):
            data = self._load()
            if any(run["job_id"] == job["id"] for run in data["runs"]):
                return
            run = {"job_id": job["id"], "slice": job.get("slice"), "model": job.get("model"),
                   "started_at": job.get("started_at"), "finished_at": job.get("finished_at"),
                   "duration_ms": int(job.get("duration_ms") or 0), "num_turns": job.get("num_turns"),
                   "terminal_reason": job.get("terminal_reason"), "status": job.get("status"),
                   "usage_known": bool(usage.get("models")),
                   # "result" = Claude Code's own final count; "transcript" = counted by the chief from
                   # the session transcript because the run never wrote a result (a floor, not a total).
                   "usage_source": job.get("usage_source") if usage.get("models") else None,
                   "input_tokens": int(usage.get("input_tokens") or 0),
                   "output_tokens": int(usage.get("output_tokens") or 0),
                   "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
                   "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens") or 0),
                   "models": usage.get("models") or {}}
            data["runs"].append(run)
            total = data["total"]
            total["runs"] += 1
            for key in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                        "cache_creation_input_tokens", "duration_ms"):
                total[key] += run[key]
            write_json(self.path, data)

    def snapshot(self) -> dict:
        with locked(self.path):
            return self._load()
