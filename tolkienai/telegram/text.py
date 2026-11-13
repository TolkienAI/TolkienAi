"""Reply text on Telegram: clean splits at the 4096 limit, and a reply that
grows in place while the brain is still talking.

Telegram counts a message's length in UTF-16 units (an emoji is two), so that
is what is counted here.
"""

from __future__ import annotations

import time
from typing import Callable

from .. import logs
from .api import BotApi, TelegramError

log = logs.get("telegram")

LIMIT = 4096


def units(text: str) -> int:
    """Length the way Telegram counts it."""
    return len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF)


def _fit(text: str, limit: int) -> int:
    """How many characters from the start of `text` fit in `limit` units."""
    if len(text) * 2 <= limit:
        return len(text)
    used = 0
    for index, ch in enumerate(text):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > limit:
            return index
    return len(text)


def split_text(text: str, limit: int = LIMIT) -> list[str]:
    """Cut `text` into pieces of at most `limit` units: at a blank line if there
    is one in the second half of the piece, else at a line end, else at a space,
    else mid-word. An earlier piece never changes as more text is added to the
    end, which is what lets a streamed reply be edited in place."""
    pieces: list[str] = []
    rest = text
    while units(rest) > limit:
        size = _fit(rest, limit)
        window = rest[:size]
        cut = -1
        for mark in ("\n\n", "\n", " "):
            cut = window.rfind(mark)
            if cut >= size // 2:
                break
            cut = -1
        if cut < 0:
            cut = size
        piece = rest[:cut].rstrip()
        if piece.strip():
            pieces.append(piece)
        rest = rest[cut:].lstrip(" \n")
    if rest.strip():
        pieces.append(rest.strip("\n").rstrip())
    return pieces


class StreamingReply:
    """One reply, shown as it arrives. `feed()` takes pieces from the brain and
    edits the message at most every `interval_s`; `finish()` makes what is on
    screen exactly the final text, in as many messages as it needs."""

    def __init__(self, api: BotApi, chat_id: int, *, interval_s: float = 1.5,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 clean: Callable[[str], str] | None = None):
        self.api, self.chat_id = api, chat_id
        self.interval_s = max(0.0, float(interval_s))
        self._clock, self._sleep = clock, sleep
        self._clean = clean or (lambda s: s)
        self.text = ""
        self.sent: list[list] = []          # [message id, text on screen], in order
        self._last = None                   # when the screen was last touched
        self._hold_until = 0.0              # Telegram said: slow down until then

    def feed(self, piece: str) -> None:
        self.text += piece
        now = self._clock()
        if now < self._hold_until or (self._last is not None and now - self._last < self.interval_s):
            return
        if not self.text.strip():
            return
        self._last = now
        try:
            self._render(self.text)
        except TelegramError as exc:        # a missed in-between edit loses nothing; finish() makes it right
            if exc.retry_after:
                self._hold_until = now + exc.retry_after
        except Exception:
            pass

    def finish(self, final_text: str) -> None:
        final_text = final_text if final_text.strip() else "(no answer text)"
        for attempt in range(4):
            try:
                self._render(final_text, final=True)
                return
            except TelegramError as exc:
                if attempt == 3:
                    log.error("telegram_reply_failed", extra={"error": str(exc)[:200], "pieces_sent": len(self.sent)})
                    return
                self._sleep(min(exc.retry_after, 30.0) if exc.retry_after else 1.0 + attempt)

    def _render(self, text: str, final: bool = False) -> None:
        pieces = split_text(self._clean(text))
        for index, piece in enumerate(pieces):
            if index < len(self.sent):
                if self.sent[index][1] != piece:
                    self.api.edit_message(self.chat_id, self.sent[index][0], piece)
                    self.sent[index][1] = piece
            else:
                self.sent.append([self.api.send_message(self.chat_id, piece), piece])
        if final:
            while len(self.sent) > len(pieces):      # the final text turned out shorter than what streamed
                message_id, _ = self.sent[-1]
                try:
                    self.api.delete_message(self.chat_id, message_id)
                except TelegramError:
                    pass
                self.sent.pop()
