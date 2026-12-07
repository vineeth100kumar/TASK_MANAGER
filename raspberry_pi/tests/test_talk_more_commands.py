"""Sage Talk's extra commands: volume and music (run on the Pi), the spoken question forms
(tasks left, reminders, events, the week), and Herald speaking answers at home. Rules only, no AI.

    cd raspberry_pi && python -m unittest tests.test_talk_more_commands
"""

import asyncio
import datetime
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_talk_commands as base  # noqa: E402  (sets up the app and the temp database)

NOW = datetime.datetime(2026, 12, 6, 10, 0, tzinfo=datetime.timezone.utc)   # a Sunday
TODAY, TOMORROW, YESTERDAY = "2026-12-06", "2026-12-07", "2026-12-05"

setUpModule = base.setUpModule

# phrase -> (intent for a device command, or the query kind)
DEVICE_PHRASES = {
    "volume 40": "volume", "turn it up": "volume", "turn the volume down a bit": "volume", "mute": "volume",
    "unmute": "volume", "max volume": "volume", "play": "music", "pause the music": "music", "resume": "music",
    "skip": "music", "next song": "music", "previous song": "music", "shuffle on": "music", "what's playing": "now_playing",
}
QUERY_PHRASES = {
    "what tasks are remaining today": "tasks", "what's left for today": "tasks", "what do I have left to do": "tasks",
    "what are my reminders for today": "reminders", "any reminders today": "reminders",
    "what events do I have today": "events", "what's on my calendar tomorrow": "events",
    "what's happening this week": "week", "what's overdue": "overdue", "what's next": "next",
    "how many tasks do I have": "count",
}


class Base(unittest.TestCase):
    # the helpers of test_talk_commands.TalkCommands, without re-running its tests
    wipe, post, understand, commit, rows, add = (base.TalkCommands.__dict__[n] for n in ("wipe", "post", "understand", "commit", "rows", "add"))

    def setUp(self):
        import sqlite3
        conn = sqlite3.connect(base.db_server.DB_PATH)
        self.queue_mark = conn.execute("SELECT COALESCE(MAX(id), 0) FROM unsynced_batches").fetchone()[0]
        conn.close()
        base.TalkCommands.setUp(self)           # its wipe queues backup batches too, so the mark comes first
        self.addCleanup(self.drop_backup_queue)
        p = mock.patch.object(base.talk_api, "_now", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)

    def drop_backup_queue(self):
        # test_writer_routing counts this shared queue and the backup worker takes 50 at a time
        import sqlite3
        conn = sqlite3.connect(base.db_server.DB_PATH)
        conn.execute("DELETE FROM unsynced_batches WHERE id > ?", (self.queue_mark,))      # only this test's rows
        conn.commit()
        conn.close()

    def ask(self, text):
        u = self.understand(text)
        self.assertEqual(u["tier"], "read", (text, u))
        return u, self.commit(u["id"])


class Phrases(Base):
    def test_device_phrases(self):
        for text, intent in DEVICE_PHRASES.items():
            with self.subTest(text):
                u = self.understand(text)
                self.assertEqual((u["tier"], u["command"]["intent"]), ("read", intent))

    def test_query_phrases(self):
        for text, kind in QUERY_PHRASES.items():
            with self.subTest(text):
                u = self.understand(text)
                self.assertEqual((u["tier"], u["command"]["intent"], u["command"]["query"]), ("read", "query", kind))


SAVES = {   # a "?" from the speech engine must not turn a save into a question
    "When the meeting ends remind me to send notes": "remind",
    "Set a reminder to call mom at 5?": "remind",
    "Add a meeting with Sam tomorrow?": "event",
    "Remind me I left my keys at work?": "remind",
    "Add a task to review the reminders list?": "add",
    "Schedule the team events meeting for tomorrow?": "event",
}


class Saves(Base):
    def test_saves_stay_saves(self):
        for text in SAVES:
            with self.subTest(text):
                u = self.understand(text)
                self.assertNotEqual(u["command"]["intent"], "query", u)
                self.assertNotEqual(u["tier"], "read", u)

    def test_title_lookup_is_not_answered_as_an_empty_day(self):
        u = self.understand("When is my dentist appointment?")      # falls through to the older behaviour
        self.assertNotEqual(u["command"].get("query"), "events", u)
        self.assertNotEqual(u["command"]["intent"], "query", u)


class Answers(Base):
    def seed(self):
        self.add(title="Pay rent", dueDate=TODAY)
        self.add(title="Old report", dueDate=YESTERDAY)
        self.add(title="Submit form", dueDate=TODAY, dueTime="17:00")
        self.add(title="Finished thing", dueDate=TODAY, status="done")
        self.add(title="Secret plan", dueDate=TODAY, isHidden=True)
        self.add(title="Wake up", dueDate=TODAY, dueTime="06:30", labels=["alarm"], entityType="reminder")
        self.add(title="Call mom", dueDate=TODAY, dueTime="18:00", entityType="reminder", remindAt=f"{TODAY}T18:00")
        self.add(title="Hidden reminder", dueDate=TODAY, entityType="reminder", isHidden=True)
        self.add(title="Standup", dueDate=TODAY, dueTime="09:30", entityType="event")
        self.add(title="Dentist", dueDate=TOMORROW, dueTime="15:00", entityType="event")
        self.add(title="Later task", dueDate="2026-12-09")

    def test_tasks_left(self):
        self.seed()
        for text in ("what tasks are remaining today", "what's left for today", "what do I have left to do"):
            with self.subTest(text):
                _, r = self.ask(text)
                self.assertEqual(r["say"], "3 tasks left for today: Old report, Submit form at 5 PM and Pay rent.")
                for leak in ("Secret plan", "Wake up", "Finished thing", "Call mom", "Standup", "17:00"):
                    self.assertNotIn(leak, r["say"])

    def test_reminders(self):
        self.seed()
        for text in ("what are my reminders for today", "any reminders today"):
            with self.subTest(text):
                _, r = self.ask(text)
                self.assertEqual(r["say"], "1 reminder for today: Call mom at 6 PM.")

    def test_events_and_calendar(self):
        self.seed()
        self.assertEqual(self.ask("what events do I have today")[1]["say"], "1 event for today: Standup at 9:30 AM.")
        self.assertEqual(self.ask("what's on my calendar tomorrow")[1]["say"], "1 event for tomorrow: Dentist at 3 PM.")

    def test_week(self):
        self.seed()
        say = self.ask("what's happening this week")[1]["say"]
        self.assertTrue(say.startswith("Over the next 7 days you have "), say)
        self.assertIn("Dentist at 3 PM tomorrow", say)
        self.assertNotIn("Secret plan", say)
        self.assertNotIn("Wake up", say)

    def test_empty(self):
        self.assertEqual(self.ask("what tasks are remaining today")[1]["say"], "No tasks left for today.")
        self.assertEqual(self.ask("any reminders today")[1]["say"], "No reminders for today.")
        self.assertEqual(self.ask("what events do I have today")[1]["say"], "No events for today.")

    def test_at_most_five_then_and_n_more(self):
        for n in range(8):
            self.add(title=f"Chore {n}", dueDate=TODAY, dueTime=f"{8 + n:02d}:00")
        say = self.ask("what's left for today")[1]["say"]
        self.assertTrue(say.startswith("8 tasks left for today: "), say)
        self.assertTrue(say.endswith("and 3 more."), say)
        self.assertEqual(say.count("Chore"), 5)

    def test_older_answers_unchanged(self):
        self.seed()
        self.assertEqual(self.ask("what's overdue")[1]["say"], "1 overdue: Old report.")
        self.assertIn("open item", self.ask("how many tasks do I have")[1]["say"])
        self.assertNotIn("Secret plan", self.ask("what's next")[1]["say"])


class Herald(Base):
    """Speaking through Herald: decided in talk_api.herald_speak, run on its own."""

    def setUp(self):
        super().setUp()
        self.say = mock.AsyncMock()
        self.announce = mock.AsyncMock(side_effect=AssertionError("Groq wording must not be used"))
        self.http = mock.Mock(side_effect=AssertionError("no network call"))
        import speaker
        self.sp = speaker
        self.phone = mock.Mock(available=True, home=True)
        self.output = True
        for p in (mock.patch.object(speaker.speaker, "say", self.say),
                  mock.patch.object(speaker.speaker, "announce_command", self.announce),
                  mock.patch.object(speaker.speaker, "phone", self.phone),
                  mock.patch.object(speaker, "has_output", lambda s: self.output),
                  mock.patch.object(speaker, "in_quiet", return_value=False),
                  mock.patch.object(base.vc, "_ask_groq", self.http)):
            p.start()
            self.addCleanup(p.stop)
        self.env = mock.patch.dict("os.environ", {"SAGE_TALK_SPEAK": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_commit(self, text):
        async def go():
            u = await asyncio.to_thread(base.talk_api.understand, text)
            r = await base.talk_api.commit(u["id"], None)
            await asyncio.sleep(0)
            await asyncio.gather(*list(base.talk_api._speaking))
            return r
        return asyncio.run(go())

    def test_home_with_speaker_says_the_answer_verbatim_once(self):
        self.add(title="Pay rent", dueDate=TODAY)
        r = self.run_commit("what's left for today")
        self.assertTrue(r["spoken"])
        self.say.assert_awaited_once_with("1 task left for today: Pay rent.", "command")
        self.announce.assert_not_called()
        self.http.assert_not_called()

    def test_create_confirmation_is_spoken(self):
        r = self.run_commit("remind me to call mom at 5 pm")
        self.assertTrue(r["spoken"])
        self.say.assert_awaited_once()
        self.assertEqual(self.say.await_args.args[0], r["say"])

    def test_silent_cases(self):
        self.add(title="Pay rent", dueDate=TODAY)
        cases = {"away": lambda: setattr(self.phone, "home", False),
                 "no phone link": lambda: setattr(self.phone, "available", False),
                 "no speaker": lambda: setattr(self, "output", False),
                 "flag off": lambda: os.environ.update(SAGE_TALK_SPEAK="0")}
        for name, change in cases.items():
            with self.subTest(name):
                self.phone.home = self.phone.available = True
                self.output = True
                os.environ["SAGE_TALK_SPEAK"] = "1"
                change()
                self.say.reset_mock()
                r = self.run_commit("what's left for today")
                self.assertFalse(r["spoken"])
                self.say.assert_not_called()
                self.assertIn("Pay rent", r["say"])            # the screen still shows it

    def test_quiet_hours_stay_silent(self):
        self.add(title="Pay rent", dueDate=TODAY)
        with mock.patch.object(self.sp, "in_quiet", return_value=True):     # "command" lines skip quiet hours in the speaker
            r = self.run_commit("what's left for today")
        self.assertFalse(r["spoken"])
        self.say.assert_not_called()
        self.assertIn("Pay rent", r["say"])

    def test_music_volume_and_changes_stay_quiet(self):
        self.add(title="Pay rent", dueDate=TODAY)
        with mock.patch.object(base.va, "execute", mock.AsyncMock(return_value={"ok": True, "say": "Paused."})):
            r = self.run_commit("pause the music")
        self.assertNotIn("spoken", r)
        self.say.assert_not_called()

    def test_hidden_title_is_never_spoken(self):
        self.add(title="Secret plan", dueDate=TODAY, isHidden=True)
        r = self.run_commit("what's left for today")
        self.assertNotIn("Secret plan", r["say"])
        for call in self.say.await_args_list:
            self.assertNotIn("Secret plan", call.args[0])
        # and a line that did name a hidden title would be held back
        self.assertFalse(base.talk_api.herald_speak("Remember Secret plan."))

    def test_speaker_failure_does_not_fail_commit(self):
        self.add(title="Pay rent", dueDate=TODAY)
        self.say.side_effect = RuntimeError("soundbar gone")
        with self.assertLogs("talk", "WARNING"):
            r = self.run_commit("what's left for today")
        self.assertTrue(r["ok"])
        self.assertIn("Pay rent", r["say"])

    def test_decision_error_does_not_fail_commit(self):
        with mock.patch.object(base.talk_api, "_herald_ready", side_effect=RuntimeError("boom")):
            r = self.run_commit("what's left for today")
        self.assertTrue(r["ok"])
        self.assertFalse(r["spoken"])


class Announce(Base):
    """After a timer or alarm Talk made: Groq's short confirmation (2 s cap), scheduled on the speaker loop."""

    def setUp(self):
        super().setUp()
        import threading
        import speaker
        self.sp = speaker
        self.loop = asyncio.new_event_loop()
        t = threading.Thread(target=self.loop.run_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.loop.call_soon_threadsafe(self.loop.stop), t.join(), self.loop.close()))
        self.phone = mock.Mock(available=True, home=True)
        self.output = True
        self.said = []
        self.done = threading.Event()

        async def say(text, kind, *a, **k):
            self.said.append(text)
            self.done.set()
        for p in (mock.patch.object(speaker.speaker, "loop", self.loop),
                  mock.patch.object(speaker.speaker, "say", say),
                  mock.patch.object(speaker.speaker, "phone", self.phone),
                  mock.patch.object(speaker, "has_output", lambda s: self.output),
                  mock.patch.object(speaker, "in_quiet", return_value=False),
                  mock.patch.object(speaker, "get_settings", return_value={**speaker.get_settings(), "witty": True, "callMe": "sir"}),
                  mock.patch.dict("os.environ", {"SAGE_TALK_SPEAK": "1"})):
            p.start()
            self.addCleanup(p.stop)
        self.groq = mock.AsyncMock(return_value="On it, sir. 10 minutes.")
        p = mock.patch.object(speaker.speaker, "_ai_line", self.groq)
        p.start()
        self.addCleanup(p.stop)

    def timer(self, **body):
        body = {"action": "start", "seconds": 600, **body}
        with mock.patch("desk.run.running", return_value=True), mock.patch("desk.run.timer", new=mock.AsyncMock()), \
                mock.patch.object(base.db_server.desk, "ENABLED", True):
            return base.client.post("/api/talk/timer", json=body)

    def test_timer_at_home_says_one_groq_line(self):
        r = self.timer()
        self.assertEqual(r.json(), {"success": True})
        self.assertTrue(self.done.wait(3))
        self.assertEqual(self.said, ["On it, sir. 10 minutes."])
        self.assertEqual(self.groq.await_args.args[0]["what"], "timer set for 10 minutes")

    def test_alarm_what(self):
        with mock.patch.object(base.talk_api, "herald_announce") as ann:
            base.client.post("/api/talk/alarm", json={"time": "07:30", "days": [], "label": "Wake", "enabled": True})
        ann.assert_called_once_with("alarm set for 7:30 AM")

    def test_silent_cases(self):
        cases = {"away": lambda: setattr(self.phone, "home", False), "no speaker": lambda: setattr(self, "output", False),
                 "flag off": lambda: os.environ.update(SAGE_TALK_SPEAK="0"),
                 "quiet": lambda: self.sp.in_quiet.configure_mock(return_value=True)}
        for name, change in cases.items():
            with self.subTest(name):
                self.phone.home, self.output = True, True
                os.environ["SAGE_TALK_SPEAK"] = "1"
                self.sp.in_quiet.configure_mock(return_value=False)
                change()
                self.assertFalse(base.talk_api.herald_announce("timer set for 10 minutes"))
                self.assertEqual(self.said, [])

    def test_cancel_and_pause_say_nothing(self):
        with mock.patch.object(base.talk_api, "herald_announce") as ann:
            self.timer(action="cancel", seconds=0)
            self.timer(action="pause", seconds=0)
        ann.assert_not_called()

    def test_slow_groq_gives_the_curated_line_within_two_seconds(self):
        async def slow(*a, **k):
            await asyncio.sleep(30)
        self.groq.side_effect = slow
        with mock.patch.object(base.talk_api, "ANNOUNCE_AI_S", 0.2):
            start = time.time()
            self.assertTrue(base.talk_api.herald_announce("timer set for 10 minutes"))
            self.assertTrue(self.done.wait(3))
        self.assertLess(time.time() - start, 2)
        self.assertIn("10 minutes", self.said[0])

    def test_the_cap_is_two_seconds(self):
        self.assertEqual(base.talk_api.ANNOUNCE_AI_S, 2.0)

    def test_what_has_no_titles(self):
        self.add(title="Secret plan", dueDate=TODAY, isHidden=True)
        self.timer()
        self.assertTrue(self.done.wait(3))
        self.assertNotIn("Secret plan", self.groq.await_args.args[0]["what"])

    def test_span_words(self):
        w = base.talk_api.span_words
        self.assertEqual((w(600), w(90), w(3600), w(1), w(5400)),
                         ("10 minutes", "1 minute and 30 seconds", "1 hour", "1 second", "1 hour and 30 minutes"))


if __name__ == "__main__":
    unittest.main()
