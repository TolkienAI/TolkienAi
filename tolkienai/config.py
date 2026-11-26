"""Config loader.

Defaults ship in the repo (config.default.json). The owner's choices live in
~/.tolkienai/config.json and are merged on top — that file is what the
settings page will write in Slice 3. JSON, so no YAML and no extra dependency.
"""

from __future__ import annotations

import copy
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


def _snowflake(value: object) -> bool:
    """A Discord id: a positive number, as a number or as digits."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    return isinstance(value, str) and value.isdigit() and 0 < len(value) <= 20


def validate_backup(cfg: dict) -> None:
    """agent.backup = {enabled, provider, model}: the one brain tried, once, when the chosen brain fails
    before it starts. The provider must be a configured brain or a catalog entry; the model one that
    provider is known to offer. Empty provider = the Gemini free-tier default."""
    from .brains.providers import backup_models, backup_provider_ids
    backup = (cfg.get("agent") or {}).get("backup")
    if backup is None:
        return
    if not isinstance(backup, dict):
        raise ConfigError("agent.backup must be an object: {enabled, provider, model}")
    unknown = set(backup) - {"enabled", "provider", "model"}
    if unknown:
        raise ConfigError(f"agent.backup has no setting {', '.join(sorted(unknown))} (use enabled, provider, model)")
    if "enabled" in backup and not isinstance(backup["enabled"], bool):
        raise ConfigError("agent.backup.enabled must be true or false")
    provider, model = backup.get("provider") or "", backup.get("model") or ""
    if not isinstance(provider, str) or not isinstance(model, str):
        raise ConfigError("agent.backup.provider and agent.backup.model must be text")
    if not provider:
        if model:
            raise ConfigError("agent.backup.model needs agent.backup.provider (a model belongs to a provider)")
        return
    if provider not in backup_provider_ids(cfg):
        raise ConfigError(f"agent.backup.provider {provider!r} is not a configured brain or a known provider "
                          f"({', '.join(backup_provider_ids(cfg))})")
    if ((cfg.get("brains") or {}).get(provider) or {}).get("kind") == "abliterated":
        raise ConfigError("an abliterated brain can never be the backup brain")
    if model and model not in backup_models(cfg, provider):
        offered = ", ".join(backup_models(cfg, provider)) or "none — it uses its own default model"
        raise ConfigError(f"agent.backup.model {model!r} is not a model {provider} offers (offered: {offered})")


def validate_daily_backup(cfg: dict) -> None:
    """daily_backup = {enabled, hour, keep}: the service's own daily backups (not agent.backup, the backup brain)."""
    section = cfg.get("daily_backup")
    if section is None:
        return
    if not isinstance(section, dict):
        raise ConfigError("daily_backup must be an object: {enabled, hour, keep}")
    unknown = set(section) - {"enabled", "hour", "keep"}
    if unknown:
        raise ConfigError(f"daily_backup has no setting {', '.join(sorted(unknown))} (use enabled, hour, keep)")
    if not isinstance(section.get("enabled", False), bool):
        raise ConfigError("daily_backup.enabled must be true or false")
    for name, low, high, default in (("hour", 0, 23, 3), ("keep", 1, 365, 14)):
        value = section.get(name, default)
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
            raise ConfigError(f"daily_backup.{name} must be a whole number from {low} to {high}")


def validate(cfg: dict) -> None:
    """Fail closed: a config that loosens a safety rail does not load."""
    policy = cfg.get("policy") or {}
    if policy.get("command_policy") != "STRICT":
        raise ConfigError("policy.command_policy must be STRICT (the only policy this build accepts)")
    # Commands may be switched OFF by the owner, never loosened: unknown forms
    # always need approval, the approval deadline is at most 10 minutes, and
    # the sandbox limits can be tightened but not raised.
    if policy.get("unknown_forms") != "approval_required":
        raise ConfigError("policy.unknown_forms must be 'approval_required'")
    timeout = policy.get("command_approval_timeout_s")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 600:
        raise ConfigError("policy.command_approval_timeout_s must be between 1 and 600 seconds")
    sandbox = policy.get("sandbox") or {}
    if not sandbox.get("required", False) or sandbox.get("host_fallback", True):
        raise ConfigError("policy.sandbox must be required with no host fallback")
    if sandbox.get("outbound_network", True):
        raise ConfigError("policy.sandbox.outbound_network must be false")
    if not 0 < float(sandbox.get("timeout_s", 0)) <= 30:
        raise ConfigError("policy.sandbox.timeout_s must be at most 30 seconds")
    if not 0 < int(sandbox.get("max_output_bytes_per_stream", 0)) <= 1048576:
        raise ConfigError("policy.sandbox.max_output_bytes_per_stream must be at most 1 MiB")
    tools = cfg.get("tools") or {}
    if not (tools.get("web_fetch") or {}).get("owner_linked_only", False):
        raise ConfigError("tools.web_fetch.owner_linked_only must be true")
    if not 1 <= int(tools.get("max_rounds_per_turn", 0)) <= 12:
        raise ConfigError("tools.max_rounds_per_turn must be between 1 and 12")
    for name, door in (cfg.get("doors") or {}).items():
        if door.get("tools") and door.get("domain") != "private":
            raise ConfigError(f"doors.{name}: only private doors may use tools")

    # The Telegram door answers one account. The id is set by pairing (or left
    # empty); it is never a list, a name or a wildcard.
    owner = (cfg.get("telegram") or {}).get("owner_id")
    if owner is not None and (not isinstance(owner, int) or isinstance(owner, bool) or owner <= 0):
        raise ConfigError("telegram.owner_id must be empty or one Telegram user id (a positive number)")

    # The Discord door (0.6.0 feature set): one owner, allowlisted servers / channels / guests, chat-only,
    # guests on a public door at no more than 30 turns an hour each.
    discord = cfg.get("discord") or {}
    if discord:
        owner = discord.get("owner_id")
        if owner is not None and not _snowflake(owner):
            raise ConfigError("discord.owner_id must be empty or one Discord user id")
        for key in ("guild_ids", "channel_ids", "guest_user_ids"):
            ids = discord.get(key, [])
            if not isinstance(ids, list) or not all(_snowflake(i) for i in ids):
                raise ConfigError(f"discord.{key} must be a list of Discord ids")
        per_hour = discord.get("guest_turns_per_hour", 30)
        if not isinstance(per_hour, int) or isinstance(per_hour, bool) or not 0 <= per_hour <= 30:
            raise ConfigError("discord.guest_turns_per_hour must be between 0 and 30")
    doors = cfg.get("doors") or {}
    if (doors.get("discord") or {}).get("tools") or (doors.get("discord_guest") or {}).get("tools"):
        raise ConfigError("the Discord doors are chat-only: doors.discord and doors.discord_guest take no tools")
    if "discord_guest" in doors and doors["discord_guest"].get("domain") != "public":
        raise ConfigError("doors.discord_guest must be a public door (guests never see the owner's data)")

    crew = cfg.get("crew") or {}
    if crew:
        # Every bot spends the same subscriptions: the number working at once stays small.
        running = crew.get("max_tasks_running", 2)
        if not isinstance(running, int) or isinstance(running, bool) or not 1 <= running <= 4:
            raise ConfigError("crew.max_tasks_running must be between 1 and 4")
        if (cfg.get("doors") or {}).get("crew", {}).get("domain", "private") != "private":
            raise ConfigError("doors.crew must be a private door")

    builder = cfg.get("builder") or {}
    if builder:
        # The merge gate cannot be loosened: the owner's deadline is at most 10
        # minutes, and a build is only ever accepted from the one named model.
        wait = builder.get("merge_approval_timeout_s", 600)
        if not isinstance(wait, (int, float)) or isinstance(wait, bool) or not 0 < wait <= 600:
            raise ConfigError("builder.merge_approval_timeout_s must be between 1 and 600 seconds")
        if not str(builder.get("expected_model") or "").strip():
            raise ConfigError("builder.expected_model must name the one model a build may run on")
        if int(builder.get("slice0_tests_min", 31)) < 31:
            raise ConfigError("builder.slice0_tests_min cannot be lowered below 31")

    brains = cfg.get("brains") or {}
    for name, bcfg in brains.items():
        if bcfg.get("kind") not in ("standard", "abliterated"):
            raise ConfigError(f"brains.{name}.kind must be 'standard' or 'abliterated'")
    default_brain = (cfg.get("agent") or {}).get("default_brain")
    if default_brain not in brains:
        raise ConfigError("agent.default_brain must name a configured brain")
    if brains[default_brain].get("kind") == "abliterated":
        raise ConfigError("an abliterated brain can never be the default brain")

    validate_backup(cfg)
    validate_daily_backup(cfg)

    warn = cfg.get("abliterated_warning") or {}
    if not warn.get("full_text") or not warn.get("short_text"):
        raise ConfigError("abliterated_warning texts are required (the warning system is not optional)")

    # Tailnet-only, by construction: the service may listen on this machine
    # (loopback — put `tailscale serve` in front of it) or on a tailnet address.
    # Never on 0.0.0.0, a LAN address or a public one.
    from .web import net
    service = cfg.get("service") or {}
    if not net.bind_allowed(str(service.get("bind", ""))):
        raise ConfigError("service.bind must be a loopback address or a tailnet (100.64.0.0/10) address — "
                          "the service is never reachable from the open internet")
    hosts = service.get("allowed_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) and h.strip() for h in hosts):
        raise ConfigError("service.allowed_hosts must be a list of host names")
