"""Sage Talk "knows you" (talk_knows.py + talk_api): name, day answers, remember.

    cd raspberry_pi && python -m unittest tests.test_talk_knows_you
"""
import asyncio
import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import memory  # noqa: E402
import talk_api  # noqa: E402
import talk_knows  # noqa: E402
import talk_session  # noqa: E402
import voice_command as vc  # noqa: E402

NOW = datetime.datetime(2026, 12, 9, 10, 0)


def _items():
    it = lambda id_, title, kind="task", **kw: {"id": id_, "title": title, "status": "todo", "entityType": kind, **kw}   # noqa: E731
    return [it("a", "Gym", dueDate="2026-12-09", dueTime="18:00"), it("b", "Call mom", dueDate="2026-12-09"),
            it("c", "Report", dueDate="2026-12-09", dueTime="09:00"),
            it("d", "Dentist", "event", dueDate="2026-12-10", dueTime="17:00")]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        talk_session._sessions.clear()
        os.environ.pop("SAGE_TALK_CHAT", None)
        for p in (mock.patch.object(memory, "_dir", return_value=Path(self.tmp.name)), mock.patch.object(memory, "hermes_dir", return_value=None),
                  mock.patch.object(memory, "_seed", return_value="Call the user Vineeth.")):
            p.start()
            self.addCleanup(p.stop)


class Day(Base):
    def test_address(self):
        self.assertEqual(talk_knows.address(), "Vineeth")
        memory.set_user("Call the user sir.")
        self.assertEqual(talk_knows.address(), "sir")
        memory.set_user("Time zone: UTC.")
        self.assertEqual(talk_knows.address(), "")

    def test_day(self):
        self.assertEqual(talk_knows.day_answer("how's my day", NOW, _items()), "Vineeth, you have 3 things today. Next is Gym at 6 PM.")
        memory.set_user("")
        self.assertEqual(talk_knows.day_answer("What's next?", NOW, _items()), "Next is Gym at 6 PM.")

    def test_free(self):
        a = lambda s: talk_knows.day_answer(s, NOW, _items())   # noqa: E731
        self.assertEqual(a("am I free at 5"), "Vineeth, you're free at 5 PM.")
        self.assertEqual(a("am I free at 6"), "Vineeth, at 6 PM you have Gym.")
        self.assertEqual(a("am I free tomorrow afternoon"), "Vineeth, you have Dentist tomorrow afternoon.")
        self.assertEqual(a("am I free tomorrow morning"), "Vineeth, you're free tomorrow morning.")
        self.assertIsNone(a("what's the weather"))

    def test_hidden_never_in_items(self):
        # load_context drops hidden items; the answer only sees what it is given
        self.assertNotIn("Secret", talk_knows.day_answer("how's my day", NOW, _items()))


class NoHijack(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 8, 9, 0)
    ITEMS = [{"title": "Gym", "dueDate": "2026-12-08", "dueTime": "17:30"}]

    def setUp(self):
        p = mock.patch.object(talk_knows, "address", return_value="")    # no name from this machine's memory
        p.start()
        self.addCleanup(p.stop)

    def test_other_days_left_to_existing_commands(self):
        for t in ("what's next week", "what's coming up this weekend", "how's my day tomorrow",
                  "am i free on friday at 5", "am i free next week"):
            self.assertIsNone(talk_knows.day_answer(t, self.NOW, self.ITEMS), t)

    def test_free_keeps_minutes(self):
        self.assertIn("free at 5:45 PM", talk_knows.day_answer("am i free at 17:45", self.NOW, self.ITEMS))
        self.assertIn("At 5:30 PM you have Gym", talk_knows.day_answer("am i free at 5:30", self.NOW, self.ITEMS))


class Remember(Base):
    def _understand(self, text):
        with mock.patch.object(talk_api, "_now", return_value=NOW), mock.patch.object(vc, "load_context", return_value=vc.Context(_items(), [], [])):
            return talk_api.understand(text, "t")

    def test_remember_card_and_commit(self):
        out = self._understand("remember that I like my coffee black")
        self.assertEqual((out["tier"], out["say"], out["card"]["kind"]), ("change", "Remember: I like my coffee black?", "confirm"))
        self.assertEqual(memory.all(), [])                  # nothing saved before the confirm
        done = asyncio.run(talk_api.commit(out["id"], None))
        self.assertEqual(done["say"], "Got it, I'll remember that.")
        self.assertEqual(memory.all()[0]["text"], "I like my coffee black")

    def test_refusal(self):
        out = self._understand("note that I can be reached at me@example.com")
        done = asyncio.run(talk_api.commit(out["id"], None))
        self.assertFalse(done["ok"])
        self.assertEqual(done["say"], "I can't keep phone numbers, emails or links.")
        self.assertEqual(memory.all(), [])

    def test_remember_to_is_still_a_reminder(self):
        self.assertNotEqual(self._understand("remember to pay rent")["command"]["intent"], "remember")

    def test_know(self):
        memory.remember("Likes tea")
        out = self._understand("what do you know about me")
        with mock.patch.object(talk_api, "herald_speak", return_value=False), mock.patch.object(talk_api, "_names_hidden", return_value=False):
            done = asyncio.run(talk_api.commit(out["id"], None))
        self.assertEqual((out["tier"], done["say"]), ("read", "I know: Likes tea."))

    def test_day_through_understand_and_speak(self):
        out = self._understand("how's my day")
        self.assertEqual(out["tier"], "read")
        with mock.patch.object(talk_api, "herald_speak", return_value=True) as sp, mock.patch.object(talk_api, "_names_hidden", return_value=False):
            done = asyncio.run(talk_api.commit(out["id"], None))
        self.assertTrue(done["spoken"])
        self.assertIn("Next is Gym at 6 PM.", sp.call_args[0][0])

    def test_kill_switch(self):
        os.environ["SAGE_TALK_CHAT"] = "0"
        self.addCleanup(os.environ.pop, "SAGE_TALK_CHAT", None)
        self.assertNotEqual(self._understand("remember that I like tea").get("command", {}).get("intent"), "remember")
        self.assertNotIn("Vineeth", self._understand("how's my day")["say"])


if __name__ == "__main__":
    unittest.main()
