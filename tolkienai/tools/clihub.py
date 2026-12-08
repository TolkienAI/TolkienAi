"""CLI-Hub registry discovery: a read-only catalog lookup, never an installer.

Classification is the only gate. ``policy/cli-hub-classification.json`` says which installed
harnesses may ever be named back to a bot, and only an entry whose ``reviewed_by`` is literally
``"sable"`` counts — a proposed entry waiting on her review is, in code, no different from no
entry at all. A harness that is not classified this way is never surfaced in a result and never
reachable through this module, no matter what the registry itself reports about it.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .. import paths
from .commands import CommandRunner, clean_text

# Pinned on this host the same way an allowlist exe is pinned: an absolute path, not something
# resolved off $PATH at call time.
CLI_HUB_EXE = "/home/errin/.local/bin/cli-hub"

_LABELS = ("read-only", "write-capable", "account-touching")


class CliHubUnavailable(Exception):
    """The registry could not be run or returned unusable output. There is no cached fallback:
    a failed read is reported as a failed read, never papered over with a stale list."""


def load_classification(path: Path | None = None) -> dict[str, str]:
    """name -> one of _LABELS, for harnesses Sable has actually reviewed. Anything else —
    a missing file, a malformed entry, a label with no ``reviewed_by: "sable"`` — contributes no
    entry, which downstream is treated exactly like "unclassified": refused, not surfaced."""
    path = path or paths.CLIHUB_CLASSIFICATION_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    labels: dict[str, str] = {}
    for entry in data.get("harnesses", []) if isinstance(data, dict) else []:
        if not isinstance(entry, dict):
            continue
        name, label, reviewer = entry.get("name"), entry.get("label"), entry.get("reviewed_by")
        if (isinstance(name, str) and label in _LABELS
                and isinstance(reviewer, str) and reviewer.strip().lower() == "sable"):
            labels[name] = label
    return labels


def _extra_search_dirs() -> list[str]:
    """Directories a harness can land in that the service's own $PATH does not cover: the
    user's pipx/uv install target, and (derived from wherever ``node`` actually lives) the
    npm global bin dir an `npm install -g` package lands in without a ~/.local/bin symlink."""
    dirs = [str(Path.home() / ".local" / "bin")]
    search_path = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
    node = shutil.which("node", path=search_path)
    if node:
        node_bin_dir = os.path.dirname(os.path.realpath(node))
        if node_bin_dir not in dirs:
            dirs.append(node_bin_dir)
    return dirs


def _is_installed(entry_point: str) -> bool:
    if shutil.which(entry_point):
        return True
    for directory in _extra_search_dirs():
        candidate = os.path.join(directory, entry_point)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return True
    return False


class CliHubSearcher:
    """Runs the pinned cli-hub binary through the same sandboxed, no-shell path run_command's
    allowlisted forms use (``CommandRunner.run_argv``): the query is one literal argv element,
    never shell text, never interpolated. Every result is filtered through the classification
    file before a name ever reaches the bot."""

    def __init__(self, runner: CommandRunner, classification_file: Path | None = None,
                 exe: str = CLI_HUB_EXE):
        self.runner = runner
        self.exe = exe
        self.classification_file = classification_file

    def search(self, query: str) -> dict:
        query = (query or "").strip()
        if not query:
            raise CliHubUnavailable("a search query is required")
        outcome = self.runner.run_argv(self.exe, ["cli-hub", "search", query, "--json"])
        if not outcome.ran:
            raise CliHubUnavailable(outcome.problem or "the cli-hub registry could not be run")
        if outcome.timed_out:
            raise CliHubUnavailable("the cli-hub registry timed out")
        if outcome.exit_code != 0:
            err = clean_text(outcome.stderr).strip()
            raise CliHubUnavailable(err or f"cli-hub exited {outcome.exit_code}")
        try:
            entries = json.loads(clean_text(outcome.stdout))
        except ValueError as exc:
            raise CliHubUnavailable(f"the registry returned unreadable output ({exc})") from exc
        labels = load_classification(self.classification_file)
        results = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            label = labels.get(name) if isinstance(name, str) else None
            if label is None:
                continue  # unclassified (or not yet Sable-reviewed): never surfaced
            entry_point = entry.get("entry_point") or name
            results.append({
                "name": name,
                "category": entry.get("category", ""),
                "runtime": entry.get("package_manager") or entry.get("_source") or "",
                "purpose": entry.get("description", ""),
                "installed": _is_installed(entry_point),
                "classification": label,
            })
        return {"query": query, "count": len(results), "results": results}
