"""The Telegram door (Slice 1). Dreamed by Tolkien · Coded by Muse & Claude.

  api.py      the Bot API over urllib — no Telegram library
  pairing.py  the one allowed account, and how it is locked in
  text.py     splitting at 4096 and replies that grow in place
  bot.py      the door: long-polling, commands, turns, approval buttons
"""

from __future__ import annotations

import threading

from .. import logs
from .api import BotApi, TelegramError
from .bot import DOOR, TelegramBot
from .pairing import Pairing, PairingError

log = logs.get("telegram")

TOKEN_NAME = "TELEGRAM_BOT_TOKEN"


def start_telegram(agent, stop: threading.Event) -> str:
    """Start the door inside the running service, if it is switched on and has
    its token. Returns one word for the service log; never raises."""
    try:
        if not ((agent.cfg.get("doors") or {}).get(DOOR) or {}).get("enabled"):
            return "off (door disabled in config)"
        token = agent.secrets.get(TOKEN_NAME)
        if not token:
            log.warning("telegram_off", extra={"why": f"no {TOKEN_NAME} in secrets.env"})
            return f"off (no {TOKEN_NAME} in secrets.env)"
        TelegramBot(agent, BotApi(token)).start(stop)
        return "long-polling"
    except Exception as exc:                         # the door must never take the service down
        log.error("telegram_not_started", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:200]}"})
        return "failed to start (see log)"


__all__ = ["BotApi", "DOOR", "Pairing", "PairingError", "TelegramBot", "TelegramError", "TOKEN_NAME",
           "start_telegram"]
