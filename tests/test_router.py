"""Decision-layer tests: the credits table, the model router, extraction, and Auto rooms.

NO real provider is ever called and no real money is spent: brains are scripted fakes, the live balance
readers get a mocked opener, and everything lives in a throwaway folder.

Run:  python3 -m unittest tests.test_router -v
"""

import io
import json
import os
import stat
import time
import unittest
import urllib.error
from unittest import mock

from tests.test_crew import CrewRig, RecordingBrain
from tests.test_slice3 import FakeBrain
from tolkienai import paths
from tolkienai.brains import BrainError, BrainNotReady
from tolkienai.owner_settings import OwnerSettings, SettingsError
from tolkienai.router import CreditsError, CreditsTable, Router, extract, route_message
from tolkienai.router import credits as C
from tolkienai.router.rooms import RoomError

NOW = time.time()


def reply(**fields):
    return json.dumps(fields)


class Opener:
    """Stands in for urlopen: remembers the request, answers with a fixed JSON body (or raises)."""

    def __init__(self, body=None, error=None):
        self.body, self.error, self.requests = body, error, []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        if self.error:
            raise self.error
        return _Resp(json.dumps(self.body))


class _Resp:
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.text.encode()


def ledger_with(turns):
    """A usage snapshot holding these turns: (brain, est_cost_usd, seconds_ago)."""
    now = time.time()
    rows = [{"turn_id": f"t{i}", "brain": b, "est_cost_usd": cost,
             "at": time.strftime(C.STAMP, time.localtime(now - ago))} for i, (b, cost, ago) in enumerate(turns)]
    return {"sessions": {"s": {"turns": rows}}}


# ------------------------------------------------------------------------------------- the credits table
class LiveReaders(unittest.TestCase):
    def test_openrouter_balance_is_credits_minus_usage(self):
        op = Opener({"data": {"total_credits": 10, "total_usage": 3.5}})
        self.assertEqual(C.read_openrouter("k", op), 6.5)
        req = op.requests[0]
        self.assertEqual(req.full_url, "https://openrouter.ai/api/v1/credits")
        self.assertEqual(req.get_header("Authorization"), "Bearer k")

    def test_nanogpt_balance_is_a_post_with_the_key_header_and_no_body(self):
        op = Opener({"usd_balance": 4.2, "nano_balance": 99})
        self.assertEqual(C.read_nanogpt("k", op), 4.2)
        req = op.requests[0]
        self.assertEqual((req.get_method(), req.full_url), ("POST", "https://api.nano-gpt.com/api/check-balance"))
        self.assertEqual(req.get_header("X-api-key"), "k")
        self.assertFalse(req.data)

    def test_deepseek_uses_the_usd_entry_and_never_guesses_an_exchange_rate(self):
        usd = {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "110.00"},
                                                       {"currency": "USD", "total_balance": "7.25"}]}
        self.assertEqual(C.read_deepseek("k", Opener(usd)), 7.25)
        cny = {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "110.00"}]}
        with self.assertRaises(CreditsError) as caught:
            C.read_deepseek("k", Opener(cny))
        self.assertIn("exchange rate", str(caught.exception))

    def test_a_failed_read_is_an_error_not_a_zero(self):
        with self.assertRaises(CreditsError):
            C.read_openrouter("k", Opener(error=urllib.error.URLError("down")))
        with self.assertRaises(CreditsError):
            C.read_openrouter("k", Opener({"data": {"total_credits": "x", "total_usage": 1}}))


class TableTests(unittest.TestCase):
    def setUp(self):
        self.rig = CrewRig()
        self.table = CreditsTable(self.rig.dir / "credits.json")
        self.cfg = self.rig.cfg

    def view(self, pid, kind="openai-compatible", snapshot=None):
        return self.table.view(pid, kind=kind, cfg=self.cfg, snapshot=snapshot or {"sessions": {}}, now=NOW)

    def test_the_file_is_owner_only(self):
        self.table.set_entered("groq", 10)
        self.assertEqual(stat.S_IMODE(os.stat(self.table.path).st_mode), 0o600)

    def test_entered_balance_is_decremented_by_tracked_spend(self):
        self.cfg["brains"]["groq"]["pricing"] = {"input_per_mtok_usd": 1.0, "output_per_mtok_usd": 2.0}
        self.table.set_entered("groq", 10)
        snap = ledger_with([("groq", 1.5, -5), ("groq", 0.25, -1), ("grok", 9.0, -1),
                            ("groq", 4.0, 3600)])                 # the last is from BEFORE the entry: not counted
        v = self.view("groq", snapshot=snap)
        self.assertEqual((v["source"], v["balance_usd"], v["tracked_spend_usd"]), ("entered", 8.25, 1.75))

    def test_tracked_balance_is_a_ceiling_and_says_so(self):
        self.table.set_entered("groq", 10)
        self.cfg["brains"]["groq"]["pricing"] = {"input_per_mtok_usd": 1.0, "output_per_mtok_usd": 2.0}
        v = self.view("groq")
        self.assertTrue(v["ceiling"])
        self.assertIn("At most this much is left", v["note"])

    def test_with_no_confirmed_price_spend_is_unknown_never_zero(self):
        self.cfg["brains"]["groq"].pop("pricing", None)
        self.table.set_entered("groq", 10)
        v = self.view("groq", snapshot=ledger_with([("groq", 0.0, -1)]))
        self.assertIsNone(v["tracked_spend_usd"])
        self.assertFalse(v["price_confirmed"])
        self.assertEqual(v["balance_usd"], 10)
        self.assertIn("no confirmed price", v["note"])

    def test_a_live_reading_beats_an_entered_balance(self):
        self.table.set_entered("openrouter", 99)
        key = mock.Mock(get=lambda name: "k")
        res = self.table.refresh_live("openrouter", key, self.cfg,
                                      Opener({"data": {"total_credits": 5, "total_usage": 1}}))
        self.assertEqual(res, {"ok": True, "usd": 4.0})
        v = self.view("openrouter")
        self.assertEqual((v["source"], v["balance_usd"]), ("live", 4.0))

    def test_no_key_or_no_endpoint_is_unknown(self):
        self.assertFalse(self.table.refresh_live("openrouter", mock.Mock(get=lambda n: None), self.cfg)["ok"])
        self.assertFalse(self.table.refresh_live("groq", mock.Mock(get=lambda n: "k"), self.cfg)["ok"])
        v = self.view("groq")
        self.assertEqual((v["source"], v["balance_usd"]), ("none", None))

    def test_subscriptions_have_no_balance_and_cost_nothing_extra(self):
        v = self.view("claude", kind="cli-subscription")
        self.assertEqual((v["source"], v["balance_usd"]), ("subscription", None))
        self.assertIn("$0 marginal", v["note"])

    def test_bad_balances_are_refused(self):
        for bad in (-1, "ten", True, float("nan")):
            with self.assertRaises(CreditsError):
                self.table.set_entered("groq", bad)


# ------------------------------------------------------------------------------------------- the router
def entry(pid, kind="openai-compatible", state="ready", label=None):
    return {"id": pid, "label": label or pid.title(), "kind": kind, "state": state, "status": state,
            "detail": "" if state == "ready" else "not set up", "model": "m-" + pid}


class StubRegistry:
    entries = []

    def __init__(self, *a, **k):
        pass

    def list(self):
        return StubRegistry.entries

    def sync_brains(self, live):
        return []

    def ids(self):
        return [e["id"] for e in StubRegistry.entries]


class RouterRig(CrewRig):
    """A service whose free chooser is a scripted `gemini`, with these other brains to pick between."""

    def __init__(self, chooser_steps, others=("claude", "grok", "cheap"), entries=None):
        self.chooser = RecordingBrain(chooser_steps, name="gemini")
        brains = {"gemini": self.chooser}
        for name in others:
            brains[name] = RecordingBrain(["answered by " + name], name=name)
        super().__init__(brains=brains)
        self.cfg["brains"].setdefault("gemini", {})["pricing"] = {"input_per_mtok_usd": 0.0, "output_per_mtok_usd": 0.0}
        self.cfg["agent"]["default_brain"] = "gemini"
        for name in others:
            self.cfg["brains"].setdefault(name, {})
        self.credits = CreditsTable(self.dir / "credits.json")
        StubRegistry.entries = entries if entries is not None else [
            entry("claude", "cli-subscription"), entry("grok", label="Grok (xAI)"), entry("cheap")]
        self.agent.router = Router(self.agent, credits=self.credits)
        self.patch = mock.patch("tolkienai.router.router.ProviderRegistry", StubRegistry)
        self.patch.start()
        (paths.home_dir() / "settings.json").unlink(missing_ok=True)
        (paths.state_dir() / "router.json").unlink(missing_ok=True)
        self.agent.decision.settings_override = {"model_picking": True}     # off by default; these tests switch it on

    def price(self, pid, i, o):
        self.cfg["brains"][pid]["pricing"] = {"input_per_mtok_usd": i, "output_per_mtok_usd": o}

    def turn(self, text="please help", **kw):
        return self.agent.turn(session_id=kw.pop("session_id", "s1"), text=text, door_name="test_chat", **kw)

    def stop(self):
        self.patch.stop()


class RouterTests(unittest.TestCase):
    def rig(self, steps, **kw):
        r = RouterRig(steps, **kw)
        self.addCleanup(r.stop)
        return r

    def test_an_out_of_credits_provider_is_never_picked(self):
        r = self.rig([reply(difficulty="hard", pick="grok", reason="needs reasoning")], others=("claude", "grok", "cheap"))
        r.price("grok", 5.0, 15.0)
        r.credits.set_entered("grok", 0.0)
        r.price("cheap", 0.1, 0.2)
        r.credits.set_entered("cheap", 3.0)
        picked = r.agent.router.route("k", "prove a theorem")
        self.assertFalse(picked["routed"])                        # the model named grok, which is not a candidate
        rows = {x["id"]: x for x in picked["table"]}
        self.assertFalse(rows["grok"]["eligible"])
        self.assertIn("floor", rows["grok"]["skip"])
        self.assertNotIn("grok", r.chooser.seen[0]["texts"][0].split("Task")[0])   # it was never even offered

    def test_a_simple_task_picks_a_cheap_model(self):
        r = self.rig([reply(difficulty="simple", pick="cheap", reason="a small lookup")])
        r.price("grok", 5.0, 15.0)
        r.credits.set_entered("grok", 50)
        r.price("cheap", 0.1, 0.2)
        r.credits.set_entered("cheap", 5)
        picked = r.agent.router.route("k", "what is the capital of France")
        self.assertEqual((picked["routed"], picked["brain"], picked["difficulty"]), (True, "cheap", "simple"))
        self.assertIn("Picked Cheap", picked["line"])
        self.assertIn("balance you entered", picked["line"])
        self.assertIn("at most $5.00", picked["line"])

    def test_a_hard_task_picks_the_strong_model_the_credits_allow(self):
        r = self.rig([reply(difficulty="hard", pick="grok", reason="needs reasoning")])
        r.price("grok", 5.0, 15.0)
        r.credits.set_entered("grok", 4.2)
        r.price("cheap", 0.1, 0.2)
        r.credits.set_entered("cheap", 5)
        picked = r.agent.router.route("k", "design a distributed lock service")
        self.assertEqual(picked["brain"], "grok")
        self.assertIn("$4.20 left on Grok", picked["line"])
        self.assertIn("hard task", picked["line"])
        prompt = r.chooser.seen[0]["texts"][0]
        self.assertIn("id=grok", prompt)
        self.assertIn("id=cheap", prompt)

    def test_a_model_with_no_confirmed_price_is_never_a_candidate(self):
        r = self.rig([reply(difficulty="simple", pick="cheap", reason="x")])
        r.credits.set_entered("cheap", 100)                        # a balance, but no price: cost unknown
        r.credits.set_entered("grok", 100)
        picked = r.agent.router.route("k", "hi")
        rows = {x["id"]: x for x in picked["table"]}
        self.assertEqual(rows["cheap"]["cost_class"], "unknown")
        self.assertIn("never $0", rows["cheap"]["skip"])
        self.assertEqual(picked["brain"], "claude")                # only the subscription was left: the only option

    def test_an_owner_entered_price_makes_it_a_candidate(self):
        r = self.rig([reply(difficulty="simple", pick="cheap", reason="x")])
        r.credits.set_pricing("cheap", 0.1, 0.4)
        r.credits.set_entered("cheap", 20)
        rows = {x["id"]: x for x in r.agent.router.table(1.0)}
        self.assertTrue(rows["cheap"]["eligible"])

    def test_the_floor_is_respected_and_is_a_setting(self):
        r = self.rig([reply(difficulty="hard", pick="grok", reason="x")], entries=[entry("grok"), entry("cheap")])
        r.price("grok", 5.0, 15.0)
        r.credits.set_entered("grok", 4.2)
        r.price("cheap", 0.1, 0.2)
        r.credits.set_entered("cheap", 3)
        r.agent.decision.settings_override = {"model_picking": True, "floor_usd": 5.0}
        rows = {x["id"]: x for x in r.agent.router.route("k", "x")["table"]}
        self.assertFalse(rows["grok"]["eligible"])
        self.assertFalse(rows["cheap"]["eligible"])
        r2 = self.rig([reply(difficulty="hard", pick="grok", reason="x")], entries=[entry("grok"), entry("cheap")])
        r2.price("grok", 5.0, 15.0)
        r2.credits.set_entered("grok", 1.0)                         # exactly the default $1 floor: not above it
        self.assertFalse({x["id"]: x for x in r2.agent.router.table(1.0)}["grok"]["eligible"])

    def test_a_subscription_is_zero_marginal_and_a_recent_failure_rests_it(self):
        r = self.rig([], entries=[entry("claude", "cli-subscription")])
        row = r.agent.router.table(1.0)[0]
        self.assertEqual((row["cost_class"], row["eligible"], row["balance_usd"]), ("subscription", True, None))
        r.agent.router.note_failure("claude")                       # a 429 mid-task
        row = r.agent.router.table(1.0)[0]
        self.assertFalse(row["eligible"])
        self.assertIn("failed recently", row["skip"])

    def test_the_router_is_off_until_the_owner_switches_it_on(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="x")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        r.agent.decision.settings_override = None                    # the shipped defaults
        self.assertEqual(r.turn("hi").brain, "gemini")
        self.assertEqual(len(r.chooser.seen), 1)                     # just the answer: no routing call

    def test_the_pick_sticks_for_the_task_and_the_chooser_is_asked_once(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="fits a subscription"),
                      reply(difficulty="hard", pick="grok", reason="should never be asked")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        first = r.turn("one")
        second = r.turn("two")
        self.assertEqual((first.brain, second.brain), ("claude", "claude"))
        self.assertEqual(len(r.chooser.seen), 1)
        self.assertTrue(first.display_text.startswith("Picked Claude"))
        self.assertEqual(second.route_note, "")                    # said once, when it was picked

    def test_the_audit_log_records_the_pick_and_the_table(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="r")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        r.turn("one")
        rec = r.events("router_pick")[0]
        self.assertEqual(rec["picked"], "claude")
        self.assertEqual({row["id"] for row in rec["table"]}, {"claude", "cheap"})

    def test_a_pinned_brain_always_wins(self):
        r = self.rig([reply(difficulty="hard", pick="grok", reason="x")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        result = r.turn("hi", brain="cheap")
        self.assertEqual(result.brain, "cheap")
        self.assertEqual(r.chooser.seen, [])                       # the router was never even asked
        r.crew.bots.edit("chief", {"brain": "claude"})
        self.assertEqual(r.turn("hi", session_id="s2").brain, "claude")
        self.assertEqual(r.chooser.seen, [])

    def test_a_bot_with_a_preferred_brain_keeps_it_and_an_unpinned_bot_is_routed(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="r")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        pinned = r.bot("Pinny", "writes", brain="cheap")
        done, _ = r.do("write a line", bot=pinned)
        self.assertEqual(done["brain"], "cheap")
        self.assertEqual(r.chooser.seen, [])
        loose = r.bot("Loose", "researches")
        done, _ = r.do("research a line", bot=loose)
        self.assertEqual(done["brain"], "claude")
        self.assertIn("Picked Claude", done["route"])

    def test_no_free_model_means_the_router_is_off_and_the_default_brain_answers(self):
        r = self.rig([], entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        del r.agent.brains["gemini"]                                 # no Gemini key: no chooser
        r.agent.brains["claude"].steps = ["from the default"]
        r.cfg["agent"]["default_brain"] = "claude"
        result = r.turn("hello")
        self.assertEqual((result.brain, result.text, result.route_note), ("claude", "from the default", ""))
        self.assertEqual(r.events("router_pick"), [])

    def test_a_chooser_that_is_down_or_babbles_turns_the_router_off_without_an_error(self):
        for steps in ([BrainError("rate limited")], ["not json at all"], [reply(pick="nope", difficulty="hard")]):
            r = self.rig(steps, entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
            result = r.turn("hello")
            self.assertEqual(result.brain, "gemini")                 # the default brain answered
            self.assertEqual(result.route_note, "")

    def test_a_chooser_that_is_not_confirmed_free_is_never_used(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="x")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        r.cfg["brains"]["gemini"].pop("pricing")
        brain, why = r.agent.decision.chooser()
        self.assertIsNone(brain)
        self.assertIn("no confirmed free price", why)

    def test_each_decision_type_has_its_own_switch(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="x")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        r.agent.decision.settings_override = {"model_picking": False}
        self.assertEqual(r.turn("hi").brain, "gemini")
        self.assertEqual(len(r.chooser.seen), 1)                    # only the answer itself: no routing call
        self.assertEqual(r.chooser.seen[0]["texts"], ["hi"])
        self.assertTrue(r.agent.decision.enabled("extraction"))

    def test_a_picked_brain_that_fails_is_rested_and_the_backup_rules_still_apply(self):
        r = self.rig([reply(difficulty="simple", pick="claude", reason="x")],
                     entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        r.agent.brains["claude"].steps = [BrainNotReady("429: weekly limit")]
        result = r.turn("hi")
        self.assertEqual(result.brain, "gemini")                    # the backup answered
        rows = {x["id"]: x for x in r.agent.router.table(1.0)}
        self.assertFalse(rows["claude"]["eligible"])

    def test_a_pinned_brains_failure_is_also_rested_not_just_a_routed_pick(self):
        # The crew hands a bot's own pinned brain straight to `turn(brain=...)`, bypassing the router
        # entirely -- but a failure there must still rest the brain, so a `limit_reset` routine for it
        # (Crew._limit_active) can see the limit instead of never hearing about it.
        r = self.rig([], entries=[entry("claude", "cli-subscription"), entry("cheap", "cli-subscription")])
        r.agent.brains["claude"].steps = [BrainNotReady("429: weekly limit")]
        result = r.turn("hi", brain="claude")
        self.assertEqual(result.brain, "gemini")                    # the backup answered; claude never asked
        # the router's own pick path was never consulted (brain was pinned straight into `turn`)
        self.assertEqual(r.events("router_pick") + r.events("router_off"), [])
        rows = {x["id"]: x for x in r.agent.router.table(1.0)}
        self.assertFalse(rows["claude"]["eligible"])
        self.assertIn("resting until", rows["claude"]["skip"])

    def test_limited_reports_the_real_reset_time_and_clears_itself(self):
        r = self.rig([], entries=[entry("claude", "cli-subscription")])
        self.assertIsNone(r.agent.router.limited("claude"))
        failed_at = r.agent.router.now()
        r.agent.router.note_failure("claude")
        state = r.agent.router.limited("claude")
        self.assertIsNotNone(state)
        self.assertAlmostEqual(state["since"], failed_at, delta=1)
        self.assertAlmostEqual(state["resets_at"], failed_at + 1800, delta=1)
        rows = {x["id"]: x for x in r.agent.router.table(1.0)}
        self.assertEqual(rows["claude"]["resets_at"], state["resets_at"])
        r.agent.router.now = lambda: failed_at + 1801                # the window has passed
        self.assertIsNone(r.agent.router.limited("claude"))


# ----------------------------------------------------------------------------------------- extraction
class ExtractionTests(unittest.TestCase):
    def rig(self, steps):
        r = RouterRig(steps, others=())
        self.addCleanup(r.stop)
        return r

    def test_it_pulls_a_task_a_date_and_a_decision_with_the_right_shape(self):
        text = "We decided to ship on the new schema. Please send Dana the invoice by Friday."
        r = self.rig([reply(items=[
            {"kind": "decision", "value": "ship on the new schema", "confidence": 0.9, "message_id": "m1",
             "quote": "We decided to ship on the new schema"},
            {"kind": "task", "value": "Send Dana the invoice", "confidence": 0.95, "message_id": "m1",
             "quote": "send Dana the invoice by Friday"},
            {"kind": "date", "value": "Friday", "confidence": 0.8, "message_id": "m1", "quote": "by Friday",
             "iso": "2026-11-27"}])])
        out = extract(r.agent.decision, text, today=__import__("datetime").date(2026, 11, 23))
        self.assertTrue(out["ok"])
        kinds = [i["kind"] for i in out["items"]]
        self.assertEqual(kinds, ["decision", "task", "date"])
        task = out["items"][1]
        self.assertEqual(set(task), {"kind", "value", "confidence", "source"})
        self.assertEqual(task["source"], {"message_id": "m1", "quote": "send Dana the invoice by Friday"})
        self.assertEqual(out["items"][2]["iso"], "2026-11-27")
        self.assertIn("2026-11-23", r.chooser.seen[0]["texts"][0])   # today's date went in, for relative dates

    def test_a_result_that_quotes_words_not_in_the_message_is_dropped(self):
        r = self.rig([reply(items=[{"kind": "task", "value": "Wire the money", "confidence": 1.0,
                                    "message_id": "m1", "quote": "wire the money to the account"}])])
        out = extract(r.agent.decision, "Lunch on Tuesday?")
        self.assertEqual(out["items"], [])
        self.assertIn("dropped", out["note"])

    def test_a_bad_date_and_a_wild_confidence_are_cleaned(self):
        r = self.rig([reply(items=[{"kind": "date", "value": "soon", "confidence": 7, "message_id": "m1",
                                    "quote": "soon", "iso": "2026-13-99"}])])
        item = extract(r.agent.decision, "see you soon")["items"][0]
        self.assertEqual(item["confidence"], 1.0)
        self.assertNotIn("iso", item)

    def test_off_or_unreachable_extracts_nothing_and_says_why(self):
        r = self.rig([BrainError("down")])
        out = extract(r.agent.decision, "call Dana tomorrow")
        self.assertFalse(out["ok"])
        self.assertEqual(out["items"], [])
        r.agent.decision.settings_override = {"extraction": False}
        self.assertIn("switched off", extract(r.agent.decision, "x")["note"])

    def test_task_creation_is_the_first_consumer_and_only_the_sure_ones_are_created(self):
        r = self.rig([reply(items=[
            {"kind": "task", "value": "Send Dana the invoice", "confidence": 0.9, "message_id": "m1", "quote": "send Dana the invoice"},
            {"kind": "task", "value": "Maybe tidy the garage", "confidence": 0.3, "message_id": "m1", "quote": "tidy the garage"}])])
        text = "Remember to send Dana the invoice, and maybe tidy the garage."
        shown = r.crew.tasks_from_message(text)
        self.assertEqual((len(shown["items"]), shown["created"]), (2, []))     # by default it only shows
        r.chooser.steps = [r.chooser.steps and None or reply(items=[
            {"kind": "task", "value": "Send Dana the invoice", "confidence": 0.9, "message_id": "m1", "quote": "send Dana the invoice"},
            {"kind": "task", "value": "Maybe tidy the garage", "confidence": 0.3, "message_id": "m1", "quote": "tidy the garage"}])]
        made = r.crew.tasks_from_message(text, create=True)
        self.assertEqual([c["task"]["text"] for c in made["created"]], ["Send Dana the invoice"])
        self.assertIn("not sure enough", made["skipped"][0]["why"])


# ------------------------------------------------------------------------------------------------ rooms
class RoomTests(unittest.TestCase):
    def rig(self, steps, mode="auto"):
        r = RouterRig(steps, others=())
        self.addCleanup(r.stop)
        self.wren = r.bot("Wren", "drafts blog posts and writes copy")
        self.rex = r.bot("Rex", "reviews code and fixes bugs")
        self.room = r.crew.rooms.add(name="Studio", members=[self.wren["id"], self.rex["id"]], mode=mode,
                                     known={b["id"] for b in r.crew.bots.list()})
        return r

    def route(self, r, text):
        return route_message(r.crew.rooms.get("studio"), text, r.crew, r.agent.decision)

    def test_an_unaddressed_message_goes_to_the_fitting_bot_in_an_auto_room(self):
        r = self.rig([reply(bot=self.rex["id"] if False else "rex", confidence=0.9, reason="it is a code bug")])
        out = self.route(r, "the login page throws a null pointer")
        self.assertEqual((out["bot"], out["how"]), ("rex", "auto"))
        self.assertIn("auto pick", out["why"])

    def test_unsure_the_chief_answers(self):
        for steps in ([reply(bot="none", confidence=0.2, reason="unclear")],
                      [reply(bot="rex", confidence=0.3, reason="meh")],
                      [reply(bot="ghost", confidence=0.99, reason="not here")]):
            r = self.rig(steps)
            out = self.route(r, "so what do we think about lunch")
            self.assertEqual((out["bot"], out["how"]), ("chief", "lead"))

    def test_unreachable_the_chief_answers(self):
        r = self.rig([BrainError("down")])
        out = self.route(r, "anything")
        self.assertEqual((out["bot"], out["how"]), ("chief", "lead"))
        self.assertIn("unavailable", out["why"])
        del r.agent.brains["gemini"]
        self.assertEqual(self.route(r, "anything")["bot"], "chief")

    def test_an_at_mention_beats_the_auto_pick_and_never_asks_the_model(self):
        r = self.rig([reply(bot="rex", confidence=0.99, reason="would pick rex")])
        out = self.route(r, "@wren the login page throws a null pointer")
        self.assertEqual((out["bot"], out["how"]), ("wren", "mention"))
        self.assertEqual(r.chooser.seen, [])
        out = self.route(r, "ask Rex to draft a blog post")
        self.assertEqual((out["bot"], out["how"]), ("rex", "mention"))      # named: even against its role

    def test_slash_task_is_explicit_routing_and_wins(self):
        r = self.rig([reply(bot="rex", confidence=0.99, reason="x")])
        out = self.route(r, "/task write the blog post about spring")
        self.assertEqual(out["how"], "task")
        self.assertEqual(out["bot"], "wren")
        self.assertEqual(r.chooser.seen, [])

    def test_a_manual_room_never_auto_picks_and_a_bot_outside_the_room_does_not_answer(self):
        r = self.rig([reply(bot="rex", confidence=0.99, reason="x")], mode="manual")
        out = self.route(r, "the login page throws a null pointer")
        self.assertEqual((out["bot"], out["how"]), ("chief", "lead"))
        self.assertEqual(r.chooser.seen, [])
        out_of_room = r.bot("Ivy", "plans trips")
        out = self.route(r, "@ivy plan a trip")
        self.assertEqual((out["bot"], out["how"]), ("chief", "lead"))
        self.assertIn("not in this room", out["why"])
        self.assertEqual(out_of_room["id"], "ivy")

    def test_room_picking_can_be_switched_off(self):
        r = self.rig([reply(bot="rex", confidence=0.99, reason="x")])
        r.agent.decision.settings_override = {"model_picking": True, "room_picking": False}
        self.assertEqual(self.route(r, "a bug")["how"], "lead")
        self.assertEqual(r.chooser.seen, [])

    def test_rooms_default_to_manual_the_lead_is_the_chief_and_the_store_is_validated(self):
        r = self.rig([])
        made = r.crew.rooms.add(name="Quiet", members=[], known=set())
        self.assertEqual((made["mode"], made["lead"]), ("manual", "chief"))
        known = {b["id"] for b in r.crew.bots.list()}
        with self.assertRaises(RoomError):
            r.crew.rooms.add(name="Bad", members=["ghost"], known=known)
        with self.assertRaises(RoomError):
            r.crew.rooms.edit("quiet", {"lead": "wren"}, known=known)
        with self.assertRaises(RoomError):
            r.crew.rooms.edit("quiet", {"mode": "sometimes"}, known=known)
        self.assertEqual(r.crew.rooms.edit("quiet", {"mode": "auto"}, known=known)["mode"], "auto")

    def test_a_picked_bot_gets_the_message_as_a_task_and_the_lead_gets_nothing_queued(self):
        r = self.rig([reply(bot="rex", confidence=0.9, reason="a bug"), reply(bot="none", confidence=0.1, reason="?")])
        out = r.crew.room_message("studio", "the login page throws a null pointer", by="test", door="test")
        self.assertEqual((out["answered_by"], out["task"]["bot"]), ("rex", "rex"))
        out = r.crew.room_message("studio", "good morning all", by="test", door="test")
        self.assertEqual((out["answered_by"], out["task"]), ("chief", None))
        self.assertEqual(len(r.events("room_message_routed")), 2)


# ------------------------------------------------------------------ settings, and the owner-only routes
class SettingsAndRoutes(unittest.TestCase):
    def setUp(self):
        self.r = RouterRig([], others=())
        self.addCleanup(self.r.stop)
        self.s = OwnerSettings(self.r.dir)

    def save(self, **changes):
        return self.s.save("decision", changes, agent=self.r.agent)

    def test_defaults_and_each_toggle_are_separate(self):
        d = self.s.all()["decision"]
        self.assertEqual((d["chooser"], d["alternate"], d["floor_usd"]), ("gemini", "", 1.0))
        self.assertEqual((d["model_picking"], d["room_picking"], d["extraction"]), (False, True, True))
        out = self.save(room_picking=False)
        self.assertEqual((out["room_picking"], out["model_picking"], out["extraction"]), (False, False, True))
        self.assertEqual(self.save(model_picking=True)["model_picking"], True)

    def test_the_chooser_must_be_a_confirmed_free_configured_brain(self):
        self.r.cfg["brains"].setdefault("groq", {})
        with self.assertRaises(SettingsError) as caught:
            self.save(alternate="groq")
        self.assertIn("never makes a paid call", str(caught.exception))
        self.r.cfg["brains"]["groq"]["pricing"] = {"input_per_mtok_usd": 0.0, "output_per_mtok_usd": 0.0}
        self.assertEqual(self.save(alternate="groq")["alternate"], "groq")
        with self.assertRaises(SettingsError):
            self.save(chooser="nonesuch")
        with self.assertRaises(SettingsError):
            self.save(floor_usd=-3)
        with self.assertRaises(SettingsError):
            self.save(extraction="yes")

    def test_credits_are_owner_only_and_never_logged_as_amounts(self):
        self.r.pair(capabilities=["status", "chat"])                        # a device WITHOUT the approvals capability
        self.assertEqual(self.r.call("GET", "/api/v1/credits").status, 403)
        self.assertEqual(self.r.call("PUT", "/api/v1/credits/groq", {"balance_usd": 10}).status, 403)
        self.assertEqual(self.r.call("GET", "/api/v1/settings/decision").status, 403)
        self.assertEqual(self.r.call("GET", "/api/v1/credits", token=None).status, 401)
        self.r.pair(name="Owner phone", capabilities=["status", "chat", "approvals"])
        ok = self.r.call("PUT", "/api/v1/credits/groq", {"balance_usd": 10})
        self.assertEqual(ok.status, 200)
        row = next(c for c in ok.json()["credits"] if c["provider"] == "groq")
        self.assertEqual((row["source"], row["balance_usd"]), ("entered", 10))
        rec = self.r.events("credits_changed")[0]
        self.assertEqual(rec["provider"], "groq")
        self.assertNotIn(10, [v for k, v in rec.items() if k not in ("seq", "v")])     # the amount is not in the log

    def test_a_balance_never_shows_in_the_ordinary_settings_or_provider_views(self):
        self.r.pair(name="Owner phone", capabilities=["status", "chat", "approvals"])
        self.r.call("PUT", "/api/v1/credits/groq", {"balance_usd": 1234.5})
        for path in ("/api/v1/settings", "/api/v1/providers", "/api/v1/settings/decision", "/api/v1/bots"):
            self.assertNotIn("1234.5", self.r.call("GET", path).text if hasattr(self.r.call("GET", path), "text")
                             else json.dumps(self.r.call("GET", path).json()), path)

    def test_extract_and_rooms_routes(self):
        self.r.pair(name="Owner phone", capabilities=["status", "chat", "approvals"])
        self.r.chooser.steps = [reply(items=[{"kind": "task", "value": "Call Dana", "confidence": 0.9,
                                              "message_id": "m1", "quote": "call Dana"}])]
        resp = self.r.call("POST", "/api/v1/extract", {"text": "Please call Dana tomorrow"})
        got = resp.json()
        self.assertEqual(got["items"][0]["value"], "Call Dana")
        made = self.r.call("POST", "/api/v1/rooms", {"name": "Den", "members": [], "mode": "auto"})
        self.assertEqual(made.json()["room"]["mode"], "auto")
        self.r.chooser.steps = [BrainError("down")]
        said = self.r.call("POST", "/api/v1/rooms/den/messages", {"text": "hello"}).json()
        self.assertEqual((said["answered_by"], said["how"]), ("chief", "lead"))
        self.assertEqual(self.r.call("DELETE", "/api/v1/rooms/den").status, 200)


if __name__ == "__main__":
    unittest.main()
