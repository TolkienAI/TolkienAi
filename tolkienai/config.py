"""Config loader.

Defaults ship in the repo (config.default.json). The owner's choices live in
~/.tolkienai/config.json and are merged on top — that file is what the
settings page will write in Slice 3. JSON, so no YAML and no extra dependency.
"""

from __future__ import annotations

import copy
import ipaddress
import json
from pathlib import Path
from typing import Any

from . import paths


class ConfigError(Exception):
    pass


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return data


def load_config(default_file: Path | None = None, user_file: Path | None = None) -> dict[str, Any]:
    cfg = _read_json(default_file or paths.DEFAULT_CONFIG_FILE)
    user_file = user_file or paths.user_config_file()
    if user_file.exists():
        cfg = _merge(cfg, _read_json(user_file))
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    """Fail closed: a config that loosens a safety rail does not load."""
    policy = cfg.get("policy") or {}
    if policy.get("command_policy") != "STRICT":
        raise ConfigError("policy.command_policy must be STRICT (the only policy this build accepts)")
    if policy.get("command_execution_enabled"):
        raise ConfigError("policy.command_execution_enabled must be false: this build has no command runner")
    sandbox = policy.get("sandbox") or {}
    if not sandbox.get("required", False) or sandbox.get("host_fallback", True):
        raise ConfigError("policy.sandbox must be required with no host fallback")

    brains = cfg.get("brains") or {}
    for name, bcfg in brains.items():
        if bcfg.get("kind") not in ("standard", "abliterated"):
            raise ConfigError(f"brains.{name}.kind must be 'standard' or 'abliterated'")
    default_brain = (cfg.get("agent") or {}).get("default_brain")
    if default_brain not in brains:
        raise ConfigError("agent.default_brain must name a configured brain")
    if brains[default_brain].get("kind") == "abliterated":
        raise ConfigError("an abliterated brain can never be the default brain")

    warn = cfg.get("abliterated_warning") or {}
    if not warn.get("full_text") or not warn.get("short_text"):
        raise ConfigError("abliterated_warning texts are required (the warning system is not optional)")

    bind = str((cfg.get("service") or {}).get("bind", ""))
    try:
        loopback = ipaddress.ip_address(bind).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        # Until the web door ships its own authentication (Slice 3), the
        # service is reachable from this machine only.
        raise ConfigError("service.bind must be a loopback address in this build")
