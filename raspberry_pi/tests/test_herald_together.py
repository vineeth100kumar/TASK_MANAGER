"""Tests for Herald acting with the clock: moment, briefed, focus and keep quiet.

    cd raspberry_pi && python -m unittest discover -s tests -p 'test_herald_together*'
"""

import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import herald_extras  # noqa: E402
import speaker  # noqa: E402

HELD = {"kind": "whatsapp", "who": "Sansa", "title": ""}


def make():
    sp = speaker.Speaker()
    sp.phone = mock.Mock(available=True, home=True)
    sp.say_soon = mock.Mock()
    return sp


class Base(unittest.TestCase):
    def setUp(self):
        self.settings = {**speaker.DEFAULTS, "callMe": "sir"}
        self.state = "active"
        for p in (mock.patch.object(speaker, "get_settings", side_effect=lambda: self.settings),
                  mock.patch.object(speaker.day_sense, "view", side_effect=lambda: {"state": self.state}),
                  mock.patch.object(speaker.day_sense, "call")):
            p.start()
            self.addCleanup(p.stop)


class Moment(Base):
    def run_on(self, fn):
        sent = []

        async def go():
            sp = make()
            sp.loop = asyncio.get_running_loop()

            async def hook(asleep, call):
                sent.append((asleep, call))
            sp.on_moment = hook
            await fn(sp)
            await asyncio.sleep(0.01)
        asyncio.run(go())
        return sent

    def test_sleep_is_sent_only_on_change(self):
        async def fn(sp):
            sp._moment()
            self.state = "asleep"
            sp._moment()
            sp._moment()
            self.state = "waking"
            sp._moment()
            sp._quiet_mode = "sleep"
            sp._moment()
        self.assertEqual(self.run_on(fn), [(True, False), (False, False), (True, False)])

    def test_the_day_sense_setting_gates_asleep(self):
        async def fn(sp):
            self.settings["daySense"] = False
            self.state = "asleep"
            sp._moment()
        self.assertEqual(self.run_on(fn), [])

    def test_a_call_is_sent_at_once_and_ends_when_it_is_over_or_times_out(self):
        async def fn(sp):
            sp.on_call_event("ringing", "a")
            await asyncio.sleep(0.01)
            await sp.call_over()
            sp.hush(1)
            await asyncio.sleep(0.01)
            sp._call_until = time.time() - 1
            sp._moment()
        self.assertEqual(self.run_on(fn), [(False, True), (False, False), (False, True), (False, False)])

    def test_focus_is_not_a_call_and_a_failing_hook_never_raises(self):
        async def fn(sp):
            sp.on_focus(time.time() + 600, False)
            sp._moment()
            sp.on_moment = mock.AsyncMock(side_effect=RuntimeError("no clock"))
            self.state = "asleep"
            sp._moment()
        self.assertEqual(self.run_on(fn), [])


class Focus(Base):
    def test_holds_until_it_ends_then_one_line(self):
        sp = make()
        sp.on_focus(time.time() + 600, False)
        self.assertTrue(sp.holding())
        sp._hold({"kind": "notice", "meta": HELD})
        sp.say_soon.assert_not_called()
        sp.on_focus(0.0, False)
        self.assertFalse(sp.holding())
        sp.say_soon.assert_called_once_with("While you were focusing, sir, Sansa messaged you.", "replay")

    def test_finished_adds_the_done_line(self):
        sp = make()
        sp._held = [HELD]
        sp.on_focus(0.0, True)
        line = sp.say_soon.call_args[0][0]
        self.assertTrue(line.startswith(herald_extras.focus_done_line("sir", 0)), line)
        self.assertIn("Sansa messaged you.", line)

    def test_cancelled_with_nothing_held_says_nothing(self):
        sp = make()
        sp.on_focus(0.0, False)
        sp.say_soon.assert_not_called()

    def test_nothing_is_said_while_away(self):
        sp = make()
        sp.phone.home = False
        sp._held = [HELD]
        sp.on_focus(0.0, True)
        sp.say_soon.assert_not_called()

    def test_focus_ending_on_a_call_leaves_the_lines_for_call_over(self):
        sp = make()
        sp._call_until = time.time() + 600
        sp._held = [HELD]
        sp.on_focus(0.0, True)
        sp.say_soon.assert_not_called()
        self.assertEqual(sp._held, [HELD])

    def test_a_call_ending_during_focus_keeps_the_lines(self):
        sp = make()
        sp.say = mock.AsyncMock()
        sp.on_focus(time.time() + 600, False)
        sp._call_until = time.time() + 60
        sp._held = [HELD]
        asyncio.run(sp.call_over("time"))
        sp.say.assert_not_called()
        self.assertEqual(sp._held, [HELD])

    def test_etiquette_off_holds_nothing(self):
        self.settings["callEtiquette"] = False
        sp = make()
        sp.on_focus(time.time() + 600, False)
        self.assertFalse(sp.holding())

    def test_what_you_asked_for_is_spoken_in_focus(self):
        async def go():
            sp = make()
            sp.queue = asyncio.Queue()
            sp.on_focus(time.time() + 600, False)
            spoken = []

            async def fake(text, kind, cache=None, meta=None):
                spoken.append(kind)
            sp._speak, sp._publish = fake, mock.AsyncMock()
            for kind in ("welcome", "command"):
                await sp.queue.put({"text": "x", "kind": kind, "at": time.time()})
            task = asyncio.ensure_future(sp._speak_loop())
            await asyncio.sleep(0.05)
            task.cancel()
            return spoken
        self.assertEqual(asyncio.run(go()), ["command"])


class Briefed(Base):
    def told(self, kind, played=True):
        async def go():
            sp = make()
            sp.on_briefed = mock.AsyncMock()
            sp._publish = mock.AsyncMock()
            sp.ensure_connected = mock.AsyncMock(return_value=True)
            sp._render = mock.AsyncMock(return_value="/nonexistent.wav")
            sp._play = mock.AsyncMock(return_value=played)
            with mock.patch.object(speaker, "has_output", return_value=True), mock.patch.object(sp, "_quiet", return_value=False), \
                    mock.patch.object(speaker, "voice_problem", return_value=""), mock.patch.object(speaker.shutil, "which", return_value="aplay"), \
                    mock.patch.object(speaker, "_store_greet_time"):
                await sp._speak("Good evening.", kind)
            await asyncio.sleep(0.01)
            return sp.on_briefed.await_count
        return asyncio.run(go())

    def test_only_a_full_briefing_that_played(self):
        self.assertEqual(self.told("greeting"), 1)
        self.assertEqual(self.told("wake"), 1)
        self.assertEqual(self.told("greeting", played=False), 0)
        for kind in ("welcome", "test"):
            self.assertEqual(self.told(kind), 0, kind)


class Toggle(Base):
    def test_quiet_for_an_hour_then_off(self):
        sp = make()
        with mock.patch.object(speaker.day_sense, "activity") as seen:
            self.assertTrue(sp.toggle_quiet())
            state = speaker.herald_quiet.load()
            self.assertEqual((state["mode"], round(state["until"] - state["started"])), ("quiet", 3600))
            self.assertFalse(sp.toggle_quiet())
            self.assertEqual(speaker.herald_quiet.load()["mode"], "normal")
            speaker.herald_quiet.set_sleep(sp.now())
            self.assertFalse(sp.toggle_quiet())
            self.assertEqual(speaker.herald_quiet.load()["mode"], "normal")
        self.assertEqual(seen.call_count, 3)


if __name__ == "__main__":
    unittest.main()
