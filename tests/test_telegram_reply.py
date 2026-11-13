"""Telegram door, the reply side: splitting at the 4096 limit, a reply that
streams by editing in place, and the Bot API spoken over a fake opener.

Standard library only; no network. The Bot API is never called for real: a
FakeApi stands in for StreamingReply, a FakeOpener stands in for urllib.

Run:  python3 -m unittest tests.test_telegram_reply -v
"""

import io
import json
import os
import tempfile
import unittest
import urllib.error

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("TOLKIENAI_HOME", _TMP.name)  # never touch the owner's real data

from tolkienai.telegram.api import API_BASE, NO_BUTTONS, BotApi, TelegramError, keyboard  # noqa: E402
from tolkienai.telegram.text import LIMIT, StreamingReply, split_text, units  # noqa: E402

EMOJI = "\U0001F600"          # outside the BMP: two UTF-16 units, one Python character


# -- doubles -------------------------------------------------------------------

class Clock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeApi:
    """Just enough of BotApi for StreamingReply: remembers every call and what
    the chat shows. `fail` is a queue consumed one entry per call: an exception
    is raised, None lets that call through."""

    def __init__(self):
        self.calls = []            # (kind, chat_id, message_id, text)
        self.fail = []
        self.screen = {}           # message id -> text, in send order
        self._next_id = 100

    def _maybe_fail(self):
        if self.fail:
            exc = self.fail.pop(0)
            if exc is not None:
                raise exc

    def send_message(self, chat_id, text, reply_markup=None):
        self._maybe_fail()
        self._next_id += 1
        self.screen[self._next_id] = text
        self.calls.append(("send", chat_id, self._next_id, text))
        return self._next_id

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self._maybe_fail()
        self.screen[message_id] = text
        self.calls.append(("edit", chat_id, message_id, text))

    def delete_message(self, chat_id, message_id):
        self._maybe_fail()
        self.screen.pop(message_id, None)
        self.calls.append(("delete", chat_id, message_id, None))

    def shown(self):
        return list(self.screen.values())

    def kinds(self):
        return [call[0] for call in self.calls]


class _Response:
    def __init__(self, body):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self._body


class FakeOpener:
    """Stands in for urllib.request.urlopen. Each answer is a body (bytes) or
    an exception to raise instead."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []         # (Request, timeout)

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return _Response(answer)


def ok(result):
    return json.dumps({"ok": True, "result": result}).encode("utf-8")


def refused(description, code=400, retry_after=None):
    body = {"ok": False, "error_code": code, "description": description}
    if retry_after is not None:
        body["parameters"] = {"retry_after": retry_after}
    return json.dumps(body).encode("utf-8")


TOKEN = "123456789:AAFakeTokenForTestsOnly_notReal"
CHAT = 42


# -- units and splitting -------------------------------------------------------

class UnitsTests(unittest.TestCase):
    def test_counts_like_telegram(self):
        self.assertEqual(units(""), 0)
        self.assertEqual(units("abc"), 3)
        self.assertEqual(units(EMOJI), 2)
        self.assertEqual(units("a" + EMOJI + "b"), 4)
        self.assertEqual(units("é中"), 2)     # inside the BMP: one unit each


class SplitTextTests(unittest.TestCase):
    def test_short_text_is_one_piece_untouched(self):
        self.assertEqual(split_text("hello\nworld"), ["hello\nworld"])
        self.assertEqual(split_text("x" * LIMIT), ["x" * LIMIT])

    def test_blank_text_is_no_pieces(self):
        self.assertEqual(split_text(""), [])
        self.assertEqual(split_text("  \n\n  "), [])

    def test_prefers_blank_line_then_line_end_then_space(self):
        head, tail = "a" * 12, "b" * 12
        self.assertEqual(split_text(head + "\n\n" + tail, limit=20), [head, tail])
        self.assertEqual(split_text(head + "\n" + tail, limit=20), [head, tail])
        self.assertEqual(split_text(head + " " + tail, limit=20), [head, tail])

    def test_blank_line_in_the_second_half_beats_a_later_line_end(self):
        text = "a" * 12 + "\n\n" + "bbb" + "\n" + "c" * 10
        self.assertEqual(split_text(text, limit=20)[0], "a" * 12)

    def test_blank_line_in_the_first_half_loses_to_a_later_line_end(self):
        text = "a" * 6 + "\n\n" + "b" * 6 + "\n" + "c" * 10
        self.assertEqual(split_text(text, limit=20)[0], "a" * 6 + "\n\n" + "b" * 6)

    def test_a_break_in_the_first_half_is_not_used(self):
        text = "ab " + "cdefghijklmnopqrstuvwxyz"       # the only space is at index 2
        pieces = split_text(text, limit=20)
        self.assertEqual(len(pieces[0]), 20)              # cut mid-word, not at the early space
        self.assertEqual("".join(pieces), text)

    def test_mid_word_cut_when_there_is_no_whitespace(self):
        pieces = split_text("x" * (LIMIT * 2 + 7))
        self.assertEqual([len(p) for p in pieces], [LIMIT, LIMIT, 7])

    def test_pieces_never_exceed_the_limit_in_telegram_units(self):
        text = (EMOJI * 1500 + " words " + "中" * 1500 + "\n\n" + "plain text, " * 900).strip()
        pieces = split_text(text)
        self.assertGreater(len(pieces), 1)
        for piece in pieces:
            self.assertLessEqual(units(piece), LIMIT)
            self.assertTrue(piece.strip())

    def test_emoji_count_double_at_the_boundary(self):
        text = EMOJI * 2048 + "x"                  # 4097 units, 2049 characters
        self.assertEqual(split_text(text), [EMOJI * 2048, "x"])

    def test_whitespace_at_the_cut_is_dropped_but_inner_text_kept(self):
        pieces = split_text("first paragraph. " + "\n\n   " + "second paragraph.", limit=24)
        self.assertEqual(pieces, ["first paragraph.", "second paragraph."])

    def test_earlier_pieces_never_change_as_text_grows(self):
        """The promise that lets a streamed reply be edited in place."""
        paragraphs = [f"Paragraph {n}: " + ("lorem ipsum " * (3 + n % 5)).strip() for n in range(40)]
        full = "\n\n".join(paragraphs) + "  " + EMOJI * 30 + "\n" + "tail " * 20
        previous = []
        for end in range(0, len(full) + 1, 37):
            pieces = split_text(full[:end], limit=200)
            settled = previous[:-1]                  # every piece but the last is final
            self.assertEqual(pieces[:len(settled)], settled, f"a settled piece changed at {end} chars")
            previous = pieces


# -- the streaming reply -------------------------------------------------------

class StreamingReplyTests(unittest.TestCase):
    def setUp(self):
        self.api, self.clock, self.sleeps = FakeApi(), Clock(), []
        self.reply = StreamingReply(self.api, CHAT, interval_s=1.5, clock=self.clock, sleep=self.sleeps.append)

    def test_first_piece_is_sent_then_edited_in_place_at_the_interval(self):
        self.reply.feed("Hel")
        self.assertEqual(self.api.kinds(), ["send"])
        self.clock.advance(0.5)
        self.reply.feed("lo, ")
        self.assertEqual(self.api.kinds(), ["send"], "edits are rate-limited to the interval")
        self.clock.advance(1.0)
        self.reply.feed("world")
        self.assertEqual(self.api.kinds(), ["send", "edit"])
        self.assertEqual(self.api.shown(), ["Hello, world"])
        self.assertEqual(self.api.calls[1][1:3], (CHAT, 101))

    def test_blank_pieces_do_not_send_an_empty_message(self):
        self.reply.feed("  \n")
        self.assertEqual(self.api.calls, [])
        self.reply.feed("Now words")
        self.assertEqual(self.api.shown(), ["  \nNow words"])

    def test_finish_shows_exactly_the_final_text(self):
        self.reply.feed("partial answer that will be rew")
        self.reply.finish("Final answer, cleaned up.")
        self.assertEqual(self.api.shown(), ["Final answer, cleaned up."])
        self.assertEqual(self.api.kinds(), ["send", "edit"])

    def test_finish_without_streaming_sends_once(self):
        self.reply.finish("One shot")
        self.assertEqual(self.api.kinds(), ["send"])
        self.assertEqual(self.api.shown(), ["One shot"])

    def test_finish_is_idempotent_when_nothing_changed(self):
        self.reply.finish("Same text")
        self.reply.finish("Same text")
        self.assertEqual(self.api.kinds(), ["send"])

    def test_empty_final_text_still_leaves_an_answer(self):
        self.reply.finish("   ")
        self.assertEqual(self.api.shown(), ["(no answer text)"])

    def test_long_final_text_spills_into_more_messages(self):
        final = ("Alpha " * 600).strip() + "\n\n" + ("Beta " * 600).strip()
        expected = split_text(final)
        self.assertEqual(len(expected), 2, "the sample should need exactly two messages")
        self.reply.feed(final[:50])
        self.reply.finish(final)
        self.assertEqual(self.api.shown(), expected)
        self.assertEqual(self.api.kinds(), ["send", "edit", "send"])
        self.assertTrue(all(units(t) <= LIMIT for t in self.api.shown()))

    def test_final_text_shorter_than_what_streamed_deletes_the_extra_messages(self):
        self.reply.feed("x" * (LIMIT + 100))            # two messages on screen
        self.assertEqual(self.api.kinds(), ["send", "send"])
        self.reply.finish("short")
        self.assertEqual(self.api.shown(), ["short"])
        self.assertEqual(self.api.kinds(), ["send", "send", "edit", "delete"])
        self.assertEqual(self.api.calls[-1][2], 102, "the later message is the one deleted")
        self.assertEqual(self.reply.sent, [[101, "short"]])

    def test_clean_is_applied_to_what_is_shown(self):
        reply = StreamingReply(self.api, CHAT, clock=self.clock, sleep=self.sleeps.append,
                               clean=lambda s: s.replace("**", ""))
        reply.finish("**bold** text")
        self.assertEqual(self.api.shown(), ["bold text"])

    def test_retry_after_from_telegram_pauses_streaming_edits(self):
        self.api.fail.append(TelegramError("sendMessage", "Too Many Requests", code=429, retry_after=5.0))
        self.reply.feed("one")
        self.assertEqual(self.api.calls, [], "the refused send did nothing")
        self.clock.advance(2.0)
        self.reply.feed(" two")
        self.assertEqual(self.api.calls, [], "still inside Telegram's retry_after")
        self.clock.advance(3.0)
        self.reply.feed(" three")
        self.assertEqual(self.api.shown(), ["one two three"])

    def test_a_failed_in_between_edit_is_swallowed_and_fixed_by_finish(self):
        self.reply.feed("start")
        self.clock.advance(2.0)
        self.api.fail.append(TelegramError("editMessageText", "Bad Request", code=400))
        self.reply.feed(" more")                        # does not raise
        self.assertEqual(self.api.shown(), ["start"])
        self.reply.finish("start more, done")
        self.assertEqual(self.api.shown(), ["start more, done"])

    def test_finish_retries_with_telegrams_wait_and_then_its_own(self):
        self.api.fail.extend([TelegramError("sendMessage", "slow down", code=429, retry_after=7.0),
                              TelegramError("sendMessage", "hiccup", code=500)])
        self.reply.finish("eventually")
        self.assertEqual(self.api.shown(), ["eventually"])
        self.assertEqual(self.sleeps, [7.0, 2.0])      # retry_after, then 1.0 + attempt

    def test_finish_caps_telegrams_wait_at_thirty_seconds(self):
        self.api.fail.append(TelegramError("sendMessage", "slow down", code=429, retry_after=600.0))
        self.reply.finish("late")
        self.assertEqual(self.sleeps, [30.0])
        self.assertEqual(self.api.shown(), ["late"])

    def test_finish_gives_up_quietly_after_four_tries(self):
        self.api.fail.extend(TelegramError("sendMessage", "down", code=502) for _ in range(4))
        with self.assertLogs("tolkienai.telegram", level="ERROR") as logged:
            self.reply.finish("never shown")
        self.assertEqual(self.api.calls, [])
        self.assertEqual(len(self.sleeps), 3)
        self.assertIn("telegram_reply_failed", logged.output[0])

    def test_a_retry_does_not_resend_what_already_reached_the_screen(self):
        final = "x" * (LIMIT + 10)
        # The first send goes through; the second (the spill-over message) fails once.
        self.api.fail = [None, TelegramError("sendMessage", "hiccup", code=500)]
        self.reply.finish(final)
        self.assertEqual(self.api.shown(), split_text(final))
        self.assertEqual(self.api.kinds(), ["send", "send"], "the first message was not sent twice")
        self.assertEqual(self.sleeps, [1.0])

    def test_finishing_with_the_streamed_text_edits_nothing(self):
        self.reply.feed("draft")
        self.reply.finish("draft")
        self.assertEqual(self.api.kinds(), ["send"])
        self.assertEqual(self.reply.sent, [[101, "draft"]])


# -- the Bot API over a fake opener -------------------------------------------

class BotApiTests(unittest.TestCase):
    def api(self, *answers):
        self.opener = FakeOpener(*answers)
        return BotApi(TOKEN, opener=self.opener)

    def last_request(self):
        request, timeout = self.opener.requests[-1]
        return request, json.loads(request.data.decode("utf-8")), timeout

    def test_requires_a_token_and_never_shows_it(self):
        with self.assertRaises(ValueError):
            BotApi("")
        with self.assertRaises(ValueError):
            BotApi(None)
        self.assertNotIn(TOKEN, repr(BotApi(TOKEN)))
        self.assertNotIn(TOKEN, str(BotApi(TOKEN)))

    def test_call_posts_json_to_the_fixed_host_and_returns_result(self):
        api = self.api(ok({"id": 7, "is_bot": True}))
        self.assertEqual(api.call("getMe"), {"id": 7, "is_bot": True})
        request, body, timeout = self.last_request()
        self.assertEqual(request.full_url, f"{API_BASE}/bot{TOKEN}/getMe")
        self.assertTrue(request.full_url.startswith("https://api.telegram.org/"))
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(body, {})
        self.assertEqual(timeout, 20.0)

    def test_call_passes_params_and_timeout(self):
        api = self.api(ok([]))
        api.call("getUpdates", {"offset": 5, "timeout": 50}, timeout=55.0)
        _, body, timeout = self.last_request()
        self.assertEqual(body, {"offset": 5, "timeout": 50})
        self.assertEqual(timeout, 55.0)

    def test_refusal_carries_telegrams_code_description_and_retry_after(self):
        api = self.api(refused("Too Many Requests: retry after 9", code=429, retry_after=9))
        with self.assertRaises(TelegramError) as caught:
            api.call("sendMessage", {"chat_id": CHAT, "text": "hi"})
        exc = caught.exception
        self.assertEqual((exc.method, exc.code, exc.retry_after), ("sendMessage", 429, 9.0))
        self.assertIn("Too Many Requests", exc.description)
        self.assertIn("sendMessage failed (429)", str(exc))

    def test_refusal_without_a_description_or_retry_is_still_an_error(self):
        api = self.api(json.dumps({"ok": False}).encode())
        with self.assertRaises(TelegramError) as caught:
            api.call("getMe")
        self.assertEqual((caught.exception.code, caught.exception.retry_after), (0, 0.0))
        self.assertEqual(caught.exception.description, "refused")

    def test_token_is_blanked_out_of_telegrams_own_description(self):
        api = self.api(refused(f"Bad Request: bad url /bot{TOKEN}/sendMessage", code=400))
        with self.assertRaises(TelegramError) as caught:
            api.call("sendMessage")
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn(TOKEN, caught.exception.description)
        self.assertIn("[token]", caught.exception.description)

    def test_http_error_with_a_body_is_read_as_telegrams_answer(self):
        body = refused("Unauthorized", code=401)
        err = urllib.error.HTTPError("https://x", 401, "Unauthorized", {}, io.BytesIO(body))
        api = self.api(err)
        with self.assertRaises(TelegramError) as caught:
            api.call("getMe")
        self.assertEqual(caught.exception.code, 401)
        self.assertEqual(caught.exception.description, "Unauthorized")

    def test_http_error_with_no_body_reports_the_status(self):
        for fp in (io.BytesIO(b""), None):
            api = self.api(urllib.error.HTTPError("https://x", 502, "Bad Gateway", {}, fp))
            with self.assertRaises(TelegramError) as caught:
                api.call("getMe")
            self.assertEqual(caught.exception.code, 502)
            self.assertEqual(caught.exception.description, "HTTP 502")

    def test_no_answer_at_all_is_code_zero_with_the_token_blanked(self):
        reason = OSError(f"cannot reach {API_BASE}/bot{TOKEN}/getMe")
        api = self.api(urllib.error.URLError(reason))
        with self.assertRaises(TelegramError) as caught:
            api.call("getMe")
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("no answer (OSError", caught.exception.description)
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_a_plain_socket_error_is_also_no_answer(self):
        api = self.api(TimeoutError("timed out"))
        with self.assertRaises(TelegramError) as caught:
            api.call("getUpdates")
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("TimeoutError", caught.exception.description)

    def test_non_json_answer_is_an_error_not_a_crash(self):
        for body in (b"<html>gateway</html>", b"\xff\xfe\x00broken"):
            api = self.api(body)
            with self.assertRaises(TelegramError) as caught:
                api.call("getMe")
            self.assertEqual(caught.exception.description, "the answer was not JSON")

    def test_a_json_answer_that_is_not_an_object_is_refused(self):
        api = self.api(b"[1, 2, 3]")
        with self.assertRaises(TelegramError) as caught:
            api.call("getMe")
        self.assertEqual(caught.exception.description, "refused")

    def test_send_message_returns_the_id_and_disables_previews(self):
        api = self.api(ok({"message_id": 555}))
        self.assertEqual(api.send_message(CHAT, "hello"), 555)
        request, body, _ = self.last_request()
        self.assertTrue(request.full_url.endswith("/sendMessage"))
        self.assertEqual(body, {"chat_id": CHAT, "text": "hello", "disable_web_page_preview": True})

    def test_send_message_includes_buttons_only_when_given(self):
        api = self.api(ok({"message_id": 1}), ok({"message_id": 2}))
        api.send_message(CHAT, "plain")
        self.assertNotIn("reply_markup", self.last_request()[1])
        buttons = keyboard([[("✅ Yes", "approve:1"), ("❌ No", "deny:1")]])
        api.send_message(CHAT, "Run `ls -la`?", reply_markup=buttons)
        self.assertEqual(self.last_request()[1]["reply_markup"], buttons)

    def test_send_message_without_an_id_in_the_answer_returns_zero(self):
        for result in ({}, None, {"message_id": None}):
            api = self.api(ok(result))
            self.assertEqual(api.send_message(CHAT, "hello"), 0)

    def test_edit_message_ignores_not_modified_but_raises_anything_else(self):
        api = self.api(refused("Bad Request: message is not modified", code=400),
                       refused("Bad Request: message to edit not found", code=400))
        api.edit_message(CHAT, 9, "same text")           # no exception
        request, body, _ = self.last_request()
        self.assertTrue(request.full_url.endswith("/editMessageText"))
        self.assertEqual(body, {"chat_id": CHAT, "message_id": 9, "text": "same text",
                                "disable_web_page_preview": True})
        with self.assertRaises(TelegramError):
            api.edit_message(CHAT, 9, "other text")

    def test_edit_message_can_clear_buttons(self):
        api = self.api(ok(True))
        api.edit_message(CHAT, 9, "Approved.", reply_markup=NO_BUTTONS)
        self.assertEqual(self.last_request()[1]["reply_markup"], {"inline_keyboard": []})

    def test_delete_typing_and_callback_answers_use_the_right_methods(self):
        api = self.api(ok(True), ok(True), ok(True))
        api.delete_message(CHAT, 3)
        self.assertEqual(self.last_request()[1], {"chat_id": CHAT, "message_id": 3})
        api.typing(CHAT)
        self.assertEqual(self.last_request()[1], {"chat_id": CHAT, "action": "typing"})
        api.answer_callback("cb-1", "Done " * 100, alert=True)
        request, body, _ = self.last_request()
        self.assertTrue(request.full_url.endswith("/answerCallbackQuery"))
        self.assertEqual(body["callback_query_id"], "cb-1")
        self.assertTrue(body["show_alert"])
        self.assertLessEqual(len(body["text"]), 190, "Telegram caps callback text at 200")

    def test_keyboard_builds_rows_of_inline_buttons(self):
        self.assertEqual(keyboard([[("A", "a"), ("B", "b")], [("C", "c")]]), {"inline_keyboard": [
            [{"text": "A", "callback_data": "a"}, {"text": "B", "callback_data": "b"}],
            [{"text": "C", "callback_data": "c"}]]})
        self.assertEqual(keyboard([]), {"inline_keyboard": []})


if __name__ == "__main__":
    unittest.main()
