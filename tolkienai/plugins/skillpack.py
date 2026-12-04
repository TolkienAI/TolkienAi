"""Skill-pack import: a Cline / Claude Code pack (SKILL.md + scripts/ + references/) from GitHub
into the owner's skill library. A reader of the open folder format; no code from either app.

The marketplace spec was not available when this was written, so everything it would define — the
manifest's name and fields, the permission categories, the license default, the review steps — is
an assumption, and all of it is in this module.

    ~/.tolkienai/skills/<name>/SKILL.md        as the source wrote it
    ~/.tolkienai/skills/<name>/…               the pack's other files: scripts/, references/, …
    ~/.tolkienai/skills/<name>/tolkienai.json  license, permissions, scan, file hashes, review

Rules:
  * Nothing in a pack is ever run. Installing copies SKILL.md into a bot, as for any library skill.
  * The permission list describes the skill. It grants nothing: a bot's tools do not change.
  * A permission the source does not state is left unanswered for the owner. Nothing fills it in:
    not a default, and not what the scan noticed. Install is refused until every one is answered.
  * The security scan is the first review step, on import. It is a pattern check, not proof that a
    pack is safe. The Sable sign-off is manual: this code only ever records it as "pending".
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Callable

from .. import hostos, paths
from ..crew.settings import (_SEGMENT, PROMPT_BUDGET, SKILL_MAX, SettingsError, file_name, https_get,
                             parse_repo, parse_skill)
from ..storage import StorageError, read_json, write_json
from .base import PluginError

MANIFEST = "tolkienai.json"
DEFAULT_LICENSE = "MIT"
MAX_FILES = 150
MAX_FILE = 1_048_576
MAX_PACK = 5_242_880

PERMISSIONS = {
    "files_read": "Read files on your computer",
    "files_write": "Create, change or delete files on your computer",
    "commands": "Run commands or programs on your computer",
    "network": "Connect to the internet",
    "secrets": "Use your passwords, API keys or sign-ins",
}
# A tool the source lists in `allowed-tools` -> the permission it states. A tool not listed says nothing.
_TOOLS = {"read": "files_read", "glob": "files_read", "grep": "files_read", "ls": "files_read",
          "write": "files_write", "edit": "files_write", "multiedit": "files_write", "notebookedit": "files_write",
          "bash": "commands", "webfetch": "network", "websearch": "network"}

# (severity, what the owner is told, pattern). "block" stops the install; "warn" is shown with the list.
_CHECKS = [
    ("block", "hidden text-direction or invisible tag characters",
     re.compile("[‪-‮⁦-⁩\U000e0000-\U000e007f]")),
    ("block", "a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*\n[A-Za-z0-9+/=]{40,}")),
    ("warn", "downloads something and runs it straight away",
     re.compile(r"\b(curl|wget|iwr|irm)\b[^\n|]*\|\s*(sudo\s+)?(ba|z)?(sh|iex)\b", re.I)),
    ("warn", "deletes folders without asking", re.compile(r"\brm\s+-[a-z]*(rf|fr)[a-z]*\b|shutil\.rmtree", re.I)),
    ("warn", "asks for administrator rights", re.compile(r"\bsudo\s+\S")),
    ("warn", "runs other programs",
     re.compile(r"\bsubprocess\.|os\.system\(|child_process|\beval\s*\(|\bexec\s*\(")),
    ("warn", "connects to the internet",
     re.compile(r"\b(curl|wget)\s+[^\n]*https?://|\brequests\.(get|post|put|delete)|urllib\.request|\bfetch\(")),
    ("warn", "reads keys, tokens or passwords",
     re.compile(r"(os\.environ|process\.env|\$\{?)[^\n]{0,40}(TOKEN|SECRET|PASSWORD|API_?KEY)")),
    ("warn", "tells the assistant to ignore its rules",
     re.compile(r"\b(ignore|disregard|forget)\b[^\n]{0,30}\b(previous|prior|above|system)\b[^\n]{0,20}"
                r"\b(instructions|rules|prompt)\b", re.I)),
]


def scan(files: dict[str, bytes]) -> dict:
    """The automated security scan. `files` is path -> bytes. One finding per check per file."""
    findings = []
    for path in sorted(files):
        try:
            text = files[path].decode("utf-8-sig")
        except UnicodeDecodeError:
            findings.append({"severity": "warn", "file": path, "line": 0, "what": "not readable text, so not checked"})
            continue
        for severity, what, pattern in _CHECKS:
            found = pattern.search(text)
            if found:
                findings.append({"severity": severity, "file": path, "line": text.count("\n", 0, found.start()) + 1,
                                 "what": what})
    return {"result": "blocked" if any(f["severity"] == "block" for f in findings)
            else "warnings" if findings else "clean",
            "files_checked": len(files), "findings": findings}


def front_matter(text: str) -> dict[str, str]:
    """Top-level `key: value` pairs. Lists and indented blocks are joined into one string."""
    lines = text.lstrip("﻿").replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, list[str]] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        found = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if found:
            key = found.group(1).lower()
            value = found.group(2).strip()
            out[key] = [] if value in ("", ">", "|", ">-", "|-") else [value]
        elif key and line.strip():
            out[key].append(line.strip())
    return {k: " ".join(v).strip().strip("\"'").strip() for k, v in out.items()}


def _allowed_tools(value: str) -> list[str]:
    """`Bash(git:*), Read` or `[Read, Write]` or a YAML list -> the entries as written."""
    value = value.strip().strip("[]")
    return [t.strip().strip("\"'") for t in re.findall(r"(?:[^,\s(\-][^,\s(]*)(?:\([^)]*\))?", value)]


def permissions_from(meta: dict[str, str]) -> tuple[dict, list[str]]:
    """Only what the source states. -> (the permission table, stated tools this list has no words for)."""
    table = {key: {"answer": None, "from": None, "stated": []} for key in PERMISSIONS}
    unknown = []
    for tool in _allowed_tools(meta.get("allowed-tools", "")):
        key = _TOOLS.get(tool.split("(")[0].strip().lower())
        if key is None:
            unknown.append(tool)
            continue
        table[key].update(answer=True, **{"from": "source"})
        table[key]["stated"].append(tool)
    return table, unknown


def _license_name(text: str) -> str | None:
    head = " ".join(text[:600].split()).lower()
    if "apache license" in head and "version 2.0" in head:
        return "Apache-2.0"
    if head.startswith("mit license") or "permission is hereby granted, free of charge" in head:
        return "MIT"
    return None


def license_from(meta: dict[str, str], pack_files: dict[str, bytes], repo_license: tuple[str, bytes] | None) -> dict:
    """Front matter, else the pack's own license file, else the repository's, else MIT (free skills)."""
    if meta.get("license"):
        return {"id": meta["license"][:200], "from": "SKILL.md front matter"}
    own = next(((p, d) for p, d in sorted(pack_files.items())
                if "/" not in p and p.lower().startswith(("license", "licence", "copying"))), None)
    for found, where in ((own, "the pack's"), (repo_license, "the repository's")):
        if found:
            name = _license_name(found[1].decode("utf-8", errors="replace"))
            return {"id": name or f"See {found[0]} (not a license this service recognises)",
                    "from": f"{where} {found[0]}"}
    return {"id": DEFAULT_LICENSE, "from": "default for free skills: the source states none"}


def permission_rows(manifest: dict) -> list[dict]:
    rows = []
    for key, words in PERMISSIONS.items():
        entry = manifest["permissions"].get(key) or {}
        answer = entry.get("answer")
        rows.append({"id": key, "text": words,
                     "answer": "yes" if answer is True else "no" if answer is False else "not stated",
                     "from": entry.get("from"), "stated": entry.get("stated") or []})
    return rows


def unanswered(manifest: dict) -> list[str]:
    return [r["id"] for r in permission_rows(manifest) if r["answer"] == "not stated"]


def permission_words(manifest: dict) -> str:
    return "; ".join(f"{r['text']}: {r['answer']}" for r in permission_rows(manifest))


def digest(manifest: dict) -> str:
    """Names exactly what the owner was shown: files, license, permissions, scan."""
    shown = {k: manifest.get(k) for k in ("files", "license", "permissions", "other_tools", "scan")}
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def read_pack_manifest(folder: Path) -> dict | None:
    """None for a skill that was not imported. A damaged manifest is refused, never treated as absent."""
    path = folder / MANIFEST
    if not path.exists() and not path.is_symlink():
        return None
    try:
        data = None if hostos.is_link(path) else read_json(path, None)
    except (StorageError, OSError, ValueError):
        data = None
    if not (isinstance(data, dict) and isinstance(data.get("files"), dict) and isinstance(data.get("scan"), dict)
            and isinstance(data.get("license"), dict) and isinstance(data.get("permissions"), dict)):
        raise PluginError(f"{folder.name}: {MANIFEST} is damaged. Import the pack again.", "conflict")
    return data


def verify_files(folder: Path, manifest: dict) -> str:
    """The pack on disk is the pack that was scanned. -> the SKILL.md text that was checked."""
    have = {}
    for path in folder.rglob("*"):
        rel = path.relative_to(folder).as_posix()
        if hostos.is_link(path):
            raise PluginError(f"{folder.name}: {rel} is a link. Import the pack again.", "conflict")
        if path.is_file() and rel != MANIFEST:
            have[rel] = path.read_bytes()
    if {p: hashlib.sha256(d).hexdigest() for p, d in have.items()} != manifest["files"] or "SKILL.md" not in have:
        raise PluginError(f"{folder.name}: its files changed since the security scan. Import the pack again.",
                          "conflict")
    return have["SKILL.md"].decode("utf-8-sig")


class PackImporter:
    def __init__(self, fetch: Callable[[str], bytes | None] | None = None):
        self.fetch = fetch or (lambda url: https_get(url, max_bytes=8 * MAX_FILE))

    def _json(self, url: str) -> dict:
        raw = self.fetch(url)
        if raw is None:
            raise PluginError("GitHub has no such public repository, branch or folder.", "not_found")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            raise PluginError("GitHub sent an answer this service cannot read; nothing was imported.", "conflict")
        return data

    def download(self, spec: object) -> dict:
        """One pack: every file under the folder that holds SKILL.md, all at one commit."""
        owner, repo, ref, path = parse_repo(spec)
        api = f"https://api.github.com/repos/{owner}/{repo}"
        commit = str(self._json(f"{api}/commits/{urllib.parse.quote(ref or 'HEAD', safe='')}").get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise PluginError("GitHub did not name a commit; nothing was imported.", "conflict")
        tree = self._json(f"{api}/git/trees/{commit}?recursive=1")
        if tree.get("truncated"):
            raise PluginError("That repository is too large to list; nothing was imported.")
        blobs = {e["path"]: e for e in tree.get("tree", []) if e.get("type") == "blob"}
        prefix = path + "/" if path else ""
        if prefix + "SKILL.md" not in blobs:
            near = sorted(p[:-len("/SKILL.md")] for p in blobs
                          if p.startswith(prefix) and p.endswith("/SKILL.md"))[:10]
            raise PluginError("There is no SKILL.md there." + (f" Name one pack: {', '.join(near)}" if near else ""),
                              "not_found")
        wanted = {p[len(prefix):]: e for p, e in blobs.items() if p.startswith(prefix)}
        if len(wanted) > MAX_FILES or sum(int(e.get("size") or 0) for e in wanted.values()) > MAX_PACK \
                or any(int(e.get("size") or 0) > MAX_FILE for e in wanted.values()):
            raise PluginError(f"That pack is too large (at most {MAX_FILES} files, {MAX_FILE:,} bytes each, "
                              f"{MAX_PACK:,} in all); nothing was imported.")

        def get(full: str) -> bytes:
            data = self.fetch(f"https://raw.githubusercontent.com/{owner}/{repo}/{commit}/{urllib.parse.quote(full)}")
            if data is None or len(data) > MAX_FILE:
                raise PluginError(f"{full} could not be fetched; nothing was imported.", "conflict")
            return data

        files = {}
        for rel, entry in sorted(wanted.items()):
            parts = rel.split("/")
            if entry.get("mode") == "120000":
                raise PluginError(f"{rel} is a link; a pack with links is not imported.")
            if not all(_SEGMENT.match(p) and p not in (".", "..") and not p.endswith((".", " ")) for p in parts) \
                    or rel.lower() == MANIFEST:
                raise PluginError(f"The file name {rel[:80]!r} cannot be used; nothing was imported.")
            files[rel] = get(prefix + rel)
        top = next((p for p in sorted(blobs) if "/" not in p and p.lower().startswith(("license", "licence", "copying"))
                    and blobs[p].get("mode") != "120000"), None)
        return {"files": files, "repo_license": (top, get(top)) if top and path else None,
                "source": f"github:{owner}/{repo}" + (f"/{path}" if path else ""), "commit": commit,
                "fallback_name": path.rsplit("/", 1)[-1] if path else repo}


def add_to_library(library: Path, pack: dict) -> tuple[str, dict, list[str]]:
    """Scan, map and write one downloaded pack into the owner's library. -> (name, manifest, notes)."""
    files = dict(pack["files"])
    raw = files.get("SKILL.md", b"")
    if len(raw) > SKILL_MAX:
        raise PluginError(f"SKILL.md is too large to be a skill ({len(raw):,} bytes; at most {SKILL_MAX:,}).")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise PluginError("SKILL.md is not UTF-8 text; nothing was imported.") from None
    scanned = scan(files)                                   # first review step, before anything is mapped
    meta = front_matter(text)
    title, description = parse_skill(text)
    try:
        name = file_name(file_name(title or pack["fallback_name"], "skill name").replace(".", "-"), "skill name")
    except SettingsError as exc:
        raise PluginError(str(exc)) from None
    if name in ("import", "index"):
        name += "-skill"
    table, unknown = permissions_from(meta)
    manifest = {"version": 1, "source": pack["source"], "commit": pack["commit"],
                "imported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "license": license_from(meta, files, pack.get("repo_license")),
                "permissions": table, "other_tools": unknown, "scan": scanned,
                "review": {"sable": "pending"}}
    notes = []
    if not description:
        notes.append("The pack has no description, so only its name can call it up.")
    if len(text.strip()) > PROMPT_BUDGET:
        notes.append(f"Its instructions are {len(text.strip()):,} characters and a turn takes at most "
                     f"{PROMPT_BUDGET:,}: it can be installed but its text will never join a conversation.")
    if any(p.startswith("scripts/") for p in files):
        notes.append("Its scripts are kept in your library. TolkienAI does not run them, and a bot gets only "
                     "the SKILL.md text.")
    if any(p.startswith("references/") for p in files):
        notes.append("Its reference files are kept in your library; a bot gets only the SKILL.md text.")
    if unknown:
        notes.append(f"The source also lists tools with no plain-words permission here: {', '.join(unknown)}")
    repo_license = pack.get("repo_license")
    if repo_license and "LICENSE.source" not in files and "repository's" in manifest["license"]["from"]:
        files["LICENSE.source"] = repo_license[1]          # the license travels with the files it covers
    manifest["files"] = {p: hashlib.sha256(d).hexdigest() for p, d in files.items()}

    paths.ensure_private_dir(library)
    target = library / name
    if target.exists() or target.is_symlink():
        old = None if hostos.is_link(target) else read_pack_manifest(target)
        if old is None or old.get("source") != pack["source"]:
            raise PluginError(f"Your library already has a skill called {name!r} from somewhere else. "
                              "Move it away first.", "conflict")
    # Staged beside the library, never inside it, so a half-written pack is never listed.
    staging = Path(tempfile.mkdtemp(prefix=".skill-import-", dir=library.parent))
    try:
        for rel, data in files.items():
            out = staging / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)                           # no execute bit: nothing here is run
        write_json(staging / MANIFEST, manifest)
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return name, manifest, notes


def answer_permissions(folder: Path, answers: object) -> dict:
    """The owner fills in what the source did not state. What it did state cannot be changed."""
    manifest = read_pack_manifest(folder)
    if manifest is None:
        raise PluginError("That skill was not imported, so it has no permission list to fill in.")
    if not isinstance(answers, dict) or not answers or \
            not all(k in PERMISSIONS and isinstance(v, bool) for k, v in answers.items()):
        raise PluginError(f"Send {{\"answers\": {{\"<permission>\": true or false}}}}. Permissions: "
                          f"{', '.join(PERMISSIONS)}.")
    for key, value in answers.items():
        entry = manifest["permissions"].setdefault(key, {"answer": None, "from": None, "stated": []})
        if entry.get("from") == "source":
            raise PluginError(f"The source states {PERMISSIONS[key]!r}; that cannot be changed.", "conflict")
        entry.update(answer=value, **{"from": "owner"})
    write_json(folder / MANIFEST, manifest)
    return manifest
