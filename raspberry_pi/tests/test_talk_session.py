"""Sage Talk follow-ups (talk_session.py and talk_api.understand): "make it 7", "mark it done".

    cd raspberry_pi && python -m unittest tests.test_talk_session
"""

import asyncio
import datetime
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import talk_api  # noqa: E402
import talk_session  # noqa: E402
import voice_command as vc  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 10, 0)


def _ctx():
    item = lambda id_, title: {"id": id_, "title": title, "status": "todo", "entityType": "task"}   # noqa: E731
    return vc.Context([item("w1", "Call mom"), item("w2", "Buy milk")], [], [])


class Session(unittest.TestCase):
    def setUp(self):
        talk_session._sessions.clear()
        os.environ.pop("SAGE_TALK_CHAT", None)

    def test_note_get_clear(self):
        self.assertIsNone(talk_session.get("a"))
        talk_session.note("a", "w1", "Call mom", "add")
        got = talk_session.get("a")
        self.assertEqual((got["last_item_id"], got["last_title"], got["last_intent"]), ("w1", "Call mom", "add"))
        self.assertIsNone(talk_session.get("b"))
        talk_session.clear("a")
        self.assertIsNone(talk_session.get("a"))

    def test_expires_after_180_s_idle(self):
        with mock.patch.object(talk_session.time, "time", return_value=1000.0):
            talk_session.note("a", "w1", "Call mom", "add")
        with mock.patch.object(talk_session.time, "time", return_value=1179.0):
            self.assertIsNotNone(talk_session.get("a"))
        with mock.patch.object(talk_session.time, "time", return_value=1181.0):
            self.assertIsNone(talk_session.get("a"))

    def test_kill_switch(self):
        talk_session.note("a", "w1", "Call mom", "add")
        with mock.patch.dict(os.environ, {"SAGE_TALK_CHAT": "0"}):
            self.assertIsNone(talk_session.get("a"))
        self.assertIsNotNone(talk_session.get("a"))

    def test_no_key_means_default(self):
        talk_session.note("", "w1", "Call mom", "add")
        self.assertIsNotNone(talk_session.get("default"))


class FollowUp(unittest.TestCase):
    def setUp(self):
        talk_session._sessions.clear()
        os.environ.pop("SAGE_TALK_CHAT", None)
        talk_api._pending.clear()
        self.patches = [mock.patch.object(talk_api, "_now", return_value=NOW),
                        mock.patch.object(vc, "load_context", side_effect=lambda *a, **k: _ctx())]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def ask(self, text, key="k"):
        return talk_api.understand(text, key)

    def test_phrasings_resolve_to_last_item(self):
        cases = [("make it 7", "move", None, "07:00"), ("push it to tomorrow", "move", "2026-12-10", None),
                 ("move that to friday", "move", "2026-12-11", None), ("move this to 5pm", "move", None, "17:00"),
                 ("reschedule it for monday", "move", "2026-12-14", None), ("mark it done", "complete", None, None),
                 ("done with it", "complete", None, None), ("finish that", "complete", None, None),
                 ("mark that as complete", "complete", None, None), ("snooze it", "snooze", None, None),
                 ("do the same tomorrow", "move", "2026-12-10", None)]
        for text, intent, date, time in cases:
            with self.subTest(text):
                talk_session.note("k", "w1", "Call mom", "add")
                out = self.ask(text)
                self.assertEqual(out["command"]["intent"], intent)
                self.assertEqual(out["tier"], "change")
                self.assertEqual(out["card"]["kind"], "confirm")
                self.assertEqual(out["command"].get("date"), date)
                self.assertEqual(out["command"].get("time"), time)
                entry = talk_api._pending[out["id"]]
                self.assertEqual(entry["cmd"].target_id, "w1")
                self.assertIn("Call mom", out["say"])

    def test_without_session_nothing_changes(self):
        self.assertEqual(self.ask("mark it done")["tier"], "change")      # the old card path
        self.assertIsNone(talk_api._pending[self.ask("mark it done")["id"]]["cmd"].target_id)
        self.assertEqual(self.ask("make it 7")["command"]["intent"], "add")

    def test_other_key_and_kill_switch(self):
        talk_session.note("k", "w1", "Call mom", "add")
        self.assertIsNone(talk_api._pending[self.ask("mark it done", "other")["id"]]["cmd"].target_id)
        with mock.patch.dict(os.environ, {"SAGE_TALK_CHAT": "0"}):
            self.assertEqual(self.ask("make it 7")["command"]["intent"], "add")

    def test_rules_target_wins(self):
        talk_session.note("k", "w1", "Call mom", "add")
        out = self.ask("mark buy milk done")
        self.assertEqual(talk_api._pending[out["id"]]["cmd"].target_id, "w2")

    def test_item_gone_is_not_resolved(self):
        talk_session.note("k", "w9", "Old thing", "add")
        out = self.ask("mark it done")
        self.assertIsNone(talk_api._pending[out["id"]]["cmd"].target_id)

    def test_commit_notes_the_item(self):
        async def fake_execute(cmd, now, ctx):
            return {"saved": True, "item": {"id": "w7", "title": "Pay rent"}, "say": "Added Pay rent."}
        out = self.ask("add pay rent")
        with mock.patch.object(vc, "execute", fake_execute), mock.patch.object(talk_api, "herald_speak", return_value=False), \
                mock.patch.object(talk_api, "_names_hidden", return_value=False):
            asyncio.run(talk_api.commit(out["id"], None))
        got = talk_session.get("k")
        self.assertEqual((got["last_item_id"], got["last_title"], got["last_intent"]), ("w7", "Pay rent", "add"))


class TitleWithWhen(unittest.TestCase):
    """A date or time inside the remembered title must not be read as the new one."""

    def setUp(self):
        talk_session._sessions.clear()
        os.environ.pop("SAGE_TALK_CHAT", None)

    def _run(self, title, text):
        item = {"id": "w1", "title": title, "status": "todo", "entityType": "task"}
        ctx = vc.Context([item], [], [])
        talk_session.note("k", "w1", title, "add")
        return talk_api._follow_up(text, vc.understand(text, NOW, ctx, use_ai=False), ctx, NOW, "k").public()

    def test_time_in_title(self):
        got = self._run("Dentist at 3pm", "make it 7")
        self.assertEqual((got["intent"], got.get("time"), got.get("target")), ("move", "07:00", "Dentist at 3pm"))
        got = self._run("Dentist at 3pm", "move it to tomorrow")
        self.assertEqual((got.get("date"), got.get("time")), ("2026-12-10", None))
        self.assertEqual(self._run("Dentist at 3pm", "snooze it 1 hour")["intent"], "snooze")
        self.assertNotIn("time", self._run("Dentist at 3pm", "mark it done"))

    def test_date_in_title(self):
        got = self._run("Pay rent friday", "make it 7")
        self.assertEqual((got.get("date"), got.get("time")), (None, "07:00"))


if __name__ == "__main__":
    unittest.main()
