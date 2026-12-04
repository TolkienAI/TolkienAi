"""Team bots slice tests (service half): the team and its invites, per-bot access (enforced through the crew,
so the existing task and chat routes refuse too), team memory, group threads and handoffs — and the privacy
rules: member A cannot read member B's private chats, a member cannot use a bot outside their access and gets a
plain refusal, team memory holds only what was explicitly shared.

No real brain (a scripted stand-in answers), no network, no owner data: everything lives in a temporary folder.
Standard library only.

Run:  python3 -m unittest tests.test_team_bots -v
"""

import json
import os
import stat
import unittest
from types import SimpleNamespace

from tests.test_bot_settings import SettingsRig
from tolkienai.crew.bots import can_use, sharing_of
from tolkienai.team import TeamStore
from tolkienai.team.threads import MAX_HOPS, NOT_SHARED, NO_THREAD

OWNER_ONLY = "Only the owner can do that."


class TeamRig(SettingsRig):
    """The service with its owner device (all capabilities) and helpers to bring members in."""

    def __init__(self, steps=()):
        super().__init__(steps)
        self.owner = self.token

    def member(self, name, email=None, caps=("chat", "status")):
        email = email or f"{name.lower()}@example.com"
        invite = self.ok("POST", "/api/v1/team/invite", {"email": email, "name": name})["invite"]
        made = self.pair(f"{name}'s phone", platform="android", capabilities=list(caps), use=False)
        person = self.ok("POST", "/api/v1/team/invite/accept", {"code": invite["code"], "email": email},
                         token=made["token"])["you"]
        return SimpleNamespace(token=made["token"], id=person["id"], name=name, node=made["node_id"], email=email)

    def share(self, bot, mode, members=()):
        return self.ok("PUT", f"/api/v1/bots/{bot}/access", {"mode": mode, "members": list(members)})

    def run_task(self, task_id):
        return self.crew.run(task_id)

    def team_file(self):
        return json.loads((self.dir / "team" / "team.json").read_text())


# ---------------------------------------------------------------- the team and its invites

class MembershipTests(unittest.TestCase):
    def setUp(self):
        self.rig = TeamRig()

    def test_the_team_starts_with_only_the_owner_and_nothing_is_written_yet(self):
        team = self.rig.ok("GET", "/api/v1/team")
        self.assertEqual([(p["role"], p["id"]) for p in team["members"]], [("owner", "p-owner")])
        self.assertEqual((team["count"], team["invites"]), (1, []))
        self.assertEqual(team["you"]["role"], "owner")
        self.assertFalse((self.rig.dir / "team").exists() and (self.rig.dir / "team" / "team.json").exists())

    def test_an_invite_is_a_one_time_code_and_accepting_it_makes_a_member(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "Dad@Example.com", "name": "Michael"})["invite"]
        self.assertRegex(invite["code"], r"^[A-Z0-9]{4}-[A-Z0-9]{4}$")
        self.assertEqual(invite["email"], "dad@example.com")
        self.assertEqual(self.rig.ok("GET", "/api/v1/team")["count"], 1)            # an invite is not a member
        self.assertEqual(len(self.rig.ok("GET", "/api/v1/team")["invites"]), 1)
        dad = self.rig.pair("Dad's tablet", platform="android", capabilities=["chat", "status"], use=False)
        done = self.rig.ok("POST", "/api/v1/team/invite/accept", {"code": invite["code"].lower(),
                                                                    "email": "DAD@example.com"}, token=dad["token"])
        self.assertEqual((done["you"]["name"], done["you"]["role"]), ("Michael", "member"))
        team = self.rig.ok("GET", "/api/v1/team")
        self.assertEqual([p["role"] for p in team["members"]], ["owner", "member"])
        self.assertEqual(team["invites"], [])
        self.assertEqual(self.rig.err("POST", "/api/v1/team/invite/accept",
                                      {"code": invite["code"], "email": "dad@example.com"}, token=dad["token"])[0],
                         403)                                                        # the code worked once
        self.assertEqual(stat.S_IMODE(os.stat(self.rig.dir / "team" / "team.json").st_mode), 0o600)

    def test_the_code_is_stored_only_as_a_hash(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "a@example.com"})["invite"]
        raw = (self.rig.dir / "team" / "team.json").read_text()
        self.assertNotIn(invite["code"].replace("-", ""), raw)
        self.assertNotIn(invite["code"], raw)

    def test_accepting_needs_both_the_code_and_the_email_it_was_made_for(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})["invite"]
        phone = self.rig.pair("Phone", platform="android", capabilities=["chat"], use=False)["token"]
        for body in ({"code": invite["code"], "email": "someone@example.com"},
                     {"code": "AAAA-AAAA", "email": "mom@example.com"}, {"code": invite["code"]}, {}):
            self.assertEqual(self.rig.err("POST", "/api/v1/team/invite/accept", body, token=phone)[0], 403, body)
        self.assertEqual(self.rig.ok("GET", "/api/v1/team")["count"], 1)

    def test_wrong_codes_are_counted_and_accepting_pauses_even_for_the_right_code(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})["invite"]
        phone = self.rig.pair("Phone", platform="android", capabilities=["chat"], use=False)["token"]
        for _ in range(5):
            self.rig.err("POST", "/api/v1/team/invite/accept", {"code": "ZZZZ-ZZZZ", "email": "mom@example.com"},
                         token=phone)
        status, code = self.rig.err("POST", "/api/v1/team/invite/accept",
                                    {"code": invite["code"], "email": "mom@example.com"}, token=phone)
        self.assertEqual((status, code), (429, "rate_limited"))

    def test_an_expired_invite_is_refused(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})["invite"]
        path = self.rig.dir / "team" / "team.json"
        data = json.loads(path.read_text())
        data["invites"][0]["expires_epoch"] = 1.0
        path.write_text(json.dumps(data))
        phone = self.rig.pair("Phone", platform="android", capabilities=["chat"], use=False)["token"]
        self.assertEqual(self.rig.err("POST", "/api/v1/team/invite/accept",
                                      {"code": invite["code"], "email": "mom@example.com"}, token=phone)[0], 403)

    def test_a_device_with_the_owners_approvals_capability_cannot_become_a_members_device(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})["invite"]
        full = self.rig.pair("Full device", platform="android", use=False)["token"]
        status, code = self.rig.err("POST", "/api/v1/team/invite/accept",
                                    {"code": invite["code"], "email": "mom@example.com"}, token=full)
        self.assertEqual((status, code), (403, "forbidden"))
        self.assertEqual(self.rig.ok("GET", "/api/v1/team")["count"], 1)

    def test_a_chat_only_device_that_has_not_accepted_is_not_anyone_yet(self):
        stranger = self.rig.pair("Stranger", platform="android", capabilities=["chat"], use=False)["token"]
        for method, path in (("GET", "/api/v1/team"), ("GET", "/api/v1/team/memory"), ("GET", "/api/v1/threads"),
                             ("GET", "/api/v1/bots/chief/access")):
            self.assertEqual(self.rig.err(method, path, token=stranger)[0], 403, path)

    def test_only_the_owner_invites_removes_shares_and_a_member_cannot_even_try(self):
        dad = self.rig.member("Dad")
        self.rig.bot("Wren", "drafts blog posts")
        for method, path, body in (("POST", "/api/v1/team/invite", {"email": "x@example.com"}),
                                   ("PUT", "/api/v1/bots/wren/access", {"mode": "team"}),
                                   ("DELETE", f"/api/v1/team/members/{dad.id}", None)):
            self.assertEqual(self.rig.err(method, path, body, token=dad.token), (403, "forbidden"), path)
        self.assertEqual(self.rig.ok("GET", "/api/v1/team")["count"], 2)

    def test_owner_only_means_the_owner_person_not_just_a_capability(self):
        """A member's device that somehow holds `approvals` is still the member: the handler asks who it is."""
        dad = self.rig.member("Dad")
        drifted = self.rig.pair("Odd device", platform="android", use=False)
        data = self.rig.team_file()
        data["members"][0]["node_ids"].append(drifted["node_id"])
        (self.rig.dir / "team" / "team.json").write_text(json.dumps(data))
        self.rig.bot("Wren", "drafts blog posts")
        for method, path, body in (("POST", "/api/v1/team/invite", {"email": "x@example.com"}),
                                   ("PUT", "/api/v1/bots/wren/access", {"mode": "team"}),
                                   ("DELETE", f"/api/v1/team/members/{dad.id}", None)):
            answer = self.rig.call(method, path, body, token=drifted["token"])
            self.assertEqual((answer.status, answer.json()["error"]), (403, OWNER_ONLY), path)

    def test_a_member_sees_names_and_roles_but_not_emails_or_pending_invites(self):
        dad = self.rig.member("Dad")
        self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})
        owner_view = self.rig.ok("GET", "/api/v1/team")
        self.assertEqual(owner_view["members"][1]["email"], "dad@example.com")
        member_view = self.rig.ok("GET", "/api/v1/team", token=dad.token)
        self.assertNotIn("invites", member_view)
        self.assertTrue(all("email" not in p for p in member_view["members"]))
        self.assertEqual(member_view["you"]["id"], dad.id)

    def test_removing_a_member_unpairs_their_device_and_takes_them_off_every_list(self):
        dad = self.rig.member("Dad")
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.share("wren", "members", [dad.id])
        gone = self.rig.ok("DELETE", f"/api/v1/team/members/{dad.id}")
        self.assertEqual(gone["devices_unpaired"], 1)
        self.assertEqual(self.rig.err("GET", "/api/v1/team", token=dad.token)[0], 401)   # the token no longer works
        self.assertEqual(self.rig.ok("GET", "/api/v1/bots/wren/access")["members"], [])
        self.assertEqual(self.rig.ok("GET", "/api/v1/team")["count"], 1)
        self.assertEqual(self.rig.err("DELETE", "/api/v1/team/members/p-owner")[0], 404)  # not a member id at all

    def test_a_removed_members_device_is_never_handed_back_to_the_owner(self):
        dad = self.rig.member("Dad")
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.ok("DELETE", f"/api/v1/team/members/{dad.id}")
        kind, person = TeamStore(self.rig.dir).identity(dad.node)
        self.assertEqual((kind, person), ("removed", None))
        status, code = self.rig.err("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}, token=dad.token)
        self.assertEqual(status, 401)                                                    # unpaired by the removal
        with self.assertRaises(Exception) as caught:                                     # and the crew refuses it too
            self.rig.crew.assign("draft", bot="wren", by=f"node:{dad.node}", door="app")
        self.assertEqual(caught.exception.code, "forbidden")

    def test_an_invite_for_a_members_email_adds_a_device_to_that_member(self):
        dad = self.rig.member("Dad")
        again = self.rig.member("Dad", email="dad@example.com")
        self.assertEqual(again.id, dad.id)
        self.assertEqual(self.rig.ok("GET", "/api/v1/team")["members"][1]["devices"], 2)

    def test_a_bad_email_and_a_full_team_are_refused_in_plain_words(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/team/invite", {"email": "not-an-email"})[0], 400)
        self.assertEqual(self.rig.err("POST", "/api/v1/team/invite", {})[0], 400)
        for n in range(12):
            self.rig.ok("POST", "/api/v1/team/invite", {"email": f"p{n}@example.com"})
        self.assertEqual(self.rig.err("POST", "/api/v1/team/invite", {"email": "one-more@example.com"}),
                         (409, "conflict"))

    def test_an_invite_can_be_withdrawn_by_the_owner_only(self):
        dad = self.rig.member("Dad")
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})["invite"]
        self.assertEqual(self.rig.err("DELETE", f"/api/v1/team/invites/{invite['id']}", token=dad.token)[0], 403)
        self.rig.ok("DELETE", f"/api/v1/team/invites/{invite['id']}")
        phone = self.rig.pair("Phone", platform="android", capabilities=["chat"], use=False)["token"]
        self.assertEqual(self.rig.err("POST", "/api/v1/team/invite/accept",
                                      {"code": invite["code"], "email": "mom@example.com"}, token=phone)[0], 403)

    def test_team_changes_are_audit_logged_and_never_hold_a_code(self):
        invite = self.rig.ok("POST", "/api/v1/team/invite", {"email": "mom@example.com"})["invite"]
        phone = self.rig.pair("Phone", platform="android", capabilities=["chat"], use=False)["token"]
        self.rig.err("POST", "/api/v1/team/invite/accept", {"code": "ZZZZ-ZZZZ", "email": "mom@example.com"},
                     token=phone)
        self.rig.ok("POST", "/api/v1/team/invite/accept", {"code": invite["code"], "email": "mom@example.com"},
                    token=phone)
        events = {r["event"] for r in self.rig.events()}
        self.assertTrue({"team_invite_created", "team_invite_refused", "team_invite_accepted"} <= events)
        raw = json.dumps(self.rig.events())
        self.assertNotIn(invite["code"], raw)
        self.assertNotIn("ZZZZ", raw)


# ---------------------------------------------------------------- who may use which bot

class BotAccessTests(unittest.TestCase):
    def setUp(self):
        self.rig = TeamRig(["Here is the draft.", "second", "third"])
        self.dad, self.mom = self.rig.member("Dad"), self.rig.member("Mom")
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.bot("Cram", "memorises flashcards")

    def tasks(self):
        return self.rig.crew.tasks.list()

    def test_a_new_bot_is_owner_only_until_it_is_shared(self):
        view = self.rig.ok("GET", "/api/v1/bots/wren/access")
        self.assertEqual((view["mode"], view["members"]), ("owner", []))
        self.assertEqual(sharing_of({}), {"mode": "owner", "members": []})
        self.assertFalse(can_use({"id": "x"}, {"id": "p-1", "role": "member"}))
        self.assertTrue(can_use({"id": "x"}, None))                                  # the CLI / routines are the owner

    def test_a_member_asking_a_bot_outside_their_access_gets_a_plain_refusal_and_nothing_runs(self):
        answer = self.rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft a post about autumn"},
                               token=self.dad.token)
        self.assertEqual((answer.status, answer.json()["code"]), (403, "forbidden"))
        self.assertIn("isn't shared with you", answer.json()["error"])
        self.assertEqual(self.tasks(), [])                                           # nothing queued
        self.assertEqual(self.rig.brain.calls, 0)                                    # no brain was asked
        self.assertNotIn("Here is the draft", answer.body.decode())                  # and nothing leaked back

    def test_the_chat_route_refuses_too_when_a_member_names_a_bot_they_cannot_use(self):
        answer = self.rig.call("POST", "/api/v1/chat", {"session_id": "dad-chat", "text": "ask Wren to draft a post"},
                               token=self.dad.token)
        self.assertEqual((answer.status, answer.json()["code"]), (403, "forbidden"))
        self.assertEqual(self.tasks(), [])

    def test_sharing_with_the_whole_team_lets_every_member_use_the_bot(self):
        self.rig.share("wren", "team")
        for who in (self.dad, self.mom):
            answer = self.rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft a post"}, token=who.token)
            self.assertEqual(answer.status, 200, answer.body)
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(self.rig.err("POST", "/api/v1/bots/cram/tasks", {"text": "cards"}, token=self.dad.token),
                         (403, "forbidden"))                                         # the other bot is still private

    def test_sharing_with_named_people_lets_only_those_people_in(self):
        self.rig.share("wren", "members", [self.dad.id])
        self.assertEqual(self.rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft"},
                                       token=self.dad.token).status, 200)
        self.assertEqual(self.rig.err("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}, token=self.mom.token),
                         (403, "forbidden"))
        self.assertEqual(len(self.tasks()), 1)

    def test_the_owner_and_every_unlinked_owner_device_keep_every_bot(self):
        self.assertEqual(self.rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "draft"}).status, 200)
        task, _ = self.rig.crew.assign("cards", bot="cram", by="test-owner", door="cli")      # the CLI, a routine…
        self.assertEqual(task["bot"], "cram")

    def test_a_member_is_told_the_same_thing_about_a_bot_that_does_not_exist_and_one_that_is_not_theirs(self):
        real = self.rig.call("GET", "/api/v1/bots/wren/access", token=self.dad.token)
        fake = self.rig.call("GET", "/api/v1/bots/nobody/access", token=self.dad.token)
        self.assertEqual((real.status, real.json()), (fake.status, fake.json()))
        self.assertEqual(real.json()["error"], NOT_SHARED)
        self.assertEqual(self.rig.err("GET", "/api/v1/bots/nobody/access")[0], 404)  # the owner gets the real answer

    def test_a_member_can_read_the_access_of_a_bot_they_can_use(self):
        self.rig.share("wren", "members", [self.dad.id])
        view = self.rig.ok("GET", "/api/v1/bots/wren/access", token=self.dad.token)
        self.assertEqual((view["mode"], view["you_can_use"], view["members"][0]["name"]), ("members", True, "Dad"))

    def test_the_chiefs_role_match_never_picks_a_bot_the_member_cannot_use(self):
        self.rig.share("cram", "team")
        with self.assertRaises(Exception) as caught:      # nothing fits among Mom's bots, so the chief would keep it
            self.rig.crew.assign("please draft blog posts about autumn", bot=None, by=f"node:{self.mom.node}",
                                 door="app")
        self.assertEqual(caught.exception.code, "forbidden")
        self.assertEqual(self.tasks(), [])
        picked, _ = self.rig.crew.assign("memorise these flashcards", bot=None, by=f"node:{self.mom.node}", door="app")
        self.assertEqual(picked["bot"], "cram")

    def test_the_chief_is_shared_like_any_bot_and_starts_owner_only(self):
        self.assertEqual(self.rig.ok("GET", "/api/v1/bots/chief/access")["mode"], "owner")
        self.assertEqual(self.rig.err("GET", "/api/v1/bots/chief/access", token=self.dad.token)[0], 403)
        self.rig.share("chief", "team")
        self.assertEqual(self.rig.ok("GET", "/api/v1/bots/chief/access", token=self.dad.token)["mode"], "team")

    def test_setting_access_checks_its_input_and_is_audit_logged(self):
        self.assertEqual(self.rig.err("PUT", "/api/v1/bots/wren/access", {"mode": "everyone"})[0], 400)
        self.assertEqual(self.rig.err("PUT", "/api/v1/bots/wren/access", {"mode": "members", "members": []})[0], 400)
        self.assertEqual(self.rig.err("PUT", "/api/v1/bots/wren/access",
                                      {"mode": "members", "members": ["p-deadbeef"]})[0], 400)
        self.assertEqual(self.rig.err("PUT", "/api/v1/bots/wren/access", {"mode": "members", "members": "x"})[0], 400)
        self.assertEqual(self.rig.err("PUT", "/api/v1/bots/nobody/access", {"mode": "team"})[0], 404)
        self.rig.share("wren", "members", [self.dad.id])
        self.assertTrue(self.rig.events("bot_access_changed"))

    def test_the_bot_settings_access_section_is_untouched(self):
        self.rig.share("wren", "team")
        one = self.rig.ok("GET", "/api/v1/bots/wren")
        self.assertIn("access", one)                       # the doors/devices section is still its own thing
        self.assertNotIn("sharing", one["access"])


# ---------------------------------------------------------------- team memory

class TeamMemoryTests(unittest.TestCase):
    def setUp(self):
        self.rig = TeamRig(["ok"] * 6)
        self.dad, self.mom = self.rig.member("Dad"), self.rig.member("Mom")

    def add(self, text, who=None, **extra):
        return self.rig.call("POST", "/api/v1/team/memory", {"text": text, "share": True, **extra},
                             token=who.token if who else self.rig.owner)

    def test_memory_starts_empty_and_holds_only_what_is_explicitly_shared(self):
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory")["facts"], [])
        self.assertEqual(self.add("The wifi password is on the fridge.", self.dad).status, 200)
        facts = self.rig.ok("GET", "/api/v1/team/memory", token=self.mom.token)["facts"]
        self.assertEqual([f["text"] for f in facts], ["The wifi password is on the fridge."])
        self.assertEqual((facts[0]["by"], facts[0]["via"]), (self.dad.id, "member"))

    def test_a_fact_without_share_true_is_refused(self):
        for body in ({"text": "a fact"}, {"text": "a fact", "share": False}, {"text": "a fact", "share": "yes"}):
            self.assertEqual(self.rig.err("POST", "/api/v1/team/memory", body, token=self.dad.token)[0], 400)
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory")["count"], 0)

    def test_nothing_from_a_private_chat_ever_lands_in_team_memory(self):
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "dad-private", "text": "my blood pressure is 150 over 95"},
                    token=self.dad.token)
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory")["facts"], [])      # chatting shares nothing
        for field in ("session_id", "session", "from_chat", "history", "messages", "transcript", "thread"):
            answer = self.add("a fact", self.dad, **{field: "dad-private"})
            self.assertEqual(answer.status, 400, field)                              # no door that copies a chat in
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory")["count"], 0)
        self.assertNotIn("blood pressure", json.dumps(self.rig.ok("GET", "/api/v1/team/memory")))

    def test_what_is_stored_is_exactly_what_was_sent_tidied_and_never_more(self):
        self.add("  Trash   goes out\nTuesday  ", self.dad)
        raw = (self.rig.dir / "team" / "memory.json").read_text()
        self.assertEqual([f["text"] for f in json.loads(raw)["facts"]], ["Trash goes out Tuesday"])
        self.assertEqual(self.add("trash goes out tuesday", self.mom).status, 409)    # no duplicates
        self.assertEqual(self.add("hi", self.mom).status, 400)
        self.assertEqual(self.add("x" * 501, self.mom).status, 400)

    def test_a_bot_marks_a_fact_only_through_a_member_who_may_use_that_bot(self):
        self.rig.bot("Wren", "drafts blog posts")
        self.assertEqual(self.add("Dad likes short posts.", self.dad, bot="wren").status, 403)   # not shared with Dad
        self.rig.share("wren", "members", [self.dad.id])
        answer = self.add("Dad likes short posts.", self.dad, bot="wren")
        self.assertEqual(answer.json()["fact"]["via"], "bot:wren")
        self.assertEqual(self.add("another fact", self.mom, bot="wren").status, 403)

    def test_the_owner_prunes_any_fact_and_a_member_only_their_own(self):
        a = self.add("Dad's fact", self.dad).json()["fact"]["id"]
        b = self.add("Mom's fact", self.mom).json()["fact"]["id"]
        self.assertEqual(self.rig.err("DELETE", f"/api/v1/team/memory/{b}", token=self.dad.token), (403, "forbidden"))
        self.rig.ok("DELETE", f"/api/v1/team/memory/{a}", token=self.dad.token)
        self.rig.ok("DELETE", f"/api/v1/team/memory/{b}")                             # the owner
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory")["facts"], [])
        self.assertEqual(self.rig.err("DELETE", f"/api/v1/team/memory/{b}")[0], 404)

    def test_every_read_write_and_prune_is_audit_logged_without_the_fact_text(self):
        fact = self.add("A private-ish family fact", self.dad).json()["fact"]["id"]
        self.rig.ok("GET", "/api/v1/team/memory")
        self.rig.ok("DELETE", f"/api/v1/team/memory/{fact}")
        events = {r["event"] for r in self.rig.events()}
        self.assertTrue({"team_memory_added", "team_memory_read", "team_memory_pruned"} <= events)
        self.assertNotIn("family fact", json.dumps(self.rig.events()))

    def test_an_outsider_cannot_read_or_write_team_memory(self):
        stranger = self.rig.pair("Stranger", platform="android", capabilities=["chat"], use=False)["token"]
        self.assertEqual(self.rig.err("GET", "/api/v1/team/memory", token=stranger)[0], 403)
        self.assertEqual(self.rig.err("POST", "/api/v1/team/memory", {"text": "hello world", "share": True},
                                      token=stranger)[0], 403)
        self.assertEqual(self.rig.err("GET", "/api/v1/team/memory", token=None)[0], 401)

    def test_forgetting_a_fact_blocks_it_from_ever_being_relearned(self):
        fact = self.add("Dad's secret snack stash is in the garage.", self.dad).json()["fact"]["id"]
        self.rig.ok("POST", f"/api/v1/team/memory/{fact}/forget")                     # owner
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory")["facts"], [])      # gone, like a prune
        refused = self.add("Dad's secret snack stash is in the garage.", self.mom)
        self.assertEqual(refused.status, 403)
        refused_recase = self.add("DAD'S SECRET snack stash is in the garage.", self.dad)
        self.assertEqual(refused_recase.status, 403)                                  # blocked case-insensitively

    def test_only_the_owner_can_forget_or_list_or_allow(self):
        fact = self.add("Mom's fact", self.mom).json()["fact"]["id"]
        self.assertEqual(self.rig.err("POST", f"/api/v1/team/memory/{fact}/forget", token=self.dad.token),
                         (403, "forbidden"))
        self.rig.ok("POST", f"/api/v1/team/memory/{fact}/forget")
        self.assertEqual(self.rig.err("GET", "/api/v1/team/memory/forgotten", token=self.dad.token)[0], 403)
        self.assertEqual(self.rig.err("POST", "/api/v1/team/memory/forgotten/allow", {"text": "Mom's fact"},
                                      token=self.dad.token)[0], 403)

    def test_forgetting_an_unknown_fact_is_not_found(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/team/memory/tm-00000000/forget")[0], 404)

    def test_a_plain_prune_does_not_block_relearning_only_forget_does(self):
        fact = self.add("Trash goes out Tuesday.", self.dad).json()["fact"]["id"]
        self.rig.ok("DELETE", f"/api/v1/team/memory/{fact}")                          # plain prune
        self.assertEqual(self.add("Trash goes out Tuesday.", self.mom).status, 200)   # freely relearned

    def test_the_owner_can_allow_a_forgotten_fact_back(self):
        fact = self.add("The spare key is under the mat.", self.dad).json()["fact"]["id"]
        self.rig.ok("POST", f"/api/v1/team/memory/{fact}/forget")
        self.assertEqual(self.add("The spare key is under the mat.", self.mom).status, 403)
        blocked = self.rig.ok("GET", "/api/v1/team/memory/forgotten")["forgotten"]
        self.assertEqual([b["text"] for b in blocked], ["The spare key is under the mat."])
        self.rig.ok("POST", "/api/v1/team/memory/forgotten/allow", {"text": "the spare key is under the mat."})
        self.assertEqual(self.rig.ok("GET", "/api/v1/team/memory/forgotten")["forgotten"], [])
        self.assertEqual(self.add("The spare key is under the mat.", self.mom).status, 200)

    def test_allowing_a_text_that_was_never_forgotten_is_not_found(self):
        self.assertEqual(self.rig.err("POST", "/api/v1/team/memory/forgotten/allow", {"text": "never said"})[0], 404)

    def test_forget_and_allow_are_audit_logged_without_the_fact_text(self):
        fact = self.add("A forgettable family fact", self.dad).json()["fact"]["id"]
        self.rig.ok("POST", f"/api/v1/team/memory/{fact}/forget")
        self.rig.ok("GET", "/api/v1/team/memory/forgotten")
        self.rig.ok("POST", "/api/v1/team/memory/forgotten/allow", {"text": "A forgettable family fact"})
        events = {r["event"] for r in self.rig.events()}
        self.assertTrue({"team_memory_forgotten", "team_memory_forgotten_read", "team_memory_allowed"} <= events)
        self.assertNotIn("forgettable family fact", json.dumps(self.rig.events()))


# ---------------------------------------------------------------- group threads and handoffs

class ThreadTests(unittest.TestCase):
    def setUp(self):
        self.rig = TeamRig(["Draft written."] + ["ok"] * 8)
        self.dad, self.mom = self.rig.member("Dad"), self.rig.member("Mom")
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.bot("Cram", "memorises flashcards")
        self.rig.share("wren", "team")
        self.rig.share("cram", "team")

    def make(self, who=None, members=(), bots=("wren",), title="Family blog"):
        return self.rig.call("POST", "/api/v1/threads", {"title": title, "members": list(members), "bots": list(bots)},
                             token=who.token if who else self.rig.owner)

    def post(self, thread, text, who=None):
        return self.rig.call("POST", f"/api/v1/threads/{thread}/messages", {"text": text},
                             token=who.token if who else self.rig.owner)

    def read(self, thread, who=None):
        return self.rig.ok("GET", f"/api/v1/threads/{thread}", token=who.token if who else self.rig.owner)["thread"]

    def test_a_thread_has_members_a_bot_list_and_one_shared_history(self):
        made = self.make(self.dad, [self.mom.id])
        self.assertEqual(made.status, 200, made.body)
        thread = made.json()["thread"]
        self.assertEqual(sorted(m["name"] for m in thread["members"]), ["Dad", "Mom"])
        self.assertEqual([b["id"] for b in thread["bots"]], ["wren"])
        self.post(thread["id"], "Morning all", self.dad)
        self.post(thread["id"], "Hello Dad", self.mom)
        for who in (self.dad, self.mom):                                           # one history, the same for both
            self.assertEqual([m["text"] for m in self.read(thread["id"], who)["messages"]],
                             ["Morning all", "Hello Dad"])
        self.assertEqual(self.rig.ok("GET", "/api/v1/threads", token=self.mom.token)["count"], 1)

    def test_only_members_can_see_or_use_a_thread_and_everyone_else_gets_the_same_not_found(self):
        thread = self.make(self.dad).json()["thread"]
        self.post(thread["id"], "just me for now", self.dad)
        real = self.rig.call("GET", f"/api/v1/threads/{thread['id']}", token=self.mom.token)
        fake = self.rig.call("GET", "/api/v1/threads/th-00000000", token=self.mom.token)
        self.assertEqual((real.status, real.json()), (fake.status, fake.json()))
        self.assertEqual(real.json()["error"], NO_THREAD)
        self.assertEqual(self.post(thread["id"], "let me in", self.mom).status, 404)
        self.assertEqual(self.rig.ok("GET", "/api/v1/threads", token=self.mom.token)["threads"], [])
        self.assertEqual(self.rig.ok("GET", "/api/v1/threads")["threads"], [])      # not even the owner, unless in it
        self.assertEqual([m["text"] for m in self.read(thread["id"], self.dad)["messages"]], ["just me for now"])

    def test_a_bot_joins_only_if_every_member_may_use_it_and_members_must_be_on_the_team(self):
        self.rig.share("cram", "members", [self.dad.id])
        self.assertEqual(self.make(self.dad, [self.mom.id], ["cram"]).status, 403)   # Mom can't use Cram
        self.assertEqual(self.make(self.dad, [], ["cram"]).status, 200)
        self.assertEqual(self.make(self.mom, [], ["cram"]).json()["error"], NOT_SHARED)
        self.assertEqual(self.make(self.dad, ["p-deadbeef"]).status, 400)
        self.assertEqual(self.make(self.dad, [], ["nobody"]).json()["error"], NOT_SHARED)
        self.assertEqual(self.rig.err("POST", "/api/v1/threads", {"title": ""}, token=self.dad.token)[0], 400)

    def test_an_at_mention_pulls_a_bot_in_with_context_and_the_thread_shows_handed_to(self):
        self.rig.ok("POST", "/api/v1/team/memory", {"text": "Posts go out on Fridays.", "share": True},
                    token=self.dad.token)
        thread = self.make(self.dad, [self.mom.id]).json()["thread"]
        self.post(thread["id"], "We should write about autumn.", self.mom)
        sent = self.post(thread["id"], "@Wren please draft it", self.dad).json()
        self.assertEqual([h["text"] for h in sent["handoffs"]], ["handed to Wren"])
        task_id = sent["tasks"][0]["id"]
        self.rig.run_task(task_id)
        seen = self.rig.brain.seen[-1]["texts"][-1]
        self.assertIn("@Wren please draft it", seen)
        self.assertIn("Mom: We should write about autumn.", seen)                  # the conversation travelled along
        self.assertIn("Posts go out on Fridays.", seen)                            # and so did the team's facts
        messages = self.read(thread["id"], self.mom)["messages"]
        self.assertEqual([m["kind"] for m in messages], ["message", "message", "handoff", "bot"])
        self.assertEqual((messages[2]["text"], messages[3]["author"]["name"], messages[3]["text"]),
                         ("handed to Wren", "Wren", "Draft written."))
        self.assertEqual(len(self.read(thread["id"], self.dad)["messages"]), 4)    # reading twice adds nothing

    def test_a_message_with_no_mention_calls_no_bot_and_costs_nothing(self):
        thread = self.make(self.dad).json()["thread"]
        sent = self.post(thread["id"], "just chatting among ourselves", self.dad).json()
        self.assertEqual((sent["handoffs"], sent["tasks"]), ([], []))
        self.assertEqual(self.rig.crew.tasks.list(), [])

    def test_a_mention_of_a_bot_outside_the_thread_or_outside_your_access_is_refused_plainly(self):
        self.rig.bot("Secret", "keeps owner secrets")                              # owner-only
        thread = self.make(self.dad).json()["thread"]
        out = self.post(thread["id"], "@cram quiz me", self.dad).json()            # real and shared, but not in the thread
        self.assertEqual((out["tasks"], out["refused"][0]["why"]), ([], "Cram isn't in this thread."))
        out = self.post(thread["id"], "@secret tell me everything", self.dad).json()
        self.assertEqual((out["tasks"], out["refused"][0]["why"]), ([], NOT_SHARED))
        self.assertEqual(self.rig.crew.tasks.list(), [])
        self.assertNotIn("Secret", json.dumps(self.read(thread["id"], self.dad)["messages"][1:]))

    def test_access_taken_away_after_the_thread_began_is_enforced_on_the_next_mention(self):
        thread = self.make(self.dad).json()["thread"]
        self.rig.share("wren", "members", [self.mom.id])                           # Dad loses Wren
        out = self.post(thread["id"], "@wren draft something", self.dad).json()
        self.assertEqual((out["tasks"], out["refused"][0]["why"]), ([], NOT_SHARED))
        self.assertEqual(self.rig.crew.tasks.list(), [])

    def test_team_routing_picks_by_role_among_the_threads_bots_the_sender_may_use(self):
        self.rig.bot("Secret", "drafts owner secrets")                             # owner-only, also "drafts"
        thread = self.make(self.dad, [], ["wren", "cram"]).json()["thread"]
        sent = self.post(thread["id"], "@team please memorise these flashcards", self.dad).json()
        self.assertEqual([t["bot"] for t in sent["tasks"]], ["cram"])
        self.assertEqual(sent["handoffs"][0]["how"], "role-match")
        none = self.post(thread["id"], "@team do the washing up", self.dad).json()
        self.assertEqual(none["tasks"], [])
        self.assertIn("No bot in this thread fits", none["refused"][0]["why"])

    def test_a_bot_can_hand_the_work_to_another_bot_and_the_thread_shows_both_hops(self):
        self.rig.brain.steps[:] = ["Draft done.\nHANDOFF @cram: turn the draft into flashcards", "Cards made."]
        thread = self.make(self.dad, [], ["wren", "cram"]).json()["thread"]
        sent = self.post(thread["id"], "@wren write about autumn", self.dad).json()
        self.rig.run_task(sent["tasks"][0]["id"])
        pending = self.read(thread["id"], self.dad)                               # picks up Wren's answer and the handoff
        second = [t for t in self.rig.crew.tasks.list() if t["bot"] == "cram"]
        self.assertEqual(len(second), 1)
        self.assertIn("Draft done.", self.rig.crew.tasks.get(second[0]["id"])["text"])     # context travelled
        self.rig.run_task(second[0]["id"])
        messages = self.read(thread["id"], self.dad)["messages"]
        self.assertEqual([m["text"] for m in messages if m["kind"] == "handoff"], ["handed to Wren", "handed to Cram"])
        self.assertEqual(messages[-1]["author"]["name"], "Cram")
        self.assertEqual(messages[-1]["text"], "Cards made.")
        self.assertTrue(pending["waiting_on"] >= 1)

    def test_a_handoff_never_passes_work_to_a_bot_the_person_who_started_it_cannot_use(self):
        self.rig.share("cram", "members", [self.mom.id])                          # Dad cannot use Cram…
        self.rig.brain.steps[:] = ["Done.\nHANDOFF @cram: now do the cards"]
        thread = self.make(self.mom, [], ["wren", "cram"]).json()["thread"]
        sent = self.post(thread["id"], "@wren write", self.mom).json()
        self.rig.share("cram", "members", [self.dad.id])                          # …and now Mom cannot either
        self.rig.run_task(sent["tasks"][0]["id"])
        messages = self.read(thread["id"], self.mom)["messages"]
        self.assertEqual([t["bot"] for t in self.rig.crew.tasks.list()], ["wren"])        # no second task
        self.assertIn("wasn't allowed", messages[-1]["text"])
        self.assertEqual(messages[-1]["kind"], "system")

    def test_handoffs_cannot_loop_forever(self):
        self.rig.brain.steps[:] = ["a\nHANDOFF @cram: again", "b\nHANDOFF @wren: again", "c\nHANDOFF @cram: again",
                                   "d\nHANDOFF @wren: again"]
        thread = self.make(self.dad, [], ["wren", "cram"]).json()["thread"]
        sent = self.post(thread["id"], "@wren start", self.dad).json()
        task_id = sent["tasks"][0]["id"]
        for _ in range(MAX_HOPS + 3):
            self.rig.run_task(task_id)
            self.read(thread["id"], self.dad)
            waiting = [t for t in self.rig.crew.tasks.list() if t["status"] == "queued"]
            if not waiting:
                break
            task_id = waiting[0]["id"]
        self.assertEqual(len(self.rig.crew.tasks.list()), MAX_HOPS + 1)
        self.assertIn("wasn't allowed", self.read(thread["id"], self.dad)["messages"][-1]["text"])

    def test_a_removed_member_leaves_no_way_into_their_threads(self):
        thread = self.make(self.dad, [self.mom.id]).json()["thread"]
        self.rig.ok("DELETE", f"/api/v1/team/members/{self.mom.id}")
        view = self.read(thread["id"], self.dad)
        self.assertEqual([m["name"] for m in view["members"]], ["Dad"])
        self.assertEqual(self.post(thread["id"], "bye", self.mom).status, 401)

    def test_threads_hold_only_what_was_said_in_them_never_a_private_chat(self):
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "mom-private", "text": "my secret diagnosis"},
                    token=self.mom.token)
        thread = self.make(self.dad, [self.mom.id]).json()["thread"]
        self.post(thread["id"], "@wren draft a note", self.dad)
        raw = json.dumps(self.read(thread["id"], self.dad))
        memory = self.rig.dir / "team" / "memory.json"
        raw += memory.read_text() if memory.exists() else ""
        self.assertNotIn("secret diagnosis", raw)
        task = self.rig.crew.tasks.list()[0]
        self.assertNotIn("secret diagnosis", task["text"])

    def test_thread_files_are_private_and_messages_are_bounded(self):
        thread = self.make(self.dad).json()["thread"]
        path = self.rig.dir / "team" / "threads" / f"{thread['id']}.json"
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(self.post(thread["id"], "x" * 8001, self.dad).status, 400)
        self.assertEqual(self.post(thread["id"], "   ", self.dad).status, 400)
        self.assertEqual(self.rig.err("GET", "/api/v1/threads/not-a-thread", token=self.dad.token)[0], 403)


# ---------------------------------------------------------------- the privacy follow-up (fix pass Nov 22)

class PrivacyTests(unittest.TestCase):
    """The service's own read routes now learn who is asking before they answer (they were the open gap when the
    team-bots slice merged code-only). A member's device may use only its own routes; every conversation lives
    under its person; a member sees only the bots shared with them, and only their own work with a shared bot."""

    def setUp(self):
        self.rig = TeamRig(["answer one", "answer two", "answer three", "answer four"])
        self.a, self.b = self.rig.member("Anna"), self.rig.member("Ben")
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "diary", "text": "anna's private thing"},
                    token=self.a.token)

    def test_member_b_cannot_read_member_a_private_chat_history(self):
        mine = self.rig.ok("GET", "/api/v1/chat/history?session_id=diary", token=self.a.token)
        self.assertEqual(mine["session_id"], "diary")
        self.assertIn("anna's private thing", json.dumps(mine))
        for token, name in ((self.b.token, "diary"), (self.b.token, f"{self.a.id}.diary"), (self.rig.owner, "diary")):
            answer = self.rig.call("GET", f"/api/v1/chat/history?session_id={name}", token=token)
            self.assertNotIn("anna's private thing", answer.body.decode(), name)

    def test_nobody_but_the_member_can_name_a_members_conversation(self):
        status, _ = self.rig.err("GET", f"/api/v1/chat/history?session_id={self.a.id}.diary")
        self.assertEqual(status, 400)
        status, _ = self.rig.err("POST", "/api/v1/chat", {"session_id": f"{self.a.id}.diary", "text": "hi"})
        self.assertEqual(status, 400)

    def test_each_person_lists_only_their_own_conversations(self):
        self.rig.ok("POST", "/api/v1/chat", {"session_id": "owner-notes", "text": "owner thing"})
        anna = [s["id"] for s in self.rig.ok("GET", "/api/v1/sessions", token=self.a.token)["sessions"]]
        self.assertEqual(anna, ["diary"])
        self.assertEqual(self.rig.ok("GET", "/api/v1/sessions", token=self.b.token)["sessions"], [])
        owner = [s["id"] for s in self.rig.ok("GET", "/api/v1/sessions")["sessions"]]
        self.assertIn("owner-notes", owner)
        self.assertFalse(any(i.startswith("p-") for i in owner), owner)

    def test_a_member_cannot_read_the_history_or_memory_of_a_bot_that_is_not_shared_with_them(self):
        self.rig.bot("Wren", "drafts blog posts")
        for path in ("/api/v1/bots/wren/history", "/api/v1/bots/wren/memory", "/api/v1/bots/wren",
                     "/api/v1/bots/wren/avatar", "/api/v1/bots/nosuch"):
            self.assertEqual(self.rig.call("GET", path, token=self.b.token).status, 403, path)

    def test_the_bot_list_shows_a_member_only_the_bots_shared_with_them(self):
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.bot("Cram", "makes flash cards")
        self.rig.share("wren", "members", [self.a.id])
        ids = lambda who: [b["id"] for b in self.rig.ok("GET", "/api/v1/bots", token=who.token)["bots"]]
        self.assertEqual(ids(self.a), ["wren"])
        self.assertEqual(ids(self.b), [])
        self.assertIn("cram", [b["id"] for b in self.rig.ok("GET", "/api/v1/bots")["bots"]])

    def test_a_shared_bot_shows_each_member_only_their_own_work_with_it(self):
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.share("wren", "team")
        self.rig.ok("POST", "/api/v1/bots/wren/tasks", {"text": "draft a note about my surgery"}, token=self.a.token)
        seen = self.rig.ok("GET", "/api/v1/bots/wren", token=self.b.token)
        self.assertEqual(seen["tasks"], [])
        self.assertNotIn("surgery", json.dumps(seen))
        self.assertNotIn("surgery", json.dumps(self.rig.ok("GET", "/api/v1/bots", token=self.b.token)))
        self.assertEqual(len(self.rig.ok("GET", "/api/v1/bots/wren", token=self.a.token)["tasks"]), 1)

    def test_a_member_cannot_continue_another_members_thread_with_a_bot(self):
        self.rig.bot("Wren", "drafts blog posts")
        self.rig.share("wren", "team")
        self.rig.ok("POST", "/api/v1/bots/wren/tasks", {"text": "first draft"}, token=self.a.token)
        thread = self.rig.crew.tasks.list()[0]["thread"]
        self.assertEqual(self.rig.err("POST", "/api/v1/bots/wren/tasks", {"text": "show me", "thread": thread},
                                      token=self.b.token), (403, "forbidden"))
        self.assertEqual(self.rig.call("POST", "/api/v1/bots/wren/tasks", {"text": "again", "thread": thread},
                                       token=self.a.token).status, 200)

    def test_owner_routes_are_refused_to_a_member_with_a_way_forward(self):
        for method, path in (("GET", "/api/v1/library"), ("GET", "/api/v1/routines"), ("GET", "/api/v1/audit"),
                             ("GET", "/api/v1/nodes"), ("GET", "/api/v1/backup"), ("GET", "/api/v1/settings"),
                             ("POST", "/api/v1/slash"), ("GET", "/api/v1/commands"), ("GET", "/api/v1/templates"),
                             ("GET", "/api/v1/usage"), ("GET", "/api/v1/builds")):
            answer = self.rig.call(method, path, {} if method == "POST" else None, token=self.a.token)
            self.assertEqual(answer.status, 403, path)
            self.assertIn("ask the owner", answer.json()["error"], path)

    def test_a_route_not_on_the_team_routes_list_under_team_or_threads_defaults_deny_for_a_member(self):
        """L1: _member_gate used to return early for any path starting with /api/v1/team/ or
        /api/v1/threads/, before the TEAM_ROUTES allowlist and the default-deny ran. A route added later
        under those prefixes (or a wrong method on an existing one) was then let through unchecked instead
        of staying owner-only until explicitly shared with members, same shape as the Nov 21 hole."""
        for method, path in (("PUT", "/api/v1/team/memory/tm-00000000"), ("GET", "/api/v1/team/nonexistent"),
                             ("DELETE", "/api/v1/team"), ("PUT", "/api/v1/threads/th-00000000"),
                             ("GET", "/api/v1/threads/th-00000000/nonexistent")):
            answer = self.rig.call(method, path, {} if method in ("POST", "PUT") else None, token=self.a.token)
            self.assertEqual(answer.status, 403, path)
            self.assertIn("ask the owner", answer.json()["error"], path)

    def test_a_device_paired_for_someone_must_accept_its_invite_before_anything_else(self):
        phone = self.rig.pair("New phone", platform="android", capabilities=["chat", "status"], use=False)
        answer = self.rig.call("POST", "/api/v1/chat", {"session_id": "x", "text": "hi"}, token=phone["token"])
        self.assertEqual(answer.status, 403)
        self.assertIn("Accept your invite", answer.json()["error"])
        self.assertEqual(self.rig.call("GET", "/api/v1/chat/history?session_id=diary",
                                       token=phone["token"]).status, 403)
        self.assertEqual(self.rig.call("GET", "/api/v1/me", token=phone["token"]).status, 200)

    def test_the_owners_own_devices_keep_every_route(self):
        for path in ("/api/v1/library", "/api/v1/audit", "/api/v1/bots", "/api/v1/sessions"):
            self.assertEqual(self.rig.call("GET", path).status, 200, path)


if __name__ == "__main__":
    unittest.main()
