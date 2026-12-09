"""Tests for herald_quiet.py: "keep quiet", sleep mode, the learned bedtime, the catch-up line.

    cd raspberry_pi && python -m unittest discover -s tests -p 'test_herald_quiet*'
"""

import asyncio
import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import herald_quiet as q  # noqa: E402
import speaker  # noqa: E402
import voice_assistant as va  # noqa: E402


def at(h, m=0, day=11):
    return datetime.datetime(2026, 11, day, h, m)


def ts(h, m=0, day=11):
    return at(h, m, day).timestamp()


def fresh():
    q._write(q.KEY, q.EMPTY)
    q._write(q.BED_KEY, [])


class Parse(unittest.TestCase):
    def test_quiet_phrases(self):
        for text in ("keep quiet", "be quiet", "shh", "shh someone's here", "silence", "Hey Sage, keep quiet please", "stay silent", "quiet mode"):
            self.assertEqual(q.parse(text), {"intent": "quiet"}, text)

    def test_durations(self):
        self.assertEqual(q.parse("quiet for an hour"), {"intent": "quiet", "minutes": 60})
        self.assertEqual(q.parse("don't talk for 30 minutes"), {"intent": "quiet", "minutes": 30})
        self.assertEqual(q.parse("be quiet for two hours"), {"intent": "quiet", "minutes": 120})
        self.assertEqual(q.parse("keep quiet for half an hour"), {"intent": "quiet", "minutes": 30})

    def test_until(self):
        self.assertEqual(q.parse("quiet till 6"), {"intent": "quiet", "until": "06:00", "loose": True})
        self.assertEqual(q.parse("keep quiet until 6:30 pm"), {"intent": "quiet", "until": "18:30", "loose": False})
        self.assertEqual(q.parse("quiet until 18:00"), {"intent": "quiet", "until": "18:00", "loose": False})

    def test_loose_until_picks_the_next_six(self):
        self.assertEqual(datetime.datetime.fromtimestamp(q.resolve_until("06:00", True, at(13))).hour, 18)
        self.assertEqual(datetime.datetime.fromtimestamp(q.resolve_until("06:00", True, at(23))), at(6, day=12))
        self.assertEqual(datetime.datetime.fromtimestamp(q.resolve_until("18:30", False, at(19))), at(18, 30, day=12))

    def test_off_and_sleep(self):
        for text in ("you can talk now", "I'm back", "speak again", "quiet off"):
            self.assertEqual(q.parse(text), {"intent": "quiet", "state": "off"}, text)
        for text in ("good night", "I'm going to bed", "sleep mode on", "sleep mode"):
            self.assertEqual(q.parse(text), {"intent": "sleep", "state": "on"}, text)
        self.assertEqual(q.parse("sleep mode off"), {"intent": "sleep", "state": "off"})

    def test_other_commands_are_left_alone(self):
        for text in ("pause the music", "silence the alarm", "turn the volume down", "make it quieter", "what's on today", "add milk"):
            self.assertIsNone(q.parse(text), text)

    def test_voice_parse_device_and_check(self):
        self.assertEqual(va.parse_device("shh"), {"intent": "quiet"})
        self.assertEqual(va.parse_device("good night"), {"intent": "sleep", "state": "on"})
        self.assertEqual(va.parse_device("pause the music")["intent"], "music")
        self.assertEqual(va.check_intent({"intent": "quiet", "minutes": 30}), {"intent": "quiet", "minutes": 30})
        self.assertIsNone(va.check_intent({"intent": "sleep"}))


class Quiet(unittest.TestCase):
    def test_explicit_time_ends_exactly_then(self):
        s = q.start_quiet(q.EMPTY, ts(18), minutes=30)
        self.assertEqual(q.step(s, ts(18, 29)), (s, ""))
        s2, act = q.step(s, ts(18, 30))
        self.assertEqual((s2["mode"], act), ("normal", "ended"))
        s = q.start_quiet(q.EMPTY, ts(18), until=ts(21))
        self.assertEqual(q.step(s, ts(20, 59))[1], "")
        self.assertEqual(q.step(s, ts(21))[1], "ended")

    def test_no_duration_asks_by_push_then_extends_until_the_cap(self):
        s = q.start_quiet(q.EMPTY, ts(18))
        self.assertTrue(s["auto"])
        self.assertEqual(s["until"], ts(19))
        s, act = q.step(s, ts(19))
        self.assertEqual((act, s["mode"], s["until"]), ("ask", "quiet", ts(20)))
        s, act = q.step(s, ts(20))
        self.assertEqual((act, s["until"]), ("ask", ts(21)))
        s, act = q.step(s, ts(21))
        self.assertEqual((act, s["until"]), ("ask", ts(22)))      # the 4 h mark
        s, act = q.step(s, ts(22))
        self.assertEqual((act, s["mode"]), ("ended", "normal"))   # 4 h total, then it ends

    def test_answers(self):
        s = q.start_quiet(q.EMPTY, ts(18))
        self.assertEqual(q.answer(s, ts(19), False)["mode"], "normal")
        s, _ = q.step(s, ts(19))
        yes = q.answer(s, ts(19, 30), True)
        self.assertEqual((yes["mode"], yes["until"]), ("quiet", ts(20, 30)))
        late = q.answer(s, ts(21, 50), True)
        self.assertEqual(late["until"], ts(22))                    # never past the 4 h cap

    def test_leave_then_arrival_ends_it(self):
        s = q.start_quiet(q.EMPTY, ts(18))
        self.assertEqual(q.on_arrival(s, ts(18, 5)), s)            # still home: nothing
        s = q.on_leave(s, ts(18, 10))
        self.assertEqual(s["mode"], "quiet")
        self.assertEqual(q.on_arrival(s, ts(18, 40))["mode"], "normal")

    def test_quiet_does_not_override_sleep(self):
        s = q.start_sleep(q.EMPTY, ts(23))
        self.assertEqual(q.start_quiet(s, ts(23, 5), minutes=10)["mode"], "sleep")


class Sleep(unittest.TestCase):
    def test_alarm_ends_sleep(self):
        s = q.start_sleep(q.EMPTY, ts(23))
        self.assertEqual(q.on_ring(q.EMPTY, ts(6)), q.EMPTY)
        s = q.on_ring(s, ts(6, 30, 12))
        self.assertEqual((s["mode"], s["endedBy"]), ("normal", "alarm"))

    def test_first_command_after_five_ends_sleep(self):
        s = q.start_sleep(q.EMPTY, ts(23))
        self.assertEqual(q.on_command(s, at(23, 30))["mode"], "sleep")        # the same evening
        self.assertEqual(q.on_command(s, at(4, 59, 12))["mode"], "sleep")     # before 05:00
        self.assertEqual(q.on_command(s, at(5, 0, 12))["mode"], "normal")
        late = q.start_sleep(q.EMPTY, ts(6, 0, 12))                           # an all-nighter going to bed at 06:00
        self.assertEqual(q.on_command(late, at(6, 10, 12))["mode"], "sleep")

    def test_leaving_ends_sleep_and_drops_the_held_count(self):
        s = q.hold(q.start_sleep(q.EMPTY, ts(23)), "whatsapp", "Mom")
        s = q.on_leave(s, ts(23, 30))
        self.assertEqual((s["mode"], s["held"]), ("normal", {}))

    def test_wake_words(self):
        s = q.start_sleep(q.EMPTY, ts(23))
        self.assertEqual(q.wake(s, ts(7))["mode"], "normal")

    def test_a_forgotten_sleep_lets_go(self):
        s = q.start_sleep(q.EMPTY, ts(23))
        self.assertEqual(q.step(s, ts(23) + q.SLEEP_MAX_S)[1], "ended")


class Bedtime(unittest.TestCase):
    def nights(self, minutes_list, start_day=1):
        return [{"night": f"2026-11-{start_day + i:02d}", "min": m} for i, m in enumerate(minutes_list)]

    def test_needs_five_nights(self):
        beds = self.nights([1380, 1390, 1400, 1385])
        self.assertIsNone(q.median_bedtime(beds, at(22, day=9)))
        self.assertFalse(q.soft_now(beds, at(22, 45, 9)))
        self.assertEqual(q.learned_label(beds), "")

    def test_median_and_soft_window(self):
        beds = self.nights([1380, 1390, 1410, 1385, 1395, 1400])      # 23:00 .. 23:30, nights of the 1st to 6th
        med = q.median_bedtime(beds, at(22, day=9))                    # Monday night
        self.assertEqual(med, 1390)                                    # a Monday night: the five weeknights 1380..1410
        self.assertFalse(q.soft_now(beds, at(22, 0, 9)))
        self.assertTrue(q.soft_now(beds, at(22, 45, 9)))               # 30 minutes before 23:12
        self.assertTrue(q.soft_now(beds, at(0, 30, 10)))
        self.assertFalse(q.soft_now(beds, at(1, 30, 10)))              # 2 hours after
        self.assertFalse(q.soft_now(beds, at(9, 0, 10)))

    def test_after_midnight_counts_as_late_and_weekend_is_its_own(self):
        beds = q.record_bedtime([], at(0, 30, 6))                      # 00:30 on the 6th = the night of the 5th (a Thursday)
        self.assertEqual(beds, [{"night": "2026-11-05", "min": 1470}])
        week = [{"night": f"2026-11-{d:02d}", "min": 1380} for d in (2, 3, 4)]        # Mon-Wed nights
        ends = [{"night": f"2026-11-{d:02d}", "min": 1500} for d in (6, 7, 13)]       # Fri, Sat, Fri nights
        beds = week + ends
        self.assertEqual(q.median_bedtime(beds, at(22, day=14)), 1500)                # a Saturday night
        self.assertEqual(q.median_bedtime(beds, at(22, day=9)), 1380)                 # a Monday night
        self.assertEqual(q.learned_label(beds), "23:00 on weeknights, 01:00 on weekends")

    def test_one_a_night_and_last_fourteen(self):
        beds = q.record_bedtime([], at(23, 0))
        self.assertEqual(q.record_bedtime(beds, at(23, 50)), beds)     # the first start of the night stays
        many = []
        for d in range(1, 21):
            many = q.record_bedtime(many, at(23, 0, d))
        self.assertEqual(len(many), 14)
        self.assertEqual(many[0]["night"], "2026-11-07")


class CatchUp(unittest.TestCase):
    def test_line_has_kinds_and_senders_never_content(self):
        s = q.EMPTY
        for kind, who in (("whatsapp", "Mom"), ("whatsapp", "Raj"), ("message", "Mom"), ("reminder", "")):
            s = q.hold(s, kind, who)
        self.assertEqual(q.catchup_line(s["held"]), "While I was quiet: 3 messages from Mom and Raj, 1 reminder.")

    def test_more_kinds_and_numbers_are_not_named(self):
        s = q.EMPTY
        for kind, who in (("email", "Asha"), ("unknowncall", "+91 98765 43210"), ("missedcall", "Dev"), ("battery", "")):
            s = q.hold(s, kind, who)
        self.assertEqual(q.catchup_line(s["held"]), "While I was quiet: 1 email from Asha, 2 calls from Dev, 1 other notice.")
        self.assertEqual(q.catchup_line({}), "")

    def test_due_after_quiet_ends(self):
        s = q.hold(q.start_quiet(q.EMPTY, ts(18), minutes=10), "whatsapp", "Mom")
        self.assertFalse(q.catchup_due(s, ts(18, 5), False))
        s = q.end(s, ts(18, 10), "time")
        self.assertFalse(q.catchup_due(s, ts(18, 10), False))
        self.assertTrue(q.catchup_due(s, ts(18, 11), False))
        self.assertFalse(q.catchup_due(s, ts(18, 11), True))           # soft bedtime: still held
        after, line = q.take_catchup(s)
        self.assertTrue(line.startswith("While I was quiet"))
        self.assertEqual(after["held"], {})

    def test_after_an_alarm_it_waits_for_the_briefing(self):
        s = q.end(q.hold(q.start_sleep(q.EMPTY, ts(23)), "email", "Asha"), ts(6, 30, 12), "alarm")
        self.assertFalse(q.catchup_due(s, ts(6, 40, 12), False))
        self.assertTrue(q.catchup_due(s, ts(6, 46, 12), False))


class Gate(unittest.TestCase):
    """The speaker's gates, with a fake clock."""

    def setUp(self):
        fresh()
        self.sp = speaker.Speaker()
        self.sp.loop = mock.Mock()
        self.sp.phone = mock.Mock(home=True, available=True)
        self.clock = at(18)
        self.sp.now = lambda: self.clock
        self.patches = [mock.patch.object(speaker, "has_output", return_value=True),
                        mock.patch.object(speaker.asyncio, "run_coroutine_threadsafe", side_effect=lambda c, _l: c.close())]
        self.run = [p.start() for p in self.patches][1]

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def note(self, who="Mom", important=True):
        self.sp.on_phone_notification({"appId": "net.whatsapp.WhatsApp", "title": who, "message": "secret text", "important": important})

    def test_normal_speaks(self):
        self.note()
        self.assertEqual(self.run.call_count, 1)

    def test_quiet_holds_and_counts_without_content(self):
        self.sp.apply_quiet("quiet", 60)
        self.run.reset_mock()
        self.note("Mom")
        self.note("Raj")
        self.assertEqual(self.run.call_count, 0)
        held = q.load()["held"]
        self.assertEqual(held["message"]["n"], 2)
        self.assertNotIn("secret", str(q.load()))
        self.assertEqual(q.catchup_line(held), "While I was quiet: 2 messages from Mom and Raj.")

    def test_queued_lines_are_dropped_at_the_speaker(self):
        self.sp.apply_quiet("sleep")
        with mock.patch.object(speaker, "voice_problem", return_value="no voice") as problem:
            asyncio.run(self.sp._speak("hello", "reminder", None, {"kind": "reminder"}))
            self.assertFalse(problem.called)                           # stopped at the gate
        self.assertEqual(q.load()["held"]["reminder"]["n"], 1)

    def test_commands_confirmations_are_silent_too(self):
        self.sp.apply_quiet("quiet", 60)
        with mock.patch.object(speaker, "voice_problem", return_value="no voice") as problem:
            asyncio.run(self.sp._speak("Alarm set", "command"))
            self.assertFalse(problem.called)

    def test_a_second_call_within_three_minutes_gets_through(self):
        self.sp.apply_quiet("sleep")
        with mock.patch.object(speaker.time, "time", return_value=1000.0):
            self.assertTrue(self.sp._quiet(speaker.get_settings(), "unknowncall", "+91 99999 11111"))
        with mock.patch.object(speaker.time, "time", return_value=1100.0):
            self.assertFalse(self.sp._quiet(speaker.get_settings(), "unknowncall", "+91 99999 11111"))
        with mock.patch.object(speaker.time, "time", return_value=1400.0):          # 5 minutes after the last: held again
            self.assertTrue(self.sp._quiet(speaker.get_settings(), "unknowncall", "+91 99999 11111"))
        with mock.patch.object(speaker.time, "time", return_value=1500.0):          # a different caller
            self.assertTrue(self.sp._quiet(speaker.get_settings(), "unknowncall", "+91 88888 22222"))

    def test_a_known_caller_ringing_twice_gets_through_sleep(self):
        self.sp.apply_quiet("sleep")
        call = {"appId": "com.apple.mobilephone", "category": "missed call", "title": "Sansa"}
        with mock.patch.object(speaker.time, "time", return_value=10000.0):
            self.sp.on_phone_notification(call)                       # the task; the word is held at its gate
        self.sp._may_announce("missed call from Sansa", speaker.get_settings(), "missedcall", "Sansa")
        self.run.reset_mock()
        with mock.patch.object(speaker.time, "time", return_value=10100.0):
            self.sp.on_phone_notification(call)
        self.assertEqual(self.run.call_count, 1)                       # no second task, but it is said

    def test_soft_bedtime_holds_messages_not_calls(self):
        q._write(q.BED_KEY, [{"night": f"2026-11-{d:02d}", "min": 1320} for d in range(1, 7)])
        self.clock = at(21, 45)
        settings = speaker.get_settings()
        self.assertTrue(self.sp._quiet(settings, "whatsapp", "Mom"))
        self.assertFalse(self.sp._quiet(settings, "unknowncall", "+91 99999 11111"))
        self.assertEqual(q.load()["held"]["message"]["n"], 1)
        self.sp.apply_quiet("off")
        speaker.save_settings({"learnBedtime": False})
        try:
            self.assertFalse(self.sp._quiet(speaker.get_settings(), "whatsapp", "Mom"))
        finally:
            speaker.save_settings({"learnBedtime": True})

    def test_arrival_after_leaving_ends_quiet(self):
        self.sp.apply_quiet("quiet")
        self.sp.on_leave()
        self.assertEqual(q.load()["mode"], "quiet")
        self.sp.on_arrival(3600)
        self.assertEqual(q.load()["mode"], "normal")

    def test_alarm_ring_ends_sleep(self):
        self.sp.apply_quiet("sleep")
        self.sp.on_alarm_ring()
        self.assertEqual(q.load()["mode"], "normal")

    def test_tick_asks_by_push_then_extends_then_ends(self):
        self.sp.apply_quiet("quiet")
        with mock.patch.object(self.sp, "_ask_still_quiet") as push, mock.patch.object(self.sp, "_publish", mock.AsyncMock()):
            self.clock = at(18, 59)
            asyncio.run(self.sp.quiet_tick())
            self.assertFalse(push.called)
            self.clock = at(19, 0)
            asyncio.run(self.sp.quiet_tick())
            self.assertEqual(push.call_count, 1)
            self.assertEqual(q.load()["until"], ts(20))
            self.clock = at(22, 0)
            asyncio.run(self.sp.quiet_tick())                          # the Pi was busy: it ends at the 4 h cap
            self.assertEqual(q.load()["mode"], "normal")

    def test_tick_says_the_catchup_line_once(self):
        self.sp.apply_quiet("quiet", 10)
        self.note("Mom")
        said = []
        self.sp.say = mock.AsyncMock(side_effect=lambda text, kind="line", *a, **k: said.append((text, kind)))
        with mock.patch.object(self.sp, "_publish", mock.AsyncMock()), mock.patch.object(speaker.time, "time", return_value=ts(18, 11)):
            self.clock = at(18, 10)
            asyncio.run(self.sp.quiet_tick())                          # ends
            self.clock = at(18, 11)
            asyncio.run(self.sp.quiet_tick())
            asyncio.run(self.sp.quiet_tick())
        self.assertEqual(said, [("While I was quiet: 1 message from Mom.", "catchup")])

    def test_push_message(self):
        with mock.patch.dict(sys.modules, {"notifier": mock.Mock()}) as mods:
            self.sp._ask_still_quiet()
            message = mods["notifier"].send_push.call_args.args[0]
        self.assertEqual(message["title"], "Still keep Herald quiet?")
        self.assertTrue(message["silent"] and message["tag"])


class Commands(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_voice_quiet_and_sleep(self):
        sp = speaker.speaker
        sp.now = lambda: at(18)
        try:
            self.assertEqual(asyncio.run(va.execute({"intent": "quiet", "minutes": 30}))["say"], "I'll keep quiet.")
            s = q.load()
            self.assertEqual((s["mode"], s["until"], s["auto"]), ("quiet", ts(18, 30), False))
            asyncio.run(va.execute({"intent": "quiet", "state": "off"}))
            self.assertEqual(q.load()["mode"], "normal")
            asyncio.run(va.execute({"intent": "quiet", "until": "06:00", "loose": True}))
            self.assertEqual(q.load()["until"], ts(6, 0, 12))                # at 18:00 the next "6" is tomorrow 06:00
        finally:
            sp.now = datetime.datetime.now

    def test_voice_handle_wakes_sleep_after_five(self):
        q._write(q.KEY, q.start_sleep(q.EMPTY, ts(23)))
        asyncio.run(va.handle("what song is this", at(23, 30), use_ai=False))
        self.assertEqual(q.load()["mode"], "sleep")
        asyncio.run(va.handle("what song is this", at(6, 30, 12), use_ai=False))
        self.assertEqual(q.load()["mode"], "normal")

    def test_talk_good_night_turns_sleep_on(self):
        import talk_api
        out = talk_api.understand("good night")
        self.assertEqual(out["say"].split(". ")[-1], "I'll keep quiet.")
        res = asyncio.run(talk_api.commit(out["id"], None))
        self.assertTrue(res["ok"] and res["say"].endswith("I'll keep quiet."))
        self.assertEqual(q.load()["mode"], "sleep")
        self.assertNotIn("spoken", res)

    def test_talk_shh_is_a_device_command(self):
        import talk_api
        out = talk_api.understand("shh someone's here")
        self.assertEqual((out["command"], out["tier"]), ({"intent": "quiet"}, "read"))
        res = asyncio.run(talk_api.commit(out["id"], None))
        self.assertEqual(res["say"], "I'll keep quiet.")
        self.assertEqual(q.load()["mode"], "quiet")
        self.assertTrue(q.silent(q.load()))
        self.assertFalse(talk_api._herald_ready())


if __name__ == "__main__":
    unittest.main()
