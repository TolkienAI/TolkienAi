"""Where things live.

Code lives in the repo. Secrets, sign-ins and the owner's data live in
~/.tolkienai, outside the code, so a future public copy of the repo never
carries the owner's life inside it. Logs go to the repo's logs/ folder.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_FILE = REPO_ROOT / "config.default.json"
LOG_DIR = REPO_ROOT / "logs"
LOG_FILE = LOG_DIR / "tolkienai.log"


def home_dir() -> Path:
    """The private data folder. TOLKIENAI_HOME overrides it (used by tests)."""
    override = os.environ.get("TOLKIENAI_HOME")
    return Path(override) if override else Path.home() / ".tolkienai"


def ensure_home() -> Path:
    """Create the private data folder and make it owner-only (Windows: a protected ACL its contents inherit,
    because a profile may otherwise hand Everyone read access to everything under it). Call before the first write."""
    return ensure_private_dir(home_dir())


def secrets_file() -> Path:
    return home_dir() / "secrets.env"


def user_config_file() -> Path:
    return home_dir() / "config.json"


def state_dir() -> Path:
    return home_dir() / "state"


def usage_file() -> Path:
    return state_dir() / "usage.json"


def sessions_dir() -> Path:
    return state_dir() / "sessions"


def codex_home() -> Path:
    """TolkienAI's own Codex CLI sign-in store — separate from any other app's."""
    return home_dir() / "codex-home"


def codex_tools_dir() -> Path:
    return home_dir() / "tools" / "codex"


def backup_dir() -> Path:
    """Where the daily backups land: beside the data folder, not inside it, so losing that folder does not lose
    them. They hold the same secrets, so the command sandbox and the builder hide this folder too.
    TOLKIENAI_BACKUP_DIR overrides it."""
    override = os.environ.get("TOLKIENAI_BACKUP_DIR")
    return Path(os.path.abspath(override)) if override else Path.home() / "tolkienai-backups"


def ensure_private_dir(path: Path) -> Path:
    from . import hostos          # local import: hostos has no dependency on this module, keep it that way
    return hostos.ensure_private_dir(path)


# --- Slice 2: hands -------------------------------------------------------

ALLOWLIST_FILE = REPO_ROOT / "policy" / "allowlist.v1.json"
ALLOWLIST_DOC = REPO_ROOT / "docs" / "ALLOWLIST-APPROVED.md"
CLIHUB_CLASSIFICATION_FILE = REPO_ROOT / "policy" / "cli-hub-classification.json"
SANDBOX_HELPER = REPO_ROOT / "tolkienai" / "tools" / "sandbox_exec.py"
SANDBOX_HELPER_WIN = REPO_ROOT / "tolkienai" / "tools" / "sandbox_win.py"


def workspace_dir() -> Path:
    """The file jail. Fixed in code, on purpose: no setting can move or widen it.
    TOLKIENAI_WORKSPACE overrides it for tests only."""
    override = os.environ.get("TOLKIENAI_WORKSPACE")
    return Path(override) if override else REPO_ROOT / "workspace"


def audit_file() -> Path:
    return home_dir() / "audit" / "audit.jsonl"


def approvals_file() -> Path:
    return state_dir() / "approvals.json"


# --- Slice 3: the web face and the client API --------------------------------

WEB_STATIC_DIR = REPO_ROOT / "tolkienai" / "web" / "static"


def nodes_file() -> Path:
    """Paired devices (web page, phone, desktop). Hashes only — no usable token."""
    return state_dir() / "nodes.json"


# --- Slice B: builder-driver ----------------------------------------------

BUILD_ROOT = REPO_ROOT / ".build"          # staging copies live here (git-ignored)
JAIL_HELPER = REPO_ROOT / "tolkienai" / "builder" / "jail_exec.py"
BUILDER_HOOK = REPO_ROOT / "tolkienai" / "builder" / "tool_hook.py"
BUILDER_RULES = REPO_ROOT / "docs" / "BUILDER-STANDING-RULES.md"


def builds_dir() -> Path:
    """One JSON file per build job, beside the token counter."""
    return state_dir() / "builds"


def builder_usage_file() -> Path:
    """Builder (Claude subscription) usage — never mixed into usage.json."""
    return state_dir() / "builder-usage.json"


# --- Claude router brain: two legs, one shared pool --------------------------

def claude_router_file() -> Path:
    """Router state: leg health, cooldowns, last error class, last probe. Beside the token counter."""
    return state_dir() / "claude-router.json"


def shared_spend_ledger() -> Path:
    """The spend both Claude agents share: the claude-agent and TolkienAI read
    this one file before spending and update it after every run. The Precision's
    Windows username is unknown until setup, so the path is home-relative, never
    a hardcoded C:\\Users\\... ANTHROPIC_SPEND_LEDGER overrides it (tests)."""
    override = os.environ.get("ANTHROPIC_SPEND_LEDGER")
    if override:
        return Path(override)
    if os.name == "nt" and os.environ.get("USERPROFILE"):
        return Path(os.environ["USERPROFILE"]) / "claude-agent" / "api-spend-shared.json"
    return Path.home() / "claude-agent" / "api-spend-shared.json"


# --- Crew slice: bots and their tasks ----------------------------------------

def bots_file() -> Path:
    """The owner's bots: names, roles, avatars, personalities. Owner data — never in the repo."""
    return home_dir() / "bots.json"


def tasks_file() -> Path:
    """Every crew task and where it stands, beside the token counter."""
    return state_dir() / "tasks.json"


# --- Bot-settings slice: each bot's own files, custom commands, routines ---------

def bot_data_dir() -> Path:
    """One private folder per bot: its look, memory, skills, access and voice settings."""
    return home_dir() / "bots"


def commands_file() -> Path:
    """The owner's /commands: a name, a line on what it does, and the prompt it stands for."""
    return home_dir() / "commands.json"


def routines_file() -> Path:
    """Scheduled tasks: which bot, what to do, when."""
    return home_dir() / "routines.json"


def webhooks_file() -> Path:
    """Webhooks in and out: a secret, a bot or a URL, and the events it cares about."""
    return home_dir() / "webhooks.json"


def canaries_file() -> Path:
    """Canary tokens the owner planted: fake secrets that must never leave the home."""
    return home_dir() / "canaries.json"
