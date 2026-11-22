"""Code plugins from Git (owner decision, Nov 17 2026: ALLOW).

The owner can install a plugin that carries code from a Git URL. That is the
one way code from outside reaches TolkienAI, so it is narrow on purpose:

What a Git code plugin can do
  It can add TOOLS for the chief, nothing else: no API routes, no slash
  commands, no background loop, no imports into the service. Each tool is a
  script in the plugin's repo (`["python3", "tools/x.py"]` or `["sh", "x.sh"]`).

How its code runs — the same ToolGate as everything else
  The service NEVER imports or runs the plugin's code by itself. A tool runs
  only when the brain asks for it, and then through `ToolGate.execute`:
    1. the ask is written to the audit log (nothing runs unlogged);
    2. the owner's tool switches, the bot's tool list (a crew bot can never be
       given a plugin tool) and the argument check apply;
    3. it is refused if command execution is switched off in the policy;
    4. the files are hashed and compared with the ones pinned at install —
       a plugin whose files changed is refused until it is reinstalled;
    5. the owner is asked, EVERY time, with the plugin, its pinned commit, the
       exact program line and ALL the arguments shown, plus their sha256
       (arguments too long to show whole are refused; a "no" or no answer runs
       nothing);
    6. the code is copied into a fresh private folder, the copy is hashed and
       checked against the pins again, and the tool runs from that copy, once,
       in the command sandbox (`tools/sandbox_exec.py`): no network at all,
       the owner's data folder, ~/.ssh, ~/.gnupg and ~/.hermes hidden, the
       workspace as its folder, 30-second limit; the copy is deleted after;
    7. the result is written to the audit log and handed back marked as
       untrusted data.
  What the sandbox does NOT do (the same for an approved command — that is why
  every run asks):
    * it is not a filesystem jail: an approved run can read and write whatever
      this user can outside the hidden folders (other sign-ins such as
      ~/.config/gh or ~/.git-credentials, and the service's own source);
    * it has no PID namespace: a process that detaches itself (setsid +
      double fork) can outlive the 30-second limit.
  Hardening the sandbox for both is a follow-up (it is shared with commands).

How it gets installed — owner only, explicit confirm
  * `tolkienai plugin install-git URL [--ref REF]` on the service machine (the
    terminal is the owner) shows everything — commit, every file with its
    sha256, every tool and its program line — and installs only when the owner
    types the plugin's id; or
  * `POST /api/v1/plugins/git/preview` then `POST /api/v1/plugins/git/install`
    with `"confirm": true` and the previewed commit (the `approvals`
    capability: the owner's paired devices). The install clones again and is
    refused if the commit is not the one previewed.
  * https URLs only, no credentials in the URL; git runs with no system or
    user config (no credential helpers, hooks, filters or LFS), https as the
    only protocol, depth 1, no submodules, a time limit. Symlinks, special
    files, more than 300 files or 5 MB are refused. `.git` is dropped; the
    commit is recorded.
  * An installed plugin starts SWITCHED OFF. Install, enable and remove are
    audit-logged (`code_plugin_installed`, `plugin_enabled`,
    `code_plugin_removed`).

Where things are
  ~/.tolkienai/code-plugins.json      what is installed: url, commit, file hashes (owner data)
  ~/.local/share/tolkienai/code-plugins/<id>/   the code (outside the owner's data folder,
                                      because the sandbox hides that folder from every command);
                                      TOLKIENAI_CODE_PLUGINS overrides it.

A plugin.json for a Git code plugin:

    {"id": "weather-tools", "name": "Weather tools", "version": "1.0.0", "kind": "code",
     "summary": "...", "author": "...",
     "tools": [{"name": "forecast", "description": "...",
                "parameters": {"city": "The city name"}, "required": ["city"],
                "run": ["python3", "tools/forecast.py"]}]}

A tool gets its arguments as one JSON object in its last command-line
argument and answers on stdout.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Callable

from .. import hostos, logs, paths
from ..storage import locked, read_json, write_json
from .base import CATEGORIES, ID, Plugin, PluginError, Status

log = logs.get("plugins")

MAX_FILES = 300
MAX_BYTES = 5 * 1024 * 1024
MAX_TOOLS = 16
MAX_PARAMS = 12
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
PARAM_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
INTERPRETERS = ("python3", "sh")
CLONE_TIMEOUT_S = 120
ARGS_MAX = 2_000                   # characters of JSON arguments: all of them are shown to the owner
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
RECORD_NAME = "code-plugins.json"


def code_dir() -> Path:
    """Where installed plugin code lives: outside the owner's data folder, which the sandbox hides."""
    override = os.environ.get("TOLKIENAI_CODE_PLUGINS")
    return Path(override) if override else Path.home() / ".local" / "share" / "tolkienai" / "code-plugins"


def tool_name(plugin_id: str, tool: str) -> str:
    """The name the brain sees: unique, and never one of the built-in tools."""
    return f"{plugin_id}__{tool}"


# -- checks -----------------------------------------------------------------------------
def check_git_url(url: object) -> str:
    if not isinstance(url, str) or not url.strip():
        raise PluginError("Give the plugin's Git address: `url` (https://…).")
    url = url.strip()
    if len(url) > 300 or any(c.isspace() or ord(c) < 32 for c in url):
        raise PluginError("That is not a usable Git address.")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise PluginError("Only https:// Git addresses are accepted (no ssh, git://, file or http).")
    if not parts.hostname or parts.username or parts.password or "@" in parts.netloc:
        raise PluginError("The address must name a host and carry no user name or password.")
    if parts.query or parts.fragment:
        raise PluginError("The address must not have a ?query or #fragment.")
    return url


def check_ref(ref: object) -> str | None:
    if ref in (None, ""):
        return None
    if not isinstance(ref, str) or not REF.match(ref) or ".." in ref or ref.endswith((".lock", "/")):
        raise PluginError("`ref` must be a branch or tag name.")
    return ref


def read_code_manifest(folder: Path, taken: set[str]) -> dict:
    """A Git code plugin's plugin.json, checked. Raises PluginError with the reason."""
    path = folder / "plugin.json"
    if hostos.is_link(path) or not path.is_file():
        raise PluginError("The repository has no plugin.json at its top.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"plugin.json is not readable JSON ({exc.__class__.__name__}).") from None
    if not isinstance(data, dict):
        raise PluginError("plugin.json must be a JSON object.")
    _no_unsafe_text(data, "plugin.json")
    pid = str(data.get("id") or "")
    if not ID.match(pid):
        raise PluginError("plugin.json `id` must be lower-case letters, digits and dashes (at most 32).")
    if pid in taken:
        raise PluginError(f"There is already a plugin called {pid!r}. Remove it first to replace it.", "conflict")
    if data.get("kind") != "code":
        raise PluginError('plugin.json must say "kind": "code" (a data-only plugin goes in ~/.tolkienai/plugins/).')
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        raise PluginError("plugin.json `name` is required.")
    for key in ("module", "entry", "main", "routes", "commands", "loop", "hooks"):
        if key in data:
            raise PluginError(f"plugin.json `{key}`: a Git code plugin can only add tools.")
    for key in ("version", "summary", "description", "author"):
        if key in data and not isinstance(data[key], str):
            raise PluginError(f"plugin.json `{key}` must be text.")
    category = data.get("category") or "tools"
    if category not in CATEGORIES:
        raise PluginError(f"plugin.json `category` must be one of {', '.join(CATEGORIES)}.")
    tools = data.get("tools")
    if not isinstance(tools, list) or not tools or len(tools) > MAX_TOOLS:
        raise PluginError(f"plugin.json `tools` must list 1 to {MAX_TOOLS} tools.")
    clean_tools, seen = [], set()
    for t in tools:
        if not isinstance(t, dict):
            raise PluginError("Each tool must be an object.")
        name = str(t.get("name") or "")
        if not TOOL_NAME.match(name) or name in seen:
            raise PluginError(f"Tool name {name!r}: lower-case letters, digits, _ (at most 24), each once.")
        seen.add(name)
        desc = t.get("description")
        if not isinstance(desc, str) or not desc.strip():
            raise PluginError(f"Tool {name}: `description` is required.")
        params = t.get("parameters") or {}
        if not isinstance(params, dict) or len(params) > MAX_PARAMS:
            raise PluginError(f"Tool {name}: `parameters` maps up to {MAX_PARAMS} names to a description.")
        for p, words in params.items():
            if not PARAM_NAME.match(str(p)) or p == "reason" or not isinstance(words, str):
                raise PluginError(f"Tool {name}: parameter {p!r} needs a plain name (not `reason`) and a description.")
        required = t.get("required") or []
        if not isinstance(required, list) or any(r not in params for r in required):
            raise PluginError(f"Tool {name}: `required` may only name its parameters.")
        run = t.get("run")
        if (not isinstance(run, list) or len(run) != 2 or run[0] not in INTERPRETERS
                or not isinstance(run[1], str)):
            raise PluginError(f'Tool {name}: `run` must be ["python3" or "sh", "<script path in the repo>"].')
        script = _inside(folder, run[1], f"Tool {name}")
        clean_tools.append({"name": name, "description": " ".join(desc.split())[:500],
                            "parameters": {p: " ".join(w.split())[:200] for p, w in params.items()},
                            "required": list(required), "run": [run[0], script]})
    return {"id": pid, "name": " ".join(data["name"].split())[:60], "version": data.get("version") or "1.0.0",
            "summary": (data.get("summary") or "")[:300], "description": (data.get("description") or "")[:4000],
            "author": (data.get("author") or "")[:80], "category": category, "tools": clean_tools}


def _no_unsafe_text(value, where: str) -> None:
    """Control characters, escape codes and direction overrides could redraw a preview or an approval card."""
    if isinstance(value, str):
        if _UNSAFE.search(value):
            raise PluginError(f"{where} contains control or direction characters; refused.")
    elif isinstance(value, dict):
        for k, v in value.items():
            _no_unsafe_text(k, where)
            _no_unsafe_text(v, where)
    elif isinstance(value, list):
        for v in value:
            _no_unsafe_text(v, where)


def _inside(folder: Path, rel: str, what: str) -> str:
    rel = rel.strip()
    pure = Path(rel)
    if not rel or pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts) or "\\" in rel:
        raise PluginError(f"{what}: the script must be a plain path inside the repository.")
    here = folder
    for part in pure.parts:
        here = here / part
        if hostos.is_link(here):
            raise PluginError(f"{what}: {rel} goes through a link; links are refused.")
    if not here.is_file():
        raise PluginError(f"{what}: {rel} is not a file in the repository.")
    return pure.as_posix()


def scan(folder: Path) -> list[dict]:
    """Every file, with its size and sha256, sorted by path. Refuses links, special files and size limits."""
    out, total = [], 0
    for root, dirs, files in os.walk(folder, followlinks=False):
        dirs.sort()
        for d in list(dirs):
            if hostos.is_link(os.path.join(root, d)):
                raise PluginError(f"{os.path.relpath(os.path.join(root, d), folder)} is a link; links are refused.")
        for f in sorted(files):
            full = os.path.join(root, f)
            rel = os.path.relpath(full, folder).replace(os.sep, "/")
            if _UNSAFE.search(rel):
                raise PluginError("A file name contains control or direction characters; refused.")
            st = os.lstat(full)
            if not os.path.isfile(full) or hostos.is_link(full):
                raise PluginError(f"{rel} is a link or a special file; refused.")
            total += st.st_size
            if len(out) >= MAX_FILES or total > MAX_BYTES:
                raise PluginError(f"The plugin is too big (at most {MAX_FILES} files and {MAX_BYTES // 1048576} MB).")
            with open(full, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
            out.append({"path": rel, "bytes": st.st_size, "sha256": digest})
    return sorted(out, key=lambda e: e["path"])


def git_clone(url: str, ref: str | None, dest: Path) -> str:
    """Clone one commit with no config, hooks, credential helpers, submodules or other protocols.
    Returns the commit id. Nothing in the repository is run."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(dest.parent), "LANG": "C.UTF-8",
           "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_ALLOW_PROTOCOL": "https", "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false",
           "GIT_LFS_SKIP_SMUDGE": "1"}
    safe = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
            "-c", "core.symlinks=true", "-c", "credential.helper=", "-c", "http.followRedirects=false"]
    cmd = ["git", *safe, "clone", "--quiet", "--depth", "1", "--no-tags", "--single-branch",
           "--no-recurse-submodules"]
    if ref:
        cmd += ["--branch", ref]
    cmd += ["--", url, str(dest)]
    try:
        done = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=CLONE_TIMEOUT_S, cwd=str(dest.parent))
    except subprocess.TimeoutExpired:
        raise PluginError(f"Cloning took longer than {CLONE_TIMEOUT_S} s; nothing was installed.") from None
    except OSError as exc:
        raise PluginError(f"git could not start ({exc.strerror}).") from None
    if done.returncode != 0:
        raise PluginError("git could not clone that address: " + (done.stderr or "").strip()[-300:])
    head = subprocess.run(["git", *safe, "-C", str(dest), "rev-parse", "HEAD"], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    commit = head.stdout.strip()
    if head.returncode != 0 or not COMMIT.match(commit):
        raise PluginError("The cloned repository has no readable commit.")
    return commit


class GitPlugins:
    """Install, list, check and remove Git code plugins. `clone(url, ref, dest) -> commit` is swappable
    (tests play a repository without a network)."""

    def __init__(self, registry, root: Path | None = None, clone: Callable[[str, str | None, Path], str] | None = None):
        self.registry = registry
        self._root = root
        self.clone = clone or git_clone

    @property
    def root(self) -> Path:
        return Path(self._root) if self._root else code_dir()

    @root.setter
    def root(self, value: Path) -> None:
        self._root = value

    @property
    def record_file(self) -> Path:
        return self.registry.host.home / RECORD_NAME

    def records(self) -> dict:
        data = read_json(self.record_file, None)
        plugins = data.get("plugins") if isinstance(data, dict) else None
        return plugins if isinstance(plugins, dict) else {}

    def folder(self, plugin_id: str) -> Path:
        if not ID.match(plugin_id or ""):
            raise PluginError("There is no such plugin.", "not_found")
        return self.root / plugin_id

    def verify(self, plugin_id: str) -> str | None:
        """None when the files on disk are exactly the ones pinned at install; else why not."""
        rec = self.records().get(plugin_id)
        if rec is None:
            return "not installed"
        folder = self.folder(plugin_id)
        if hostos.is_link(folder) or not folder.is_dir():
            return "its code folder is missing"
        try:
            now = scan(folder)
        except (PluginError, OSError) as exc:
            return f"its code folder cannot be checked ({exc})"
        if now != rec.get("files"):
            return "its files changed since it was installed (reinstall it to trust the new files)"
        return None

    # -- install ------------------------------------------------------------------------
    def _fetch(self, url: str, ref: str | None) -> tuple[Path, str, dict, list[dict]]:
        """Clone into a staging folder and check everything. The caller removes the staging folder."""
        self.root.mkdir(parents=True, exist_ok=True)
        hostos.restrict_to_owner(self.root, directory=True, mode=0o700)
        self.sweep()
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        dest = staging / "repo"
        try:
            commit = self.clone(url, ref, dest)
            if not COMMIT.match(str(commit or "")):
                raise PluginError("The clone gave no commit id.")
            shutil.rmtree(dest / ".git", ignore_errors=True)
            if (dest / ".git").exists():
                raise PluginError("Could not drop the clone's .git folder; nothing was installed.")
            files = scan(dest)
            manifest = read_code_manifest(dest, self.registry.taken_ids())
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return staging, commit, manifest, files

    def sweep(self, older_than_s: float = 3600) -> None:
        """Staging and run copies left behind by a killed process."""
        try:
            for entry in self.root.iterdir():
                if (entry.name.startswith((".staging-", ".run-")) and not hostos.is_link(entry) and entry.is_dir()
                        and time.time() - entry.stat().st_mtime > older_than_s):
                    shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass

    def preview(self, url: object, ref: object = None) -> dict:
        url, ref = check_git_url(url), check_ref(ref)
        staging, commit, manifest, files = self._fetch(url, ref)
        shutil.rmtree(staging, ignore_errors=True)
        return self._shown(url, ref, commit, manifest, files)

    def install(self, url: object, ref: object, commit: object, *, confirm: bool, by: str) -> dict:
        url, ref = check_git_url(url), check_ref(ref)
        if confirm is not True:
            raise PluginError("Installing code needs an explicit confirm: preview first, then send "
                              '"confirm": true with the previewed `commit`.')
        if not isinstance(commit, str) or not COMMIT.match(commit):
            raise PluginError("Send the `commit` the preview showed; the install is pinned to it.")
        staging, got, manifest, files = self._fetch(url, ref)
        try:
            if got != commit:
                raise PluginError(f"The repository moved: it is at {got[:12]} now, not the previewed {commit[:12]}. "
                                  "Nothing was installed; preview again.", "conflict")
            target = self.folder(manifest["id"])
            with locked(self.record_file):
                if manifest["id"] in self.registry.taken_ids() or target.exists():
                    raise PluginError(f"There is already a plugin called {manifest['id']!r}.", "conflict")
                os.replace(staging / "repo", target)
                data = {"version": 1, "plugins": self.records()}
                data["plugins"][manifest["id"]] = {
                    "url": url, "ref": ref, "commit": got, "installed_at": _now(), "by": by,
                    "manifest": manifest, "files": files}
                paths.ensure_private_dir(self.record_file.parent)
                write_json(self.record_file, data)
            self.registry.force_off(manifest["id"], by=by)   # installs switched off, whatever was there before
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        try:
            self.registry.host.audit.write("code_plugin_installed", plugin=manifest["id"], url=url, ref=ref,
                                           commit=got, files=len(files), decided_by=by,
                                           tools=[t["name"] for t in manifest["tools"]])
        except Exception:
            self._forget(manifest["id"])               # nothing installed goes unlogged
            self._remove_files(manifest["id"])
            raise
        log.info("code_plugin_installed", extra={"plugin": manifest["id"], "commit": got, "by": by})
        plugin = self.registry.reload_git(manifest["id"])
        return {**self._shown(url, ref, got, manifest, files), "installed": True,
                "plugin": self.registry.view(plugin, detail=True),
                "next": f"It is switched off. Switch it on: POST /api/v1/plugins/{manifest['id']}/enable"}

    def remove(self, plugin_id: str, *, confirm: bool, by: str) -> dict:
        rec = self.records().get(plugin_id)
        if rec is None:
            raise PluginError(f"There is no Git code plugin {plugin_id!r}.", "not_found")
        if confirm is not True:
            raise PluginError('Removing a plugin needs "confirm": true.')
        self.registry.drop_git(plugin_id)
        self._forget(plugin_id)
        self.registry.force_off(plugin_id, by=by, forget=True)
        self._remove_files(plugin_id)
        self.registry.host.audit.write("code_plugin_removed", plugin=plugin_id, commit=rec.get("commit"),
                                       decided_by=by)
        return {"removed": plugin_id}

    def _forget(self, plugin_id: str) -> None:
        with locked(self.record_file):
            data = {"version": 1, "plugins": self.records()}
            data["plugins"].pop(plugin_id, None)
            write_json(self.record_file, data)

    def run_copy(self, plugin_id: str) -> Path:
        """A fresh private copy of the plugin's code, checked against the pins. The caller deletes it."""
        rec = self.records().get(plugin_id) or {}
        copy = Path(tempfile.mkdtemp(prefix=".run-", dir=self.root))
        try:
            shutil.copytree(self.folder(plugin_id), copy / "code", symlinks=True)
            if scan(copy / "code") != rec.get("files"):
                raise PluginError("its files changed since it was installed")
        except BaseException:
            shutil.rmtree(copy, ignore_errors=True)
            raise
        return copy

    def _remove_files(self, plugin_id: str) -> None:
        folder = self.folder(plugin_id)
        if hostos.is_link(folder):
            folder.unlink()
        elif folder.is_dir() and folder.resolve().parent == self.root.resolve():
            shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _shown(url, ref, commit, manifest, files) -> dict:
        return {"url": url, "ref": ref, "commit": commit, "id": manifest["id"], "name": manifest["name"],
                "version": manifest["version"], "author": manifest["author"], "summary": manifest["summary"],
                "tools": [{"name": t["name"], "as": tool_name(manifest["id"], t["name"]),
                           "description": t["description"], "parameters": t["parameters"],
                           "required": t["required"], "run": t["run"]} for t in manifest["tools"]],
                "files": files, "bytes": sum(f["bytes"] for f in files),
                "security": ("This is code. It never runs by itself: each tool runs only when the chief asks for it, "
                             "through the tool gate — audit-logged, asking you EVERY time, in the sandbox (no "
                             "network; your TolkienAI data folder, ~/.ssh, ~/.gnupg and ~/.hermes hidden). Like an "
                             "approved command it can read and write other files your user can. It installs "
                             "switched off.")}


class GitCodePlugin(Plugin):
    tier = "git"

    def __init__(self, host, manager: GitPlugins, plugin_id: str, record: dict):
        super().__init__(host)
        self.manager = manager
        manifest = record["manifest"]
        self.id = plugin_id
        self.name = manifest["name"]
        self.version = manifest["version"]
        self.category = manifest["category"]
        self.summary = manifest["summary"] or f"Code plugin from {record['url']}"
        self.description = (manifest["description"] or self.summary) + (
            f"\n\nInstalled from {record['url']} at commit {record['commit']}. Its tools run through the tool "
            "gate: every run asks you first, in the sandbox.")
        self.author = manifest["author"] or record["url"]
        self.record = record
        self.tools = manifest["tools"]
        self.registered: list[str] = []
        gate = getattr(host.agent, "tools", None) if host.agent is not None else None
        if gate is None or not hasattr(gate, "register"):
            return
        for t in self.tools:
            props = {p: {"type": "string", "description": w} for p, w in t["parameters"].items()}
            props["reason"] = {"type": "string", "description": "One plain sentence: why. The owner sees this."}
            from ..brains.base import ToolSpec
            spec = ToolSpec(tool_name(plugin_id, t["name"]),
                            f"[{self.name} plugin — every run asks the owner first] {t['description']}",
                            {"type": "object", "properties": props, "required": list(t["required"])})
            gate.register(spec, self._handler(t), allowed=set(props), required=set(t["required"]),
                          action=lambda args, t=t: self.action_text(t, args), active=lambda: self.enabled)
            self.registered.append(spec.name)

    def status(self) -> Status:
        problem = self.manager.verify(self.id)
        if problem:
            return Status("error", f"Refused: {problem}.")
        return Status("ready")

    def view_extra(self) -> dict:
        return {"source": {"url": self.record["url"], "ref": self.record.get("ref"), "commit": self.record["commit"],
                           "installed_at": self.record.get("installed_at")},
                "tools": [tool_name(self.id, t["name"]) for t in self.tools]}

    @staticmethod
    def payload(args: dict) -> str:
        return json.dumps({k: v for k, v in args.items() if k != "reason"}, ensure_ascii=True, sort_keys=True)

    def action_text(self, tool: dict, args: dict) -> str:
        """Every argument, whole (ASCII-escaped, so nothing can redraw the card), and its sha256."""
        payload = self.payload(args)
        return (f"plugin {self.id}@{self.record['commit'][:12]}: {tool['run'][0]} {tool['run'][1]} {payload} "
                f"(arguments sha256 {hashlib.sha256(payload.encode()).hexdigest()[:16]})")

    def _handler(self, tool: dict):
        def handle(gate, args, ctx, base, extra):
            extra.update(plugin=self.id, plugin_commit=self.record["commit"], plugin_tool=tool["name"])
            if not gate.commands_enabled:
                extra["decision"] = "refused"
                return "refused", {"error": "Command execution is switched off in the settings, so plugin tools "
                                            "cannot run."}
            problem = self.manager.verify(self.id)
            if problem:
                extra["decision"] = "refused"
                return "refused", {"error": f"The {self.name} plugin is refused: {problem}. Nothing ran."}
            if any(not isinstance(v, str) for v in args.values()):
                extra["decision"] = "refused"
                return "refused", {"error": "Every argument must be text; nothing ran."}
            payload = self.payload(args)
            if len(payload) > ARGS_MAX:
                extra["decision"] = "refused"
                return "refused", {"error": f"The arguments are too long to show the owner whole (over {ARGS_MAX} "
                                            "characters); nothing ran."}
            action = self.action_text(tool, args)
            why = f"{self.name} is a code plugin installed from Git: every run of its tools asks you first"
            gate.audit.write("policy_decision", **base, action=action, decision="approval_required", why=why)
            closed = gate._ask_owner(kind="plugin_tool", action=action, why=why,
                                     agent_reason=str(args.get("reason", ""))[:500],
                                     effects=gate.runner.effects() + f"; code pinned at {self.record['commit'][:12]}"
                                     "; other files your user can read or write are reachable",
                                     ctx=ctx, base=base, extra=extra)
            if closed["status"] != "running":
                return gate._not_approved(closed, f"run of the {self.name} plugin's {tool['name']} tool")
            if closed["action"] != action:
                gate.approvals.finish(closed["id"], "refused: action mismatch")
                extra["decision"] = "refused"
                return "blocked", {"error": "The approved action did not match this request. Nothing ran."}
            try:                                             # checked again, on the copy that will run
                copy = self.manager.run_copy(self.id)
            except (PluginError, OSError) as exc:
                gate.approvals.finish(closed["id"], "refused: plugin files changed")
                extra["decision"] = "refused"
                return "refused", {"error": f"The {self.name} plugin is refused: {exc}. Nothing ran."}
            try:
                from ..tools.commands import PYTHON, SHELL
                if hostos.IS_WINDOWS:
                    if tool["run"][0] != "python3":
                        return "refused", {"error": "Plugin tools written for sh cannot run on Windows (only python3 "
                                                    "ones can); nothing ran."}
                    trouble = hostos.grant_sandbox_read(copy)        # the sandbox may read this one copy
                    if trouble:
                        return "blocked", {"error": f"The sandbox could not be given the plugin's files ({trouble}); "
                                                    "nothing ran."}
                script = str(copy / "code" / tool["run"][1])
                exe, argv = ((PYTHON, ["python3", "-I", "-B", script, payload]) if tool["run"][0] == "python3"
                             else (SHELL, ["sh", script, payload]))
                extra.update(exe=exe, argv=[argv[0], *argv[1:-2], tool["run"][1], "<arguments json>"])
                outcome = gate.runner.run_argv(exe, argv)
            finally:
                gate.approvals.finish(closed["id"], "ran")
                shutil.rmtree(copy, ignore_errors=True)
            return gate._command_result(f"{self.id}/{tool['name']}", outcome, extra, approval_id=closed["id"])
        return handle


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
