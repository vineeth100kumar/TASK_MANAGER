"""Sage Talk asks back (talk_api._ask_back / _answer): "Want a reminder for it?" and the yes/no/time replies.

    cd raspberry_pi && python -m unittest tests.test_talk_ask_back
"""

import asyncio
import datetime
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claude_api  # noqa: E402
import talk_api  # noqa: E402
import talk_session  # noqa: E402
import voice_command as vc  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 10, 0)
ITEMS = [{"id": "w1", "title": "Call mom", "status": "todo", "entityType": "task"},
         {"id": "w2", "title": "Pay rent", "status": "todo", "entityType": "task", "dueDate": "2026-12-12"},
         {"id": "w3", "title": "Dentist", "status": "todo", "entityType": "event", "dueDate": "2026-12-10", "dueTime": "15:00"}]


class AskBack(unittest.TestCase):
    def setUp(self):
        talk_session._sessions.clear()
        talk_api._pending.clear()
        os.environ.pop("SAGE_TALK_CHAT", None)
        self.updates = []

        async def update(table, id_, fields):
            self.updates.append((table, id_, fields))
            return {"id": id_, **fields}
        for p in (mock.patch.object(talk_api, "_now", return_value=NOW),
                  mock.patch.object(vc, "load_context", side_effect=lambda: vc.Context(ITEMS, [], [])),
                  mock.patch.object(claude_api, "update_record", update),
                  mock.patch.object(talk_api, "herald_speak", return_value=False),
                  mock.patch.object(talk_api, "_names_hidden", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def saved(self, intent, item):
        async def fake_execute(cmd, now, ctx):
            return {"saved": True, "item": item, "say": f"Added {item['title']}."}
        out = talk_api.understand("add " + item["title"], "k")
        out_cmd = talk_api._pending[out["id"]]["cmd"]
        out_cmd.intent = intent
        with mock.patch.object(vc, "execute", fake_execute):
            return asyncio.run(talk_api.commit(out["id"], None))

    def say(self, text):
        out = talk_api.understand(text, "k")
        return out, (asyncio.run(talk_api.commit(out["id"], None)) if out["id"] else None)

    def test_add_without_time_asks_and_event_asks(self):
        out = self.saved("add", ITEMS[0])
        self.assertEqual(out["ask"], {"kind": "remind", "say": "Want a reminder for it?", "options": ["Yes", "No"]})
        self.assertTrue(out["say"].endswith("Want a reminder for it?"))
        self.assertEqual(talk_session.get("k")["question"]["kind"], "remind")
        out = self.saved("event", ITEMS[2])
        self.assertEqual(out["ask"]["kind"], "event_remind")
        self.assertIn("30 minutes before", out["ask"]["say"])

    def test_no_question_when_timed_hidden_or_other_intents(self):
        self.assertNotIn("ask", self.saved("add", {**ITEMS[0], "dueTime": "09:00"}))
        self.assertNotIn("ask", self.saved("add", {**ITEMS[0], "remindAt": "2026-12-10T09:00"}))
        self.assertNotIn("ask", self.saved("add", {**ITEMS[0], "isHidden": True}))
        self.assertNotIn("ask", self.saved("remind", ITEMS[0]))
        self.assertNotIn("ask", self.saved("event", ITEMS[0]))      # an event with no time

    def test_no_event_question_when_too_soon(self):
        self.assertNotIn("ask", self.saved("event", {**ITEMS[2], "dueDate": "2026-12-09", "dueTime": "10:20"}))
        self.assertIn("ask", self.saved("event", {**ITEMS[2], "dueDate": "2026-12-09", "dueTime": "10:45"}))

    def test_no_clears_and_says_okay(self):
        self.saved("add", ITEMS[0])
        out, done = self.say("nope")
        self.assertEqual((out["say"], out["tier"], done), ("Okay.", "read", {"ok": True, "say": "Okay."}))
        self.assertNotIn("question", talk_session.get("k"))
        self.assertEqual(self.updates, [])

    def test_yes_on_dated_task_sets_reminder_at_nine(self):
        self.saved("add", ITEMS[1])
        out, done = self.say("yeah sure")
        self.assertEqual(out["tier"], "read")
        self.assertTrue(done["ok"])
        self.assertEqual(self.updates, [("workItems", "w2", {"remindAt": "2026-12-12T09:00"})])
        self.assertNotIn("created", done)            # no Undo: undo deletes the task itself
        self.assertNotIn("question", talk_session.get("k"))

    def test_yes_without_date_asks_what_time_then_a_time_answers(self):
        self.saved("add", ITEMS[0])
        out, _ = self.say("yes")
        self.assertEqual(out["say"], "What time?")
        self.assertEqual(talk_session.get("k")["question"]["kind"], "remind_time")
        self.assertEqual(self.updates, [])
        self.say("at 6")
        self.assertEqual(self.updates, [("workItems", "w1", {"remindAt": "2026-12-09T18:00"})])

    def test_time_answer_directly(self):
        self.saved("add", ITEMS[0])
        self.say("tomorrow 9")
        self.assertEqual(self.updates[0][2]["remindAt"][:10], "2026-12-10")
        self.assertTrue(self.updates[0][2]["remindAt"].endswith("T09:00"))

    def test_time_answer_uses_the_tasks_date(self):
        self.saved("add", ITEMS[1])
        self.say("at 6 pm")
        self.assertEqual(self.updates, [("workItems", "w2", {"remindAt": "2026-12-12T18:00"})])

    def test_event_yes_is_thirty_minutes_before(self):
        self.saved("event", ITEMS[2])
        self.say("yes please")
        self.assertEqual(self.updates, [("workItems", "w3", {"remindAt": "2026-12-10T14:30"})])

    def test_non_answer_clears_and_runs_normally(self):
        self.saved("add", ITEMS[0])
        out = talk_api.understand("buy milk tomorrow", "k")
        self.assertEqual(out["command"]["intent"], "add")
        self.assertNotIn("question", talk_session.get("k"))
        self.assertEqual(talk_api.understand("yes", "k")["command"]["intent"], "add")      # question is gone

    def test_expires_after_180_s(self):
        with mock.patch.object(talk_session.time, "time", return_value=1000.0):
            talk_session.note("k", "w1", "Call mom", "add")
            talk_session.ask("k", "remind", "w1", ["Yes", "No"])
        with mock.patch.object(talk_session.time, "time", return_value=1100.0):
            self.assertEqual(talk_session.get("k")["question"]["kind"], "remind")
        with mock.patch.object(talk_session.time, "time", return_value=1181.0):
            self.assertIsNone(talk_session.get("k"))

    def test_one_question_per_key_and_other_key_untouched(self):
        talk_session.note("k", "w1", "Call mom", "add")
        talk_session.ask("k", "remind", "w1", ["Yes", "No"])
        talk_session.ask("k", "event_remind", "w3", ["Yes", "No"])
        self.assertEqual(talk_session.get("k")["question"]["kind"], "event_remind")
        self.assertIsNone(talk_session.get("other"))

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_CHAT": "0"}):
            self.assertNotIn("ask", self.saved("add", ITEMS[0]))
            self.assertFalse(talk_session.ask("k", "remind", "w1", []))

class FillBack(AskBack):
    def test_bare_phrases_ask_back(self):
        cases = {"can you set a reminder": ("remind", "Sure. What should I remind you about, and when?"),
                 "Set a reminder?": ("remind", None), "remind me": ("remind", None), "can you remind me please?": ("remind", None),
                 "add a task": ("task", "Sure. What's the task?"), "create a task for me": ("task", None),
                 "add an event": ("event", "Sure. What's the event, and when?"),
                 "set an alarm": ("alarm", "Sure. What time?"), "set a timer": ("timer", "Sure. For how long?")}
        for text, (kind, say) in cases.items():
            out = talk_api.understand(text, "k")
            self.assertEqual((out["tier"], out["card"], out["id"]), ("read", None, None), text)
            self.assertEqual(out["ask"]["kind"], "fill_" + kind, text)
            self.assertEqual(out["ask"]["options"], [])
            if say:
                self.assertEqual(out["say"], say)
            self.assertEqual(talk_session.get("k")["question"]["kind"], "fill_" + kind)

    def test_follow_up_is_prefixed_and_clears(self):
        talk_api.understand("set a reminder", "k")
        out = talk_api.understand("call mom at 6", "k")
        self.assertEqual(out["heard"], "remind me call mom at 6")
        self.assertEqual((out["tier"], out["command"]["intent"]), ("create", "remind"))
        self.assertNotIn("question", talk_session.get("k") or {})
        talk_api.understand("add an event", "k")
        self.assertEqual(talk_api.understand("remind me to call mom at 6", "k")["heard"], "remind me to call mom at 6")

    def test_not_bare_unchanged(self):
        out = talk_api.understand("remind me to call mom at 6", "k")
        self.assertNotIn("ask", out)
        self.assertEqual((out["tier"], out["command"]["intent"]), ("create", "remind"))

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {"SAGE_TALK_CHAT": "0"}):
            self.assertNotIn("ask", talk_api.understand("can you set a reminder", "k"))
            self.assertIsNone(talk_session.get("k"))


if __name__ == "__main__":
    unittest.main()
