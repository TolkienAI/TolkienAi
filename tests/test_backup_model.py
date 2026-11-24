"""Backup-model slice tests: failover ONCE, and only when the chosen brain failed before it produced anything.

NO real provider is ever called. Brains are scripted fakes; the one HTTP check points at a closed local port.

Run:  python3 -m unittest tests.test_backup_model -v
"""

import copy
import unittest

from tests.test_providers import PLACEHOLDER, secrets_with
from tests.test_slice3 import FakeBrain, Rig
from tolkienai import config as config_mod, paths
from tolkienai.brains import BrainError, BrainNotReady, Completed, Delta, Usage
from tolkienai.brains.gemini import GeminiBrain
from tolkienai.brains.openai_compat import GrokBrain
from tolkienai.brains.providers import resolve_backup

NOT_SIGNED_IN = BrainNotReady("not signed in", "run: claude auth login")


class Partial(FakeBrain):
    """Says something, then dies: the work exists, so it must never be retried."""

    def __init__(self, error, **kw):
        super().__init__(**kw)
        self.error = error

    def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
        self.calls += 1
        yield Delta("half an answer")
        raise self.error


def rig(primary, backup, backup_cfg=None, extra=None):
    (paths.home_dir() / "settings.json").unlink(missing_ok=True)   # the owner's saved choices never leak between tests
    brains = {"claude": primary, "gemini": backup}
    brains.update(extra or {})
    r = Rig(brains=brains)
    r.cfg["agent"]["default_brain"] = "claude"
    if backup_cfg is not None:
        r.cfg["agent"]["backup"] = backup_cfg
    return r


def turn(r, **kw):
    return r.agent.turn(session_id="s1", text="hello", door_name="test_chat", **kw)


class Failover(unittest.TestCase):
    def test_primary_fails_before_start_and_the_backup_answers(self):
        primary = FakeBrain([NOT_SIGNED_IN], name="claude")
        backup = FakeBrain(["from the backup"], name="gemini")
        r = rig(primary, backup)
        seen = []
        result = turn(r, on_delta=seen.append)
        self.assertEqual((primary.calls, backup.calls), (1, 1))
        self.assertEqual(result.brain, "gemini")
        self.assertTrue(result.display_text.startswith("Answered by Fake gemini — Fake claude was down"))
        self.assertEqual(result.text, "from the backup")           # .text stays the brain's own words (/compress, tasks)
        self.assertIn("Answered by", seen[0])                    # a streaming door sees the banner first
        self.assertEqual(seen[-1], "from the backup")
        self.assertEqual(result.failover["primary"], "claude")
        self.assertEqual(result.failover["backup"], "gemini")
        self.assertEqual(result.failover["outcome"], "backup answered")
        self.assertIn("not signed in", result.failover["error"])
        self.assertIn("backup", result.note)

    def test_the_stored_conversation_keeps_the_brains_own_words_and_the_backups_name(self):
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), FakeBrain(["plain reply"], name="gemini"))
        turn(r)
        messages = r.agent.sessions.get("s1")["messages"]
        self.assertEqual(messages[-1]["text"], "plain reply")     # no banner in the history the brain re-reads
        self.assertEqual(messages[-1]["brain"], "gemini")

    def test_the_failover_is_in_the_audit_log(self):
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), FakeBrain(["x"], name="gemini"))
        turn(r)
        (record,) = r.events("brain_failover")
        self.assertEqual((record["primary"], record["backup"], record["outcome"]), ("claude", "gemini", "backup answered"))
        self.assertIn("not signed in", record["error"])
        self.assertTrue(r.audit.verify()[0])

    def test_backup_also_fails_before_start_both_failures_are_named_and_the_turn_fails(self):
        primary = FakeBrain([NOT_SIGNED_IN], name="claude")
        backup = FakeBrain([BrainNotReady("no key", "add GEMINI_API_KEY")], name="gemini")
        r = rig(primary, backup)
        with self.assertRaises(BrainError) as caught:
            turn(r)
        message = str(caught.exception)
        self.assertIn("Fake claude failed: not signed in", message)
        self.assertIn("Backup Fake gemini failed: no key", message)
        self.assertEqual((primary.calls, backup.calls), (1, 1))     # exactly one backup attempt, no chain
        (record,) = r.events("brain_failover")
        self.assertEqual(record["outcome"], "backup failed")

    def test_a_third_brain_is_never_tried(self):
        third = FakeBrain(["never"], name="chatgpt")
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), FakeBrain([NOT_SIGNED_IN], name="gemini"),
                extra={"chatgpt": third})
        with self.assertRaises(BrainError):
            turn(r)
        self.assertEqual(third.calls, 0)

    def test_a_failure_after_output_is_not_retried_even_if_the_brain_claims_pre_start(self):
        backup = FakeBrain(["never"], name="gemini")
        r = rig(Partial(BrainNotReady("sign-in rejected"), name="claude"), backup)
        with self.assertRaises(BrainError):
            turn(r)
        self.assertEqual(backup.calls, 0)

    def test_a_mid_turn_failure_that_says_so_is_not_retried(self):
        backup = FakeBrain(["never"], name="gemini")
        r = rig(Partial(BrainError("stopped answering mid-reply"), name="claude"), backup)
        with self.assertRaises(BrainError):
            turn(r)
        self.assertEqual(backup.calls, 0)

    def test_a_brain_that_does_not_say_when_it_failed_is_not_retried(self):
        backup = FakeBrain(["never"], name="gemini")
        r = rig(FakeBrain([BrainError("something broke")], name="claude"), backup)
        with self.assertRaises(BrainError):
            turn(r)
        self.assertEqual(backup.calls, 0)

    def test_a_failure_after_a_tool_round_is_not_retried(self):
        backup = FakeBrain(["never"], name="gemini")
        primary = FakeBrain([[("list_files", {"path": "."})], NOT_SIGNED_IN], name="claude")
        r = rig(primary, backup)
        with self.assertRaises(BrainError):
            turn(r)
        self.assertEqual((primary.calls, backup.calls), (2, 0))

    def test_backup_switched_off_means_no_retry(self):
        backup = FakeBrain(["never"], name="gemini")
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), backup,
                {"enabled": False, "provider": "gemini", "model": ""})
        with self.assertRaises(BrainNotReady):
            turn(r)
        self.assertEqual(backup.calls, 0)
        self.assertEqual(r.events("brain_failover"), [])

    def test_nothing_picked_means_the_gemini_free_tier_is_the_backup(self):
        self.assertEqual(resolve_backup({"agent": {"backup": {"enabled": True, "provider": "", "model": ""}}}),
                         {"enabled": True, "provider": "gemini", "model": "", "picked": False})
        backup = FakeBrain(["gemini answers"], name="gemini")
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), backup, {"enabled": True, "provider": "", "model": ""})
        self.assertEqual(turn(r).brain, "gemini")
        self.assertEqual(backup.calls, 1)

    def test_a_picked_backup_is_used_instead_of_the_default(self):
        picked, default = FakeBrain(["chatgpt answers"], name="chatgpt"), FakeBrain(["no"], name="gemini")
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), default,
                {"enabled": True, "provider": "chatgpt", "model": ""}, extra={"chatgpt": picked})
        self.assertEqual(turn(r).brain, "chatgpt")
        self.assertEqual(default.calls, 0)

    def test_the_backup_is_never_the_brain_that_just_failed(self):
        r = rig(FakeBrain(["x"], name="claude"), FakeBrain([NOT_SIGNED_IN], name="gemini"))
        r.cfg["agent"]["default_brain"] = "gemini"
        with self.assertRaises(BrainNotReady):          # default backup is gemini, which is the one that failed
            turn(r)

    def test_an_abliterated_primary_is_never_backed_up_elsewhere(self):
        backup = FakeBrain(["never"], name="gemini")
        wild = FakeBrain([NOT_SIGNED_IN], name="wild", kind="abliterated")
        r = rig(FakeBrain(name="claude"), backup, extra={"wild": wild})
        self.assertEqual(r.agent.backup_for(wild)[0], None)
        self.assertIsNotNone(r.agent.backup_for(r.agent.brains["claude"])[0])

    def test_a_good_primary_never_touches_the_backup(self):
        backup = FakeBrain(["never"], name="gemini")
        r = rig(FakeBrain(["fine"], name="claude"), backup)
        result = turn(r)
        self.assertEqual((result.brain, result.text, result.failover), ("claude", "fine", None))
        self.assertEqual(backup.calls, 0)

    def test_the_web_reply_carries_the_failover(self):
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), FakeBrain(["web backup"], name="gemini"))
        r.pair()
        body = r.call("POST", "/api/v1/chat", {"text": "hi", "session_id": "web-1"}).json()
        self.assertEqual(body["failover"]["backup"], "gemini")
        self.assertIn("Answered by", body["text"])


class NoToolsOnTheBackup(unittest.TestCase):
    def test_a_backup_that_cannot_call_tools_gets_a_prompt_with_no_tool_rails(self):
        seen = {}

        class Plain(FakeBrain):
            supports_tools = False

            def send(self, messages, system, tools=None, *, reasoning="medium", fast=False):
                seen["system"], seen["tools"] = system, tools
                yield from super().send(messages, system)

        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), Plain(["ok"], name="gemini"))
        r.agent.standing = lambda bot_id, text, narrowed: ("be kind", {"notes": ["a note"]})
        self.assertEqual(turn(r).brain, "gemini")
        self.assertIsNone(seen["tools"])
        self.assertNotEqual(seen["system"], r.agent.system_with_tools)
        self.assertTrue(seen["system"].startswith(r.agent.system), "the plain prompt, not the tool prompt")
        self.assertIn("be kind", seen["system"])                    # the owner's standing context is kept


class SwitchedOffBrains(unittest.TestCase):
    def test_a_brain_switched_off_in_the_config_is_never_the_backup(self):
        r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), FakeBrain(["x"], name="gemini"),
                {"enabled": True, "provider": "kimi", "model": ""})
        r.cfg["brains"]["kimi"] = {"enabled": False, "kind": "standard"}
        self.assertEqual(r.agent.backup_for(r.agent.brains["claude"])[0], None)
        with self.assertRaises(BrainNotReady):
            turn(r)


class BrainsReportWhenTheyFailed(unittest.TestCase):
    def test_no_key_is_before_output(self):
        brain = GeminiBrain("gemini", {"api_base": "http://127.0.0.1:1"}, secrets_with())
        with self.assertRaises(BrainNotReady) as caught:
            list(brain.send([], "sys"))
        self.assertTrue(caught.exception.before_output)

    def test_connection_refused_is_before_output(self):
        brain = GrokBrain("grok", {"base_url": "http://127.0.0.1:1/v1", "model": "m"},
                          secrets_with(XAI_API_KEY=PLACEHOLDER))
        from tolkienai.brains import Message
        with self.assertRaises(BrainError) as caught:
            list(brain.send([Message("user", "hi")], ""))
        self.assertTrue(caught.exception.before_output)

    def test_a_plain_brain_error_defaults_to_not_before_output(self):
        self.assertFalse(BrainError("x").before_output)
        self.assertTrue(BrainNotReady("x").before_output)


class ConfigShape(unittest.TestCase):
    def cfg(self, **backup):
        cfg = config_mod.load_config(user_file=None) if False else config_mod.load_config()
        cfg = copy.deepcopy(cfg)
        cfg["agent"]["backup"] = backup
        return cfg

    def test_the_shipped_default_validates(self):
        config_mod.validate(self.cfg(enabled=True, provider="", model=""))

    def test_a_real_provider_and_model_validate(self):
        config_mod.validate(self.cfg(enabled=True, provider="gemini", model="gemini-flash-lite-latest"))
        config_mod.validate(self.cfg(enabled=True, provider="grok", model="grok-4"))     # a catalog entry, not in brains
        config_mod.validate(self.cfg(enabled=False, provider="claude", model=""))

    def test_a_provider_that_names_nothing_real_is_rejected(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.validate(self.cfg(enabled=True, provider="skynet", model=""))

    def test_a_model_the_provider_does_not_offer_is_rejected(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.validate(self.cfg(enabled=True, provider="gemini", model="gemini-99-ultra"))
        with self.assertRaises(config_mod.ConfigError):
            config_mod.validate(self.cfg(enabled=True, provider="", model="gemini-flash-latest"))

    def test_odd_shapes_are_rejected(self):
        for bad in ({"enabled": "yes"}, {"provider": 3}, {"enabled": True, "extra": 1}):
            with self.assertRaises(config_mod.ConfigError, msg=str(bad)):
                config_mod.validate(self.cfg(**bad))

    def test_an_abliterated_brain_cannot_be_the_backup(self):
        cfg = self.cfg(enabled=True, provider="wild", model="")
        cfg["brains"]["wild"] = {"enabled": True, "kind": "abliterated", "label": "w"}
        with self.assertRaises(config_mod.ConfigError):
            config_mod.validate(cfg)


class SettingsApi(unittest.TestCase):
    def tearDown(self):
        (paths.home_dir() / "settings.json").unlink(missing_ok=True)

    def setUp(self):
        self.r = rig(FakeBrain([NOT_SIGNED_IN], name="claude"), FakeBrain(["g"], name="gemini"))
        self.r.pair()

    def test_get_shows_the_default_and_what_can_be_picked(self):
        body = self.r.call("GET", "/api/v1/settings/backup-model").json()["backup_model"]
        self.assertEqual((body["enabled"], body["provider"], body["picked"], body["default"]),
                         (True, "gemini", False, "gemini"))
        ids = {p["id"] for p in body["providers"]}
        self.assertTrue({"gemini", "claude", "grok", "kimi"} <= ids)
        gemini = next(p for p in body["providers"] if p["id"] == "gemini")
        self.assertIn("gemini-flash-lite-latest", gemini["models"])

    def test_put_picks_a_provider_and_it_takes_effect_at_once(self):
        r = self.r
        done = r.call("PUT", "/api/v1/settings/backup-model", {"provider": "chatgpt", "enabled": True})
        self.assertEqual(done.status, 200, done.body)
        view = done.json()["backup_model"]
        self.assertEqual((view["provider"], view["picked"]), ("chatgpt", True))
        self.assertEqual(r.agent.cfg["agent"]["backup"]["provider"], "chatgpt")
        self.assertTrue(r.events("settings_changed"))

    def test_put_can_pick_a_model_and_switch_off(self):
        r = self.r
        r.call("PUT", "/api/v1/settings/backup-model", {"provider": "gemini", "model": "gemini-flash-lite-latest"})
        self.assertEqual(r.agent.cfg["agent"]["backup"]["model"], "gemini-flash-lite-latest")
        r.call("PUT", "/api/v1/settings/backup-model", {"enabled": False})
        self.assertFalse(r.agent.cfg["agent"]["backup"]["enabled"])
        self.assertEqual(r.agent.cfg["agent"]["backup"]["model"], "gemini-flash-lite-latest")   # the pick is kept
        with self.assertRaises(BrainNotReady):
            turn(r)                                                  # off means no retry

    def test_changing_provider_resets_the_model(self):
        r = self.r
        r.call("PUT", "/api/v1/settings/backup-model", {"provider": "gemini", "model": "gemini-flash-lite-latest"})
        r.call("PUT", "/api/v1/settings/backup-model", {"provider": "grok"})
        self.assertEqual(r.agent.cfg["agent"]["backup"]["model"], "")

    def test_put_rejects_what_is_not_real(self):
        for body in ({"provider": "skynet"}, {"provider": "gemini", "model": "nope"}, {"enabled": "maybe"},
                     {"colour": "red"}):
            done = self.r.call("PUT", "/api/v1/settings/backup-model", body)
            self.assertEqual(done.status, 400, (body, done.body))
        self.assertEqual(self.r.agent.cfg["agent"]["backup"]["provider"], "")

    def test_null_goes_back_to_the_configured_value(self):
        r = self.r
        r.call("PUT", "/api/v1/settings/backup-model", {"provider": "chatgpt"})
        r.call("PUT", "/api/v1/settings/backup-model", {"provider": None, "model": None})
        self.assertEqual(r.agent.cfg["agent"]["backup"]["provider"], "")

    def test_needs_a_paired_device(self):
        self.assertEqual(self.r.call("GET", "/api/v1/settings/backup-model", token=None).status, 401)


if __name__ == "__main__":
    unittest.main()
