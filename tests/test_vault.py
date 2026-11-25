"""The vault: encrypted keys + logins, lock/unlock, masking, the API, the secrets.env migration.

Real code paths throughout (real scrypt + AES-GCM, real files, the real web app). Keys are made-up placeholders.

Run:  python3 -m unittest tests.test_vault -v
"""

import json
import stat
import tempfile
import unittest
from pathlib import Path

from tests.test_bot_settings import SettingsRig
from tolkienai.secrets import Secrets
from tolkienai import vault as vault_mod
from tolkienai.vault import Vault, VaultError, mask

# The production scrypt cost (n=2**15) is checked once, in test_default_kdf_cost; everything else runs a cheaper
# cost purely for speed. The cost lives in the file header, so these vaults still go through the real code path.
vault_mod.KDF["n"] = 2 ** 12

PASS = "correct horse battery"
XAI = "xai-PLACEHOLDER-0123456789aB3f"
LOGIN_PW = "hunter2-placeholder-Zq9!"


class VaultFileTests(unittest.TestCase):
    def test_default_kdf_cost(self):
        d = vault_mod.DEFAULT_KDF
        self.assertEqual((d["name"], d["n"], d["r"], d["p"], d["length"]), ("scrypt", 2 ** 15, 8, 1, 32))

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "vault.enc"

    def test_encrypted_at_rest_locked_and_wrong_passphrase(self):
        v = Vault(self.path)
        v.create(PASS)
        v.set_key("XAI_API_KEY", XAI)
        lid = v.add_login("example.com", "errin", LOGIN_PW)
        raw = self.path.read_bytes()
        for needle in (XAI, LOGIN_PW, "XAI_API_KEY", "example.com", "errin"):
            self.assertNotIn(needle.encode(), raw, needle)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        v.lock()
        self.assertFalse(v.unlocked)
        self.assertEqual(v.overlay(), {})
        with self.assertRaises(VaultError) as cm:
            v.secret("XAI_API_KEY")
        self.assertEqual(cm.exception.code, "locked")
        fresh = Vault(self.path)                       # a restarted service: starts locked
        self.assertFalse(fresh.unlocked)
        with self.assertRaises(VaultError) as cm:
            fresh.unlock("wrong passphrase!")
        self.assertEqual(cm.exception.code, "wrong_passphrase")
        self.assertFalse(fresh.unlocked)
        fresh.unlock(PASS)
        self.assertEqual(fresh.secret("XAI_API_KEY"), XAI)
        self.assertEqual(fresh.login_password(lid), LOGIN_PW)

    def test_masked_never_full(self):
        self.assertEqual(mask(XAI), "…aB3f")
        self.assertEqual(mask("short"), "••••••••")
        v = Vault(self.path)
        v.create(PASS)
        lid = v.add_login("example.com", "errin", LOGIN_PW)
        listed = json.dumps(v.logins())
        self.assertNotIn(LOGIN_PW, listed)
        self.assertEqual(v.logins()[0]["id"], lid)

    def test_tamper_and_each_write_uses_a_fresh_nonce(self):
        v = Vault(self.path)
        v.create(PASS)
        n1 = json.loads(self.path.read_text())["nonce"]
        v.set_key("XAI_API_KEY", XAI)
        self.assertNotEqual(n1, json.loads(self.path.read_text())["nonce"])
        doc = json.loads(self.path.read_text())
        doc["kdf"]["n"] = 2 ** 14                      # header is authenticated: this must not open
        self.path.write_text(json.dumps(doc))
        with self.assertRaises(VaultError):
            Vault(self.path).unlock(PASS)
        self.path.write_text("not json")
        with self.assertRaises(VaultError) as cm:
            Vault(self.path).unlock(PASS)
        self.assertEqual(cm.exception.code, "corrupt")

    def test_short_passphrase_and_duplicate_create_refused(self):
        v = Vault(self.path)
        with self.assertRaises(VaultError):
            v.create("short")
        v.create(PASS)
        with self.assertRaises(VaultError) as cm:
            Vault(self.path).create(PASS)
        self.assertEqual(cm.exception.code, "exists")


class SecretsOverlayTests(unittest.TestCase):
    def test_unlocked_vault_feeds_secrets_live_and_lock_takes_it_back(self):
        d = Path(tempfile.mkdtemp())
        s = Secrets(d / "secrets.env")                 # no file at all
        self.assertFalse(s.has("XAI_API_KEY"))
        s.vault.create(PASS)
        s.vault.set_key("XAI_API_KEY", XAI)
        self.assertEqual(s.get("XAI_API_KEY"), XAI)    # the SAME already-built Secrets: no restart, no reload
        self.assertEqual(Secrets(d / "secrets.env").get("XAI_API_KEY"), XAI)
        self.assertNotIn(XAI, s.redact(f"leak {XAI} leak"))
        s.vault.lock()
        self.assertIsNone(s.get("XAI_API_KEY"))


class VaultApiTests(unittest.TestCase):
    def setUp(self):
        self.rig = SettingsRig()
        self.rig.pair("Owner", capabilities=["status", "chat", "approvals"])
        self.secrets = self.rig.agent.secrets

    def test_whole_flow(self):
        rig = self.rig
        got = rig.ok("GET", "/api/v1/settings/keys")
        self.assertEqual((got["vault_exists"], got["vault_locked"]), (False, True))
        grok = next(k for k in got["keys"] if k["id"] == "grok")
        self.assertEqual((grok["configured"], grok["masked"], grok["name"]), (False, None, "XAI_API_KEY"))
        # locked and no vault: a write is refused, plainly
        self.assertEqual(rig.err("PUT", "/api/v1/settings/keys", {"provider": "grok", "key": XAI}),
                         (409, "conflict"))
        # create + unlock
        self.assertEqual(rig.err("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS}), (409, "conflict"))
        un = rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        self.assertEqual((un["vault_locked"], un["created"]), (False, True))
        # add a key: returns the masked entry, never the key; live at once
        put = rig.ok("PUT", "/api/v1/settings/keys", {"provider": "grok", "key": XAI})["key"]
        self.assertEqual((put["configured"], put["masked"], put["source"]), (True, "…aB3f", "vault"))
        self.assertTrue(self.secrets.has("XAI_API_KEY"))
        # add a login: masked in the answer and in the list
        added = rig.ok("POST", "/api/v1/settings/logins",
                       {"service": "example.com", "username": "errin", "password": LOGIN_PW})["login"]
        self.assertEqual((added["service"], added["username"], added["masked"]), ("example.com", "errin", "…Zq9!"))
        self.assertTrue(added["masked"].startswith("…"))
        listed = rig.ok("GET", "/api/v1/settings/logins")
        self.assertEqual(len(listed["logins"]), 1)
        # lock: keys drop out of memory, the API says locked, masked values are gone
        self.assertTrue(rig.ok("POST", "/api/v1/settings/keys/lock")["vault_locked"])
        self.assertFalse(self.secrets.has("XAI_API_KEY"))
        locked = rig.ok("GET", "/api/v1/settings/keys")
        self.assertEqual((locked["vault_locked"], locked["vault_exists"]), (True, True))
        self.assertEqual(rig.ok("GET", "/api/v1/settings/logins")["logins"], [])
        self.assertEqual(rig.err("POST", "/api/v1/settings/logins",
                                 {"service": "a", "username": "b", "password": "c"}), (409, "conflict"))
        # wrong passphrase, then the right one
        self.assertEqual(rig.err("POST", "/api/v1/settings/keys/unlock", {"passphrase": "nope nope nope"}),
                         (403, "forbidden"))
        self.assertTrue(rig.call("GET", "/api/v1/settings/keys").json()["vault_locked"])
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS})
        back = rig.ok("GET", "/api/v1/settings/keys")
        self.assertEqual(next(k for k in back["keys"] if k["id"] == "grok")["masked"], "…aB3f")
        # edit + remove a login
        lid = added["id"]
        edited = rig.ok("PUT", f"/api/v1/settings/logins/{lid}", {"username": "tolkien"})["login"]
        self.assertEqual(edited["username"], "tolkien")
        rig.ok("DELETE", f"/api/v1/settings/logins/{lid}")
        self.assertEqual(rig.ok("GET", "/api/v1/settings/logins")["logins"], [])
        self.assertEqual(rig.err("DELETE", f"/api/v1/settings/logins/{lid}"), (404, "not_found"))
        # remove a key (DELETE, and empty-key PUT)
        rig.ok("DELETE", "/api/v1/settings/keys/grok")
        self.assertFalse(self.secrets.has("XAI_API_KEY"))
        rig.ok("PUT", "/api/v1/settings/keys", {"provider": "kimi", "key": XAI})
        gone = rig.ok("PUT", "/api/v1/settings/keys", {"provider": "kimi", "key": ""})
        self.assertTrue(gone["removed"])
        self.assertEqual(rig.err("PUT", "/api/v1/settings/keys", {"provider": "nope", "key": XAI}), (404, "not_found"))
        # nothing in any response or in the audit log carried a full secret
        blob = json.dumps([r for r in rig.events()])
        self.assertNotIn(XAI, blob)
        self.assertNotIn(LOGIN_PW, blob)
        self.assertIn("vault_key_set", blob)

    def test_status_is_plain_before_a_vault_exists(self):
        rig = self.rig
        for path in ("/api/v1/vault/status", "/api/v1/settings/keys"):
            got = rig.ok("GET", path)
            self.assertIs(got["exists"], False)
            self.assertIs(got["vault_exists"], False)
            self.assertIs(got["locked"], True)
            self.assertNotIn("create=true", json.dumps(got))
        err = rig.call("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS}).json()
        self.assertNotIn("create=true", json.dumps(err))
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        got = rig.ok("GET", "/api/v1/vault/status")
        self.assertEqual((got["exists"], got["locked"]), (True, False))
        self.assertNotIn("message", got)

    def test_saved_vault_keys_make_providers_ready_with_client_ids(self):
        """"Save to vault" from the apps (their provider ids and secret_name bodies) marks the provider Ready at once."""
        rig = self.rig
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        saves = [{"provider": "xai", "key": XAI}, {"provider": "moonshot", "key": XAI},
                 {"provider": "openai", "name": "OPENAI_API_KEY", "secret_name": "OPENAI_API_KEY", "key": XAI},
                 {"provider": "chatgpt", "name": "OPENAI_API_KEY", "key": XAI},
                 {"provider": "anthropic", "name": "ANTHROPIC_API_KEY", "key": XAI},
                 {"provider": "google", "key": XAI},
                 {"name": "ELEVENLABS_API_KEY", "key": XAI}, {"name": "FISHAUDIO_API_KEY", "key": XAI}]
        for body in saves:
            rig.ok("PUT", "/api/v1/settings/keys", body)
        for name in ("XAI_API_KEY", "MOONSHOT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                     "ELEVENLABS_API_KEY", "FISHAUDIO_API_KEY"):
            self.assertTrue(self.secrets.has(name), name)
        states = {p["id"]: p["state"] for p in rig.ok("GET", "/api/v1/providers")["providers"]}
        for pid in ("grok", "kimi", "openai", "gemini"):
            self.assertEqual(states[pid], "ready", pid)
        others = {o["name"] for o in rig.ok("GET", "/api/v1/settings/keys")["other_secrets"]}
        self.assertEqual(others, {"ELEVENLABS_API_KEY", "FISHAUDIO_API_KEY"})

    def test_client_collection_put_contract(self):
        """The Dell client's exact round-trip: PUT /logins on the collection, {site,...}, masked_password/updated_at."""
        rig = self.rig
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        # a locked-or-missing vault must give a real error, never a missing-endpoint status (404/405/501)
        rig.ok("POST", "/api/v1/settings/keys/lock")
        locked_status = rig.err("PUT", "/api/v1/settings/logins",
                                {"site": "example.com", "username": "errin", "password": LOGIN_PW,
                                 "notes": "work"})
        self.assertEqual(locked_status, (409, "conflict"))
        self.assertNotIn(locked_status[0], (404, 405, 501))
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS})
        # add, via the collection PUT (no id), using `site` instead of `service`
        added = rig.ok("PUT", "/api/v1/settings/logins",
                       {"site": "example.com", "username": "errin", "password": LOGIN_PW,
                        "notes": "work login"})["login"]
        self.assertEqual(added["site"], "example.com")
        self.assertEqual(added["service"], "example.com")           # old field name still present
        self.assertTrue(added["masked_password"].startswith("…"))
        self.assertEqual(added["masked"], added["masked_password"])  # old field name still present
        self.assertIn("updated_at", added)
        self.assertEqual(added["notes"], "work login")
        self.assertNotIn("password", added)
        # edit, via the same collection PUT, with `id` in the body this time
        lid = added["id"]
        edited = rig.ok("PUT", "/api/v1/settings/logins",
                        {"id": lid, "username": "tolkien", "notes": "changed"})["login"]
        self.assertEqual(edited["username"], "tolkien")
        self.assertEqual(edited["notes"], "changed")
        self.assertEqual(edited["site"], "example.com")
        # read shape matches what the client expects to parse
        listed = rig.ok("GET", "/api/v1/settings/logins")["logins"][0]
        for key in ("id", "site", "username", "masked_password", "notes", "updated_at", "source"):
            self.assertIn(key, listed)
        self.assertEqual(listed["source"], "vault")
        # delete still matches (unchanged)
        rig.ok("DELETE", f"/api/v1/settings/logins/{lid}")
        blob2 = json.dumps([r for r in rig.events()])
        self.assertNotIn(LOGIN_PW, blob2)

    def test_login_notes_capped(self):
        rig = self.rig
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        self.assertEqual(rig.err("PUT", "/api/v1/settings/logins",
                                 {"site": "example.com", "username": "errin", "password": LOGIN_PW,
                                  "notes": "x" * 2001}), (400, "bad_request"))

    def test_never_returns_full_secret_anywhere(self):
        rig = self.rig
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        replies = [rig.call("PUT", "/api/v1/settings/keys", {"provider": "grok", "key": XAI}),
                   rig.call("GET", "/api/v1/settings/keys"),
                   rig.call("POST", "/api/v1/settings/logins",
                            {"service": "s.example", "username": "u", "password": LOGIN_PW}),
                   rig.call("GET", "/api/v1/settings/logins")]
        for r in replies:
            self.assertEqual(r.status, 200)
            self.assertNotIn(XAI, r.body.decode())
            self.assertNotIn(LOGIN_PW, r.body.decode())

    def test_viewer_device_is_refused(self):
        rig = self.rig
        rig.pair("Viewer", capabilities=["chat"])
        self.assertEqual(rig.err("GET", "/api/v1/settings/keys"), (403, "forbidden"))

    def test_migration_imports_secrets_env_and_never_deletes_it(self):
        rig = self.rig
        env = self.secrets.path
        env.write_text(f"XAI_API_KEY={XAI}\nTELEGRAM_BOT_TOKEN=123456:placeholder-token-abcdef\n# c\n")
        env.chmod(0o600)
        rig.agent.secrets = self.secrets = Secrets(env)              # as at a service start with the file in place
        self.assertTrue(Secrets(env).has("XAI_API_KEY"))
        # file-only keys show as configured (source secrets.env) even while locked
        got = rig.ok("GET", "/api/v1/settings/keys")
        self.assertEqual(next(k for k in got["keys"] if k["id"] == "grok")["source"], "secrets.env")
        self.assertEqual(rig.err("POST", "/api/v1/settings/keys/import-env"), (409, "conflict"))
        rig.ok("POST", "/api/v1/settings/keys/unlock", {"passphrase": PASS, "create": True})
        res = rig.ok("POST", "/api/v1/settings/keys/import-env")
        self.assertEqual(res["imported"], ["TELEGRAM_BOT_TOKEN", "XAI_API_KEY"])
        self.assertIn("Delete", res["next_step"])
        self.assertTrue(env.exists())                                # the code never deletes it
        env.unlink()                                                 # the owner's step
        self.assertEqual(self.secrets.get("XAI_API_KEY"), XAI)       # still served, from the vault
        got = rig.ok("GET", "/api/v1/settings/keys")
        self.assertEqual(next(k for k in got["keys"] if k["id"] == "grok")["source"], "vault")
        self.assertEqual([o["name"] for o in got["other_secrets"]], ["TELEGRAM_BOT_TOKEN"])
        # a second import leaves existing entries alone
        self.assertEqual(rig.ok("POST", "/api/v1/settings/keys/import-env")["imported"], [])


if __name__ == "__main__":
    unittest.main()
