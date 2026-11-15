"""The Telegram Bot API, spoken with urllib. Standard library only.

One method, `call`, POSTs JSON to https://api.telegram.org and returns the
`result` of the answer. Long-polling (`getUpdates`) is just a call with a long
timeout — this service never registers a webhook and never listens for
Telegram on any port.

The bot token is part of the request URL, so nothing built from a URL or from
a urllib exception is ever shown: errors carry the method name and Telegram's
own description, with the token blanked if it somehow appears.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from typing import Any, Callable

API_BASE = "https://api.telegram.org"      # fixed in code: the token is never sent anywhere else
MAX_ANSWER_BYTES = 8_000_000


class TelegramError(Exception):
    """A Bot API call failed. `code` is Telegram's error code (0 = no answer at all)."""

    def __init__(self, method: str, description: str, code: int = 0, retry_after: float = 0.0):
        super().__init__(f"Telegram {method} failed" + (f" ({code})" if code else "") + f": {description}")
        self.method, self.description, self.code, self.retry_after = method, description, code, retry_after


class BotApi:
    def __init__(self, token: str, opener: Callable[..., Any] | None = None):
        if not token or not isinstance(token, str):
            raise ValueError("a bot token is required")
        self._token = token
        self._open = opener or urllib.request.urlopen

    def __repr__(self) -> str:  # never show the token
        return "BotApi(token=[hidden])"

    def _clean(self, text: object) -> str:
        return str(text).replace(self._token, "[token]")[:300]

    def call(self, method: str, params: dict | None = None, timeout: float = 20.0) -> Any:
        request = urllib.request.Request(
            f"{API_BASE}/bot{self._token}/{method}", data=json.dumps(params or {}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with self._open(request, timeout=timeout) as response:
                raw = response.read(MAX_ANSWER_BYTES)
        except urllib.error.HTTPError as exc:      # Telegram explains itself in the body
            try:
                raw = exc.read(65536)
            except Exception:
                raw = b""
            if not raw:
                raise TelegramError(method, self._clean(f"HTTP {exc.code}"), code=int(exc.code)) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise TelegramError(method, self._clean(f"no answer ({reason.__class__.__name__}: {reason})")) from None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TelegramError(method, "the answer was not JSON") from None
        if not isinstance(answer, dict) or not answer.get("ok"):
            answer = answer if isinstance(answer, dict) else {}
            retry = (answer.get("parameters") or {}).get("retry_after") or 0
            raise TelegramError(method, self._clean(answer.get("description") or "refused"),
                                code=int(answer.get("error_code") or 0), retry_after=float(retry))
        return answer.get("result")

    # -- the handful of methods the door uses --------------------------------
    def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None) -> int:
        params: dict = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        return int((self.call("sendMessage", params) or {}).get("message_id") or 0)

    def edit_message(self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> None:
        params: dict = {"chat_id": chat_id, "message_id": message_id, "text": text,
                        "disable_web_page_preview": True}
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        try:
            self.call("editMessageText", params)
        except TelegramError as exc:
            if "not modified" not in exc.description:      # already says exactly this: nothing to do
                raise

    def delete_message(self, chat_id: int, message_id: int) -> None:
        self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def answer_callback(self, callback_id: str, text: str = "", alert: bool = False) -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190],
                                          "show_alert": bool(alert)})

    def typing(self, chat_id: int) -> None:
        self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})


def keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    """Inline buttons: rows of (label, callback data)."""
    return {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in row] for row in rows]}


NO_BUTTONS = {"inline_keyboard": []}
