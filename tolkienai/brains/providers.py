"""The provider registry: every brain provider, its status, and which ones a bot may pick.

One entry per provider: id, label, kind, base URL, key REFERENCE (the name of the line in
secrets.env — never the value), and a setup hint. Entries come from the built-in catalog below,
overlaid by whatever the config's `brains` section says for that id. A new provider is a catalog
entry plus an adapter in `_FACTORIES`; nothing in the agent core changes.

Status is Ready / Not set up / Error, in plain words:
  list()   — cheap, local, spends nothing: is the key there, is the CLI installed.
  check()  — "Check again": also pings the provider (a free request) and reports what it said.
Everything is read fresh on every call (config, secrets.env), so adding a key or a provider
never needs a service restart.

Last-good rule (`resolve`): a bot whose chosen provider is not Ready keeps its last working
brain and is handed a warning. It never silently switches, and it never switches to an
unrelated provider.
"""

from __future__ import annotations

import copy
import time
from typing import Callable

from .. import paths
from ..storage import locked, read_json, write_json
from .base import Brain, BrainStatus

READY, NOT_SET_UP, ERROR = "ready", "not_set_up", "error"
WORDS = {READY: "Ready", NOT_SET_UP: "Not set up", ERROR: "Error"}

# kind: how it connects. Key names are references into secrets.env.
CATALOG: dict[str, dict] = {
    "grok": {"label": "Grok (xAI)", "kind": "openai-compatible", "key_name": "XAI_API_KEY",
             "base_url": "https://api.x.ai/v1", "model": "grok-4",
             "setup": "Paste an xAI API key into secrets.env as XAI_API_KEY."},
    "kimi": {"label": "Kimi (Moonshot)", "kind": "openai-compatible", "key_name": "MOONSHOT_API_KEY",
             "base_url": "https://api.moonshot.ai/v1", "model": "kimi-k2-0905-preview",
             "setup": "Paste a Moonshot API key into secrets.env as MOONSHOT_API_KEY."},
    "openai": {"label": "OpenAI (API)", "kind": "openai-compatible", "key_name": "OPENAI_API_KEY",
               "base_url": "https://api.openai.com/v1", "model": "gpt-5.5",
               "setup": "Paste an OpenAI API key into secrets.env as OPENAI_API_KEY."},
    "openrouter": {"label": "OpenRouter", "kind": "openai-compatible", "key_name": "OPENROUTER_API_KEY",
                   "base_url": "https://openrouter.ai/api/v1", "model": "~openai/gpt-sol-latest",
                   "setup": "Paste an OpenRouter API key into secrets.env as OPENROUTER_API_KEY."},
    "deepseek": {"label": "DeepSeek (API)", "kind": "openai-compatible", "key_name": "DEEPSEEK_API_KEY",
                 "base_url": "https://api.deepseek.com", "model": "deepseek-flash",
                 "setup": "Paste a DeepSeek API key into secrets.env as DEEPSEEK_API_KEY."},
    "groq": {"label": "Groq", "kind": "openai-compatible", "key_name": "GROQ_API_KEY",
             "base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile",
             "setup": "Paste a GroqCloud API key into secrets.env as GROQ_API_KEY."},
    "cerebras": {"label": "Cerebras", "kind": "openai-compatible", "key_name": "CEREBRAS_API_KEY",
                 "base_url": "https://api.cerebras.ai/v1", "model": "qwen-3.8-27b",
                 "setup": "Paste a Cerebras API key into secrets.env as CEREBRAS_API_KEY."},
    "muse": {"label": "Meta Muse (Meta Model API)", "kind": "openai-compatible", "key_name": "MODEL_API_KEY",
             "base_url": "https://api.meta.ai/v1", "model": "muse-spark-1.3",
             "setup": "Paste a Meta Model API key into secrets.env as MODEL_API_KEY."},
    "ollama": {"label": "Ollama (local)", "kind": "openai-compatible", "key_name": "OLLAMA_API_KEY",
               "base_url": "http://localhost:11434/v1", "model": "gpt-oss:20b",
               "setup": "Run Ollama on this machine and pull the model. Ollama needs no key, so this line is only "
                        "a switch: add OLLAMA_API_KEY=ollama to secrets.env (any value works) to turn it on."},
    "codex_direct": {"label": "Codex (direct API)", "kind": "responses-api", "key_name": "CODEX_DIRECT_API_KEY",
                     "base_url": "", "model": "",
                     "setup": "Set this provider's base_url (a Responses-API endpoint) and model in the config, "
                              "and the endpoint's key in secrets.env as CODEX_DIRECT_API_KEY."},
    "claude": {"label": "Claude (your own Pro/Max subscription)", "kind": "cli-subscription", "key_name": "",
               "base_url": "", "model": "",
               "setup": "Install Anthropic's Claude CLI on this machine and run: claude auth login. "
                        "Falls back to the API key (ANTHROPIC_API_KEY in secrets.env) when the CLI is "
                        "down; both legs share the Max $100 monthly pool."},
    "claude_agent": {"label": "Claude Agent (API key)", "kind": "agent-sdk", "key_name": "ANTHROPIC_API_KEY",
                     "base_url": "", "model": "", "auth": "api_key",
                     "setup": "pip install claude-agent-sdk, and put a Console API key in secrets.env as "
                              "ANTHROPIC_API_KEY."},
    "gemini": {"label": "Gemini (AI Studio key)", "kind": "api-key", "key_name": "GEMINI_API_KEY",
               "base_url": "", "model": "", "setup": "Paste an AI Studio key into secrets.env as GEMINI_API_KEY."},
    "chatgpt": {"label": "ChatGPT (Codex sign-in)", "kind": "cli-subscription", "key_name": "",
                "base_url": "", "model": "", "setup": "Run: tolkienai login chatgpt"},
}


# The backup brain (failover once). Default when the owner has picked nothing: the Gemini free tier.
BACKUP_DEFAULT = "gemini"


def backup_provider_ids(cfg: dict) -> list[str]:
    """Every provider a backup may name: the configured brains plus the catalog (never a hardcoded list)."""
    return list(dict.fromkeys(list(CATALOG) + list((cfg.get("brains") or {}))))


def backup_models(cfg: dict, pid: str) -> list[str]:
    """The models this provider is known to offer: the one it is configured with (or the catalog's), plus its
    configured fallback models. Nothing else is accepted, so no model name is ever invented."""
    merged = copy.deepcopy(CATALOG.get(pid, {}))
    merged.update((cfg.get("brains") or {}).get(pid) or {})
    names = [merged.get("model")] + list(merged.get("fallback_models") or [])
    return [n for n in dict.fromkeys(names) if n]


def resolve_backup(cfg: dict) -> dict:
    """The backup in force: {enabled, provider, model, picked}. `picked` is False when the owner chose nothing,
    in which case the backup is the Gemini free tier on its own configured model. An empty model means the
    provider's own configured model."""
    raw = (cfg.get("agent") or {}).get("backup") or {}
    provider = str(raw.get("provider") or "").strip()
    picked = bool(provider)
    return {"enabled": raw.get("enabled", True) is not False,
            "provider": provider or BACKUP_DEFAULT,
            "model": str(raw.get("model") or "").strip() if picked else "",
            "picked": picked}


def _factories() -> dict:
    from . import _FACTORIES
    return _FACTORIES


class ProviderRegistry:
    def __init__(self, cfg: dict, secrets: Callable | object, state_file=None, opener=None):
        self.cfg = cfg
        self._secrets = secrets                 # a Secrets, or a callable returning a fresh one each time
        self.state_file = state_file or (paths.state_dir() / "providers.json")
        self.opener = opener                    # tests inject a stub opener; None = real urlopen

    def secrets(self):
        if callable(self._secrets) and not hasattr(self._secrets, "has"):
            return self._secrets()
        return self._secrets

    # -- entries ------------------------------------------------------------
    def _entry_cfg(self, pid: str) -> dict:
        merged = copy.deepcopy(CATALOG.get(pid, {}))
        merged.update((self.cfg.get("brains") or {}).get(pid) or {})
        merged.setdefault("kind", "standard")
        return merged

    def ids(self) -> list[str]:
        from . import factory_for  # deferred: brains/__init__ imports this module
        known = list(CATALOG)
        brains_cfg = self.cfg.get("brains") or {}
        extra = [n for n in brains_cfg
                 if n not in CATALOG and factory_for(n, brains_cfg[n]) is not None]
        return known + extra

    def brain(self, pid: str, secrets=None, model: str | None = None) -> Brain | None:
        from . import factory_for  # deferred: brains/__init__ imports this module
        bcfg = self._entry_cfg(pid)
        factory = factory_for(pid, bcfg)
        if factory is None:
            return None
        if model:
            bcfg["model"] = model
        bcfg["kind"] = "standard" if bcfg.get("kind") not in ("standard", "abliterated") else bcfg["kind"]
        return factory(pid, bcfg, secrets or self.secrets())

    def _entry(self, pid: str, st: BrainStatus | None, cached: dict | None, now_error: dict | None = None) -> dict:
        c = self._entry_cfg(pid)
        c_kind = CATALOG.get(pid, {}).get("kind", "custom")
        if (self.cfg.get("brains") or {}).get(pid, {}).get("enabled") is False:
            state, detail, action = NOT_SET_UP, "Switched off in the config.", "Set enabled to true in the config."
        elif now_error:
            state, detail, action = ERROR, now_error["detail"], now_error.get("owner_action", "")
        elif st is None:
            state, detail, action = NOT_SET_UP, "No adapter for this provider.", ""
        elif st.state == "ready":
            state, detail, action = READY, st.detail, ""
            if cached and cached.get("state") == ERROR:          # the last ping failed and nothing has changed since
                state, detail, action = ERROR, cached["detail"], cached.get("owner_action", "")
        else:
            state, detail, action = NOT_SET_UP, st.detail, st.owner_action
        return {"id": pid, "label": c.get("label", pid), "kind": c_kind, "base_url": c.get("base_url", ""),
                "key_name": c.get("key_name", ""), "model": c.get("model", ""), "state": state,
                "status": WORDS[state], "detail": detail, "owner_action": action,
                "setup": CATALOG.get(pid, {}).get("setup", ""), "checked_at": (cached or {}).get("checked_at")}

    # -- reading + checking ---------------------------------------------------
    def _state(self) -> dict:
        return read_json(self.state_file, {"version": 1, "providers": {}, "last_good": {}})

    def _write(self, mutate) -> None:
        with locked(self.state_file):
            data = self._state()
            mutate(data)
            write_json(self.state_file, data)

    def list(self) -> list[dict]:
        cached = self._state().get("providers", {})
        sec = self.secrets()
        out = []
        for pid in self.ids():
            brain = self.brain(pid, sec)
            out.append(self._entry(pid, brain.status() if brain else None, cached.get(pid)))
        return out

    def get(self, pid: str) -> dict | None:
        return next((e for e in self.list() if e["id"] == pid), None)

    def check(self, pid: str) -> dict | None:
        """Ping one provider and record what it said. Returns the entry, or None for an unknown id."""
        if pid not in self.ids():
            return None
        brain = self.brain(pid)
        local = brain.status() if brain else None
        now_error = None
        if brain is not None and local is not None and local.state == "ready":
            result = self._ping(brain)
            if result.state != "ready":
                now_error = {"detail": result.detail, "owner_action": result.owner_action}
        entry = self._entry(pid, local, None, now_error)
        entry["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        keep = {k: entry[k] for k in ("state", "detail", "owner_action", "checked_at")}
        self._write(lambda d: d.setdefault("providers", {}).__setitem__(pid, keep))
        return entry

    def _ping(self, brain: Brain) -> BrainStatus:
        ping = getattr(brain, "ping", None)
        if ping is None:                          # CLI/SDK brains: their own status check is the check
            return brain.status()
        return ping(self.opener) if self.opener else ping()

    def check_all(self) -> list[dict]:
        return [self.check(pid) for pid in self.ids()]

    def pickable(self) -> list[str]:
        """The providers a bot's brain picker may offer: Ready ones only."""
        return [e["id"] for e in self.list() if e["state"] == READY]

    def sync_brains(self, live: dict) -> list[str]:
        """Add every Ready provider's brain to a running service's brain dict, in place (no restart).
        Brains already there are kept as they are; nothing is ever removed. Returns the names added."""
        added = []
        sec = self.secrets()
        for entry in self.list():
            if entry["state"] == READY and entry["id"] not in live:
                brain = self.brain(entry["id"], sec)
                if brain is not None:
                    live[entry["id"]] = brain
                    added.append(entry["id"])
        return added

    # -- the last-good rule -----------------------------------------------------
    def resolve(self, bot_id: str, preferred: str | None, default: str) -> dict:
        """Which brain a bot runs on right now (the most recent brain it ran on that is still Ready), and the warning if that is not what it picked.
        preferred None = the chief's default. Never switches silently: any difference carries a warning."""
        wanted = preferred or default
        by_id = {e["id"]: e for e in self.list()}
        wanted_entry = by_id.get(wanted)
        if wanted_entry and wanted_entry["state"] == READY:
            def remember(d):
                hist = [b for b in d.setdefault("last_good", {}).get(bot_id, []) if b != wanted]
                d["last_good"][bot_id] = [wanted] + hist[:2]          # most recent first, three at most
            self._write(remember)
            return {"bot": bot_id, "brain": wanted, "wanted": wanted, "warning": None}
        history = self._state().get("last_good", {}).get(bot_id, [])
        last = next((b for b in history if b != wanted and by_id.get(b, {}).get("state") == READY), None)
        why = (wanted_entry or {}).get("detail") or "that provider is not available"
        who = (wanted_entry or {}).get("label", wanted)
        if last:
            return {"bot": bot_id, "brain": last, "wanted": wanted,
                    "warning": f"{who} is not ready ({why}). Still using {by_id[last]['label']}, "
                               "its last working brain. Fix the provider or pick another brain."}
        return {"bot": bot_id, "brain": None, "wanted": wanted,
                "warning": f"{who} is not ready ({why}), and there is no earlier working brain to keep using."}
