"""Sage Talk's commands (talk_api.py): understand, commit and undo. Rules only,
no AI; nothing changes before commit; undo reaches only what Talk just made.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import datetime
import os
import threading
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

client = db_server = claude_api = talk_api = access_gate = vc = va = None
PASSWORD = "1234"
UTC = datetime.timezone.utc


def setUpModule():
    global client, db_server, claude_api, talk_api, access_gate, vc, va
    if "db_server" not in sys.modules:
        os.environ["SAGE_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "talk_commands.db")
        os.environ["SAGE_GAS_URL"] = "http://127.0.0.1:9/none"
    import access_gate as _ag
    import claude_api as _ca
    import db_server as _db
    import talk_api as _ta
    import voice_assistant as _va
    import voice_command as _vc
    access_gate, claude_api, db_server, talk_api, va, vc = _ag, _ca, _db, _ta, _va, _vc
    client = TestClient(db_server.app)


class TalkCommands(unittest.TestCase):
    def setUp(self):
        self.ai = [mock.patch.object(vc, "ask_llm", side_effect=RuntimeError("no AI on the Talk path")),
                   mock.patch.object(vc, "_ask_groq", side_effect=RuntimeError("no Groq on the Talk path")),
                   mock.patch.object(va, "ask_groq", side_effect=RuntimeError("no Groq on the Talk path"))]
        patches = [mock.patch.object(db_server, "API_SECRET", ""),
                   mock.patch.object(db_server.notifier, "_tz", return_value=UTC)]
        self.started = [p.start() for p in self.ai + patches]
        for p in self.ai + patches:
            self.addCleanup(p.stop)
        talk_api._pending.clear()
        talk_api._created.clear()
        self.wipe()
        self.addCleanup(self.wipe)

    def wipe(self):
        client.post("/api/sync/clear", content='{"confirm": "DELETE"}')

    def post(self, path, body):
        r = client.post(path, json=body)
        return r

    def understand(self, text):
        r = self.post("/api/talk/understand", {"text": text})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def commit(self, id_, choice=None):
        body = {"id": id_} if choice is None else {"id": id_, "choice": choice}
        r = self.post("/api/talk/commit", body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def rows(self, table="workItems"):
        return claude_api._rows(table)

    def add(self, **fields):
        import asyncio
        fields.setdefault("status", "todo")
        return asyncio.run(claude_api.create_record("workItems", {"entityType": "task", **fields}))

    def status_of(self, item_id):
        return next(r for r in self.rows() if r["id"] == item_id)["status"]

    # --- the tiers ---

    def test_read_answers_and_changes_nothing(self):
        self.add(title="Call mom", dueDate=datetime.date.today().isoformat())
        u = self.understand("what's on today")
        self.assertEqual((u["tier"], u["card"]), ("read", None))
        self.assertEqual(u["command"]["intent"], "query")
        done = self.commit(u["id"])
        self.assertTrue(done["ok"])
        self.assertIn("Call mom", done["say"])
        self.assertNotIn("created", done)

    def test_create_waits_for_commit_then_saves_and_can_be_undone(self):
        u = self.understand("tomorrow 5pm call mom urgent")
        self.assertEqual(u["tier"], "create")
        self.assertEqual(self.rows(), [])                     # understanding changes nothing
        done = self.commit(u["id"])
        self.assertTrue(done["ok"])
        self.assertEqual(done["created"]["table"], "workItems")
        self.assertEqual([r["title"] for r in self.rows()], ["Call mom"])
        r = self.post("/api/talk/undo", done["created"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.rows(), [])

    def test_a_note_is_created_and_undone_from_the_notes_table(self):
        u = self.understand("note: idea for the reel")
        self.assertEqual(u["tier"], "create")
        done = self.commit(u["id"])
        self.assertEqual(done["created"]["table"], "notes")
        self.assertEqual(len(self.rows("notes")), 1)
        self.assertEqual(self.post("/api/talk/undo", done["created"]).status_code, 200)
        self.assertEqual(self.rows("notes"), [])

    def test_change_needs_a_yes_before_anything_changes(self):
        item = self.add(title="Call mom")
        u = self.understand("mark call mom done")
        self.assertEqual((u["tier"], u["card"]["kind"]), ("change", "confirm"))
        self.assertEqual(self.status_of(item["id"]), "todo")
        done = self.commit(u["id"])
        self.assertTrue(done["ok"])
        self.assertEqual(self.status_of(item["id"]), "done")
        self.assertNotIn("created", done)                      # a change is never undoable

    def test_a_commit_runs_once(self):
        self.add(title="Call mom")
        u = self.understand("mark call mom done")
        self.assertTrue(self.commit(u["id"])["ok"])
        self.assertFalse(self.commit(u["id"])["ok"])

    def test_the_stored_command_runs_not_the_text_or_the_clock(self):
        u = self.understand("call mom tomorrow")
        expected = (datetime.datetime.now(UTC).date() + datetime.timedelta(days=1)).isoformat()
        later = datetime.datetime.now(UTC) + datetime.timedelta(days=10)
        with mock.patch.object(talk_api, "_now", return_value=later), \
                mock.patch.object(vc, "understand", side_effect=AssertionError("understood again")), \
                mock.patch.object(vc, "understand_rules", side_effect=AssertionError("understood again")):
            done = self.commit(u["id"])
        self.assertTrue(done["ok"])
        self.assertEqual(self.rows()[0]["dueDate"], expected)

    def test_blocked_deletes_do_nothing(self):
        item = self.add(title="Call mom")
        for text in ("delete call mom", "remove the call mom task", "clear my inbox", "cancel call mom"):
            u = self.understand(text)
            self.assertEqual(u["tier"], "blocked", text)
            self.assertIsNone(u["id"])
        self.assertEqual(self.status_of(item["id"]), "todo")
        self.assertEqual(len(self.rows()), 1)

    def test_blocked_intents_and_unknown_intents(self):
        self.assertEqual(talk_api.TASK_TIER["delete"], "blocked")
        self.assertEqual(talk_api.TASK_TIER.get("something_new", "change"), "change")
        cmd = vc.Command("x")
        cmd.intent, cmd.confidence, cmd.title = "archive", 0.9, "x"
        with mock.patch.object(vc, "understand", return_value=cmd):
            u = self.understand("do the odd thing")
        self.assertEqual(u["tier"], "change")

    def test_hidden_items_are_never_matched_or_spoken(self):
        item = self.add(title="Secret surprise party", isHidden=True, dueDate=datetime.date.today().isoformat())
        u = self.understand("what's on today")
        self.assertNotIn("Secret", self.commit(u["id"])["say"])
        u = self.understand("mark secret surprise party done")
        self.assertEqual(u["tier"], "change")
        self.assertEqual(u["card"]["kind"], "unsure")
        self.assertNotIn("Secret", str(u["card"]))
        self.assertEqual(self.status_of(item["id"]), "todo")

    # --- cards ---

    def test_several_matches_ask_which_one(self):
        mom = self.add(title="Call mom")
        dentist = self.add(title="Call dentist")
        u = self.understand("mark call done")
        self.assertEqual(u["card"]["kind"], "pick")
        self.assertEqual(len(u["card"]["options"]), 2)
        self.assertFalse(self.commit(u["id"])["ok"])           # no choice, nothing done
        self.assertEqual({self.status_of(mom["id"]), self.status_of(dentist["id"])}, {"todo"})
        label = {o["choice"]: o["label"] for o in u["card"]["options"]}
        pick = next(n for n, t in label.items() if t == "Call dentist")
        self.assertTrue(self.commit(u["id"], pick)["ok"])
        self.assertEqual((self.status_of(mom["id"]), self.status_of(dentist["id"])), ("todo", "done"))

    def test_unclear_words_offer_the_inbox(self):
        u = self.understand("uh")
        self.assertEqual((u["tier"], u["card"]["kind"]), ("change", "unsure"))
        self.assertEqual(u["card"]["options"][-1], {"label": "Save to Inbox as typed", "choice": 0})
        self.assertLessEqual(len(u["card"]["options"]), 4)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.commit(u["id"])["ok"])
        done = self.commit(u["id"], 0)
        self.assertTrue(done["ok"])
        self.assertEqual(self.rows()[0]["labels"], ["check"])
        self.assertEqual(done["created"]["table"], "workItems")

    def test_a_choice_must_be_one_the_card_offered(self):
        self.add(title="Call mom")
        u = self.understand("mark call mom done")
        self.assertFalse(self.commit(u["id"], 1)["ok"])
        self.assertTrue(self.commit(u["id"])["ok"])
        u = self.understand("uh")
        self.assertFalse(self.commit(u["id"], 7)["ok"])

    # --- undo ---

    def test_undo_only_reaches_what_talk_made_and_only_that_record(self):
        mine = self.add(title="Made elsewhere")
        r = self.post("/api/talk/undo", {"table": "workItems", "id": mine["id"]})
        self.assertEqual(r.status_code, 403)
        done = self.commit(self.understand("buy milk")["id"])
        other = self.commit(self.understand("buy bread")["id"])
        self.assertEqual(self.post("/api/talk/undo", done["created"]).status_code, 200)
        self.assertEqual(sorted(r["title"] for r in self.rows()), ["Buy bread", "Made elsewhere"])
        self.assertEqual(self.post("/api/talk/undo", done["created"]).status_code, 403)   # once only
        self.assertEqual(self.post("/api/talk/undo", other["created"]).status_code, 200)
        self.assertEqual(self.post("/api/talk/undo", {"table": "projects", "id": "inbox"}).status_code, 403)

    def test_undo_expires_after_60_seconds(self):
        done = self.commit(self.understand("buy milk")["id"])
        late = self.commit(self.understand("buy bread")["id"])
        t0 = talk_api._clock()
        with mock.patch.object(talk_api, "_clock", return_value=t0 + 59):
            self.assertEqual(self.post("/api/talk/undo", done["created"]).status_code, 200)
        with mock.patch.object(talk_api, "_clock", return_value=t0 + 61):
            self.assertEqual(self.post("/api/talk/undo", late["created"]).status_code, 403)
        self.assertEqual([r["title"] for r in self.rows()], ["Buy bread"])

    def test_an_understood_command_expires_after_2_minutes_and_the_store_is_bounded(self):
        u = self.understand("buy milk")
        t0 = talk_api._clock()
        with mock.patch.object(talk_api, "_clock", return_value=t0 + 121):
            self.assertFalse(self.commit(u["id"])["ok"])
        self.assertEqual(self.rows(), [])
        for _ in range(talk_api.MAX_PENDING + 20):
            self.understand("buy milk")
        self.assertLessEqual(len(talk_api._pending), talk_api.MAX_PENDING)
        self.assertFalse(self.commit("no-such-id")["ok"])

    # --- phase 5 hardening ---

    def test_a_double_tap_commits_once(self):
        u = self.understand("buy milk")

        async def both():
            return await asyncio.gather(talk_api.commit(u["id"], None), talk_api.commit(u["id"], None))
        first, second = asyncio.run(both())
        self.assertEqual(sorted([first["ok"], second["ok"]]), [False, True])
        self.assertEqual([r["title"] for r in self.rows()], ["Buy milk"])

    def test_the_60_second_undo_and_2_minute_commit_edges(self):
        t0 = talk_api._clock()
        a = self.commit(self.understand("buy milk")["id"])
        b = self.commit(self.understand("buy bread")["id"])
        with mock.patch.object(talk_api, "_clock", return_value=t0 + 60):
            self.assertEqual(self.post("/api/talk/undo", a["created"]).status_code, 200)          # at 60 s: still allowed
        with mock.patch.object(talk_api, "_clock", return_value=t0 + 60.5):
            self.assertEqual(self.post("/api/talk/undo", b["created"]).status_code, 403)
        u = self.understand("buy eggs")
        with mock.patch.object(talk_api, "_clock", return_value=t0 + 119):
            self.assertTrue(self.commit(u["id"])["ok"])
        u = self.understand("buy rice")
        with mock.patch.object(talk_api, "_clock", return_value=talk_api._pending[u["id"]]["at"] + 121):
            done = self.commit(u["id"])
        self.assertFalse(done["ok"])
        self.assertIn("ran out of time", done["say"])
        self.assertNotIn("Buy rice", [r["title"] for r in self.rows()])

    def test_a_very_long_transcript_is_cut_before_the_rules_read_it(self):
        u = self.understand("buy milk " + "and more " * 2000)
        self.assertLessEqual(len(u["heard"]), 300)
        self.assertEqual(self.understand("   ")["say"], "I didn't catch anything.")

    # --- the app runs these ---

    def test_alarms_and_timers_go_back_to_the_page(self):
        # The rules never produce these on the Pi (the page's parseVoice takes them first); a
        # parsed one is handed back, never run here.
        with mock.patch.object(va, "execute", new=mock.AsyncMock(side_effect=AssertionError("ran on the Pi"))):
            with mock.patch.object(va, "parse_device", return_value={"intent": "timer_start", "seconds": 600}):
                u = self.understand("timer")
            self.assertEqual((u["tier"], u["client"], u["id"]), ("create", {"kind": "timer_start", "seconds": 600}, None))
            with mock.patch.object(va, "parse_device", return_value={"intent": "alarm_cancel", "time": "18:00", "all": False}):
                u = self.understand("alarm")
        self.assertEqual((u["tier"], u["client"]["kind"]), ("change", "alarm_cancel"))

    def test_a_device_command_runs_the_stored_one_with_no_ai(self):
        ran = mock.AsyncMock(return_value={"say": "Louder"})
        u = self.understand("volume up")
        self.assertEqual(u["tier"], "read")
        with mock.patch.object(va, "parse_device", side_effect=AssertionError("parsed again")), \
                mock.patch.object(va, "execute", new=ran):
            done = self.commit(u["id"])
        self.assertEqual(done, {"success": True, "ok": True, "say": "Louder"})
        ran.assert_awaited_once()
        self.assertEqual(ran.await_args.args[0]["intent"], "volume")

    def test_no_ai_and_no_network_on_the_talk_path(self):
        self.add(title="Call mom")
        net = [mock.patch("httpx.AsyncClient.send", side_effect=AssertionError("network")),
               mock.patch("httpx.Client.send", side_effect=AssertionError("network"))]
        for p in net:
            p.start()
            self.addCleanup(p.stop)
        for text in ("buy milk", "mark call mom done", "what's on today", "uh", "snooze the gym", "volume up", "hmm okay"):
            u = self.understand(text)
            if u["id"]:
                self.commit(u["id"], 0 if (u["card"] or {}).get("kind") == "unsure" else None)
        for mocked in self.started[:3]:
            mocked.assert_not_called()

    def test_understand_on_a_thread_with_commit_and_undo_on_the_loop(self):
        errors = []

        def worker():
            try:
                for _ in range(15):
                    self.understand("buy milk")
            except Exception as e:      # a dict changed size during iteration, for one
                errors.append(e)

        async def loop_side():
            for _ in range(15):
                u = talk_api.understand("buy milk")
                done = await talk_api.commit(u["id"], None)
                if done.get("created"):
                    await talk_api.undo(done["created"]["table"], done["created"]["id"])
                await asyncio.sleep(0)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        asyncio.run(loop_side())
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(len(talk_api._pending), talk_api.MAX_PENDING)

    def test_the_talk_alarm_and_timer_routes_need_the_clock(self):
        self.assertEqual(client.post("/api/talk/timer", json={"action": "start", "seconds": 60}).status_code, 409)
        self.assertEqual(client.get("/api/talk/ring").status_code, 409)


class TalkTokenScope(unittest.TestCase):
    """A Talk token reaches the Talk routes (new ones too) and nothing else."""

    def setUp(self):
        stored = access_gate.hash_password(PASSWORD, iterations=1000)
        for target, attr, value in ((access_gate, "PASSWORD_HASH", stored), (access_gate, "enabled", True),
                                    (access_gate, "ASK_EVERY_OPEN", False), (db_server, "API_SECRET", "")):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        talk_api._failures.clear()
        self.anon = TestClient(db_server.app, follow_redirects=False)
        me = TestClient(db_server.app, follow_redirects=False)
        me.post("/login", data={"password": PASSWORD, "next": "/"})
        self.token = me.post("/api/talk/token", json={}).json()["token"]
        self.headers = {"X-Talk-Token": self.token}
        self.addCleanup(lambda: talk_api.revoke(talk_api.listing()[0]["id"]))

    def test_the_new_routes_take_the_token_and_not_a_stranger(self):
        for method, path, body in (("post", "/api/talk/understand", {"text": "hi"}), ("post", "/api/talk/commit", {"id": "x"}),
                                   ("post", "/api/talk/undo", {"table": "workItems", "id": "x"}),
                                   ("get", "/api/talk/alarm", None), ("post", "/api/talk/timer", {"action": "cancel"}),
                                   ("get", "/api/talk/ring", None)):
            self.assertEqual(getattr(self.anon, method)(path, **({"json": body} if body else {})).status_code, 401, path)
            r = getattr(self.anon, method)(path, headers=self.headers, **({"json": body} if body else {}))
            self.assertNotIn(r.status_code, (401, 303), path)

    def test_other_apis_stay_closed_to_it(self):
        for method, path in (("post", "/api/voice"), ("post", "/api/voice/command"), ("get", "/api/desk/alarms"),
                             ("post", "/api/desk/timer"), ("delete", "/api/desk/alarms/x"), ("get", "/api/sync/all"),
                             ("get", "/api/talk/tokens"), ("post", "/api/talk/token")):
            r = getattr(self.anon, method)(path, headers=self.headers)
            self.assertIn(r.status_code, (401, 303), path)

    def test_the_timer_route_never_returns_the_clocks_token(self):
        with mock.patch("desk.run.running", return_value=True), \
                mock.patch("desk.run.timer", new=mock.AsyncMock()), \
                mock.patch.object(db_server.desk, "ENABLED", True):
            r = self.anon.post("/api/talk/timer", json={"action": "cancel"}, headers=self.headers)
        self.assertEqual((r.status_code, r.json()), (200, {"success": True}))

    def make_alarm(self):
        r = self.anon.post("/api/talk/alarm", json={"time": "07:30", "days": [], "label": "Wake", "enabled": True}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_alarm_update_keeps_only_enabled(self):
        alarm = self.make_alarm()["alarm"]
        r = self.anon.put(f"/api/talk/alarm/{alarm['id']}", headers=self.headers,
                          json={"enabled": False, "time": "09:00", "label": "Hacked", "title": "x", "status": "done"})
        self.assertEqual(r.status_code, 200, r.text)
        after = r.json()["alarm"]
        self.assertFalse(after["enabled"])
        self.assertEqual((after["time"], after["label"]), (alarm["time"], alarm["label"]))

    def test_a_talk_token_cannot_delete_a_normal_task_as_an_alarm(self):
        item = asyncio.run(claude_api.create_record("workItems", {"entityType": "task", "title": "Keep me", "status": "todo"}))
        try:
            r = self.anon.delete(f"/api/talk/alarm/{item['id']}", headers=self.headers)
            self.assertEqual(r.status_code, 404, r.text)
            self.assertIn("Keep me", [x["title"] for x in claude_api._rows("workItems")])
        finally:
            client.post("/api/sync/clear", content='{"confirm": "DELETE"}')

    def test_alarm_ring_and_timer_answers_carry_no_status_or_token(self):
        made = self.make_alarm()
        listed = self.anon.get("/api/talk/alarm", headers=self.headers)
        with mock.patch("desk.run.running", return_value=True), \
                mock.patch("desk.run.timer", new=mock.AsyncMock()), \
                mock.patch("desk.run.ringing", new=mock.AsyncMock(return_value=True)), \
                mock.patch("desk.run.status", return_value={"state": {"ringing": True}, "token": "SECRET", "status": {}}), \
                mock.patch.object(db_server.desk, "ENABLED", True):
            ring_get = self.anon.get("/api/talk/ring", headers=self.headers)
            ring_post = self.anon.post("/api/talk/ring", json={"action": "stop"}, headers=self.headers)
            timer = self.anon.post("/api/talk/timer", json={"action": "cancel"}, headers=self.headers)
        self.assertEqual(ring_get.json(), {"success": True, "ringing": True})
        self.assertEqual(ring_post.json(), {"success": True})
        self.assertEqual(timer.json(), {"success": True})
        for body in (made, listed.json()):
            self.assertNotIn("SECRET", str(body))
            self.assertFalse({"token", "status", "state"} & set(body), body)


class TalkGateWiring(unittest.TestCase):
    """The small-model gate inside /understand: it only picks among what the rules made, never
    runs on rules at 0.9 or more, and None from it leaves Phase 3's cards. Gate answers are faked."""
    setUp = TalkCommands.setUp
    wipe, post, understand, commit, rows, add, status_of = (TalkCommands.wipe, TalkCommands.post, TalkCommands.understand,
                                                            TalkCommands.commit, TalkCommands.rows, TalkCommands.add,
                                                            TalkCommands.status_of)

    def gate(self, **answers):
        import talk_gate
        calls = {}
        for name in ("pick_one", "confirm_intent", "am_pm"):
            m = mock.patch.object(talk_gate, name, side_effect=lambda *a, _n=name: answers.get(_n))
            calls[name] = m.start()
            self.addCleanup(m.stop)
        m = mock.patch.object(talk_gate, "available", return_value=True)
        m.start()
        self.addCleanup(m.stop)
        return calls

    def test_off_means_phase_3_cards_and_no_questions(self):
        import talk_gate
        self.add(title="Call mom")
        self.add(title="Call dentist")
        with mock.patch.dict(os.environ, {"SAGE_TALK_LLM": ""}), \
                mock.patch.object(talk_gate.llama_helper, "ask", side_effect=AssertionError("asked")):
            u = self.understand("mark call done")
            self.assertEqual(u["card"]["kind"], "pick")
            self.assertEqual(self.understand("tea at 5")["card"], None)

    def test_a_tie_is_settled_by_the_model_and_patches_the_stored_command(self):
        mom = self.add(title="Call mom")
        dentist = self.add(title="Call dentist")
        calls = self.gate(pick_one=2)
        u = self.understand("mark call done")
        labels = calls["pick_one"].call_args[0][1]
        self.assertEqual(sorted(labels), ["Call dentist", "Call mom"])
        chosen = {"Call mom": mom, "Call dentist": dentist}[labels[1]]
        self.assertEqual(u["card"]["kind"], "confirm")         # a change still waits for a Yes
        self.assertEqual(u["tier"], "change")
        self.assertEqual(self.status_of(chosen["id"]), "todo")
        self.assertTrue(self.commit(u["id"])["ok"])
        self.assertEqual(self.status_of(chosen["id"]), "done")
        other = mom if chosen is dentist else dentist
        self.assertEqual(self.status_of(other["id"]), "todo")

    def test_a_tie_with_no_sure_answer_stays_a_card(self):
        self.add(title="Call mom")
        self.add(title="Call dentist")
        for answer in (None, 0):
            self.gate(pick_one=answer)
            self.assertEqual(self.understand("mark call done")["card"]["kind"], "pick")

    def test_a_middling_score_is_asked_yes_or_no(self):
        calls = self.gate(confirm_intent=False)
        u = self.understand("remind me to call mom")           # a reminder with no time: 0.6
        self.assertEqual(calls["confirm_intent"].call_count, 1)
        self.assertEqual(u["card"]["kind"], "unsure")           # "no" becomes the card
        self.assertEqual(u["card"]["options"][-1]["choice"], 0)
        self.gate(confirm_intent=True)
        u = self.understand("remind me to call mom")
        self.assertIsNone(u["card"])
        self.assertTrue(self.commit(u["id"])["ok"])
        self.gate(confirm_intent=None)
        self.assertIsNone(self.understand("remind me to call mom")["card"])   # unsure: as before

    def test_a_bare_hour_the_model_agrees_on_is_unchanged(self):
        self.gate(am_pm="am")                                   # the rules guess 07:00 too
        u = self.understand("remind me to call mom tomorrow at 7")
        self.assertIsNone(u["card"])
        self.assertEqual(u["command"]["time"], "07:00")
        self.assertEqual(self.commit(u["id"])["created"]["table"], "workItems")
        self.gate(am_pm=None)
        self.assertEqual(self.understand("remind me to call mom tomorrow at 7")["command"]["time"], "07:00")

    def test_a_disagreeing_am_pm_becomes_a_card_and_writes_nothing_until_tapped(self):
        self.gate(am_pm="pm")                                   # the rules guess 07:00, the model says 19:00
        before = len(self.rows("workItems"))
        u = self.understand("remind me to call mom tomorrow at 7")
        self.assertEqual(u["command"]["time"], "07:00")         # the model changed nothing by itself
        self.assertEqual(u["card"]["kind"], "unsure")
        self.assertEqual([o["label"] for o in u["card"]["options"][:2]], ["7:00 AM", "7:00 PM"])
        self.assertEqual(len(self.rows("workItems")), before)
        self.assertFalse(self.commit(u["id"])["ok"])            # no tap, no write
        self.assertEqual(len(self.rows("workItems")), before)
        done = self.commit(u["id"], 2)
        self.assertTrue(done["ok"])
        self.assertEqual(len(self.rows("workItems")), before + 1)
        self.assertEqual(sorted(r.get("dueTime") for r in self.rows("workItems"))[-1], "19:00")

    def test_rules_at_90_or_more_are_never_asked(self):
        calls = self.gate(confirm_intent=False, pick_one=1, am_pm="pm")
        u = self.understand("note: idea for the reel")        # 0.92
        self.assertIsNone(u["card"])
        self.assertEqual(u["command"]["engine"], "rules")
        self.add(title="Call mom")
        self.understand("mark call mom done")                   # one clear match, 0.95
        self.assertEqual([c.call_count for c in calls.values()], [0, 0, 0])

    def test_no_cloud_ai_is_reached(self):
        self.gate(confirm_intent=True)
        self.understand("remind me to call mom")                # setUp makes any ask_llm or Groq call raise


if __name__ == "__main__":
    unittest.main()
