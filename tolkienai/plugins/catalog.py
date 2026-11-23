"""The built-in plugins, in the order the owner sees them. Each Hermes-parity
feature ships as one plugin; adding one is a line here, not a change to the core."""

from __future__ import annotations


def builtins() -> list:
    from .artifacts import Artifacts
    from .browser import Browser
    from .calendar import Calendar
    from .delegation import Delegation
    from .discord import DiscordPlugin
    from .drive import Drive
    from .gmail import Gmail
    from .importers import Importers
    from .mcp import McpServer
    from .music import Music
    from .projects import Projects
    from .relay import Relay
    from .scheduler import Scheduler
    from .slack import Slack
    return [Importers, Delegation, Scheduler, Artifacts, Projects, DiscordPlugin, Music, Browser, McpServer,
            Gmail, Calendar, Drive, Slack, Relay]
