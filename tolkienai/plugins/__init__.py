"""Plugins and skills (Hermes-parity Phase 1).

  base.py       what a plugin is: routes, slash commands, a background loop, skills
  registry.py   load, list, switch on, switch off — ~/.tolkienai/plugins.json
  skills.py     the skill library: skills as data files the service loads
  catalog.py    the built-in plugins, one per feature
"""

from .base import LocalPlugin, Plugin, PluginError, Raw, Route, Status, route
from .registry import PluginHost, PluginRegistry
from .skills import SkillLibrary

__all__ = ["LocalPlugin", "Plugin", "PluginError", "PluginHost", "PluginRegistry", "Raw", "Route", "SkillLibrary",
           "Status", "route"]
