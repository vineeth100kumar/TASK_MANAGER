"""Tests for the Day Sense gate and the call hold in speaker.py.

    cd raspberry_pi && python -m unittest discover -s tests -p 'test_day_sense_gate*'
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

import speaker  # noqa: E402
from day_sense import DaySense  # noqa: E402


def make():
    sp = speaker.Speaker()
    sp.phone = mock.Mock(available=True, home=True)
    return sp


class CallHold(unittest.TestCase):
    def test_every_kind_waits_during_a_call_except_what_you_asked_for(self):
        for kind in ("welcome", "goodbye", "wind", "catchup", "content", "notice", "reminder", "event", "digest"):
            self.assertNotIn(kind, speaker.CALL_EXEMPT_KINDS, kind)
        for kind in ("command", "replay", "test"):
            self.assertIn(kind, speaker.CALL_EXEMPT_KINDS)

    def test_speak_loop_holds_a_welcome_on_a_call_and_speaks_a_command(self):
        async def go():
            sp = make()
            sp.queue = asyncio.Queue()
            sp._call_until = time.time() + 600
            spoken = []

            async def fake(text, kind, cache=None, meta=None):
                spoken.append(kind)
            sp._speak = fake
            sp._publish = mock.AsyncMock()
            await sp.queue.put({"text": "hi", "kind": "welcome", "at": time.time()})
            await sp.queue.put({"text": "ok", "kind": "command", "at": time.time()})
            task = asyncio.ensure_future(sp._speak_loop())
            await asyncio.sleep(0.05)
            task.cancel()
            return spoken
        with mock.patch.object(speaker, "get_settings", return_value={**speaker.DEFAULTS}):
            self.assertEqual(asyncio.run(go()), ["command"])


class Gate(unittest.TestCase):
    def quiet(self, state, settings=None, **kw):
        sp = make()
        sp.now = lambda: __import__("datetime").datetime(2026, 12, 23, 14, 0)    # outside the clock's quiet hours
        with mock.patch.object(sp, "day_view", return_value={"state": state}):
            return sp._quiet({**speaker.DEFAULTS, **(settings or {})}, **kw)

    def test_asleep_holds_a_line_and_awake_does_not(self):
        self.assertTrue(self.quiet("asleep", kind="notice"))
        for state in ("active", "winding", "settling", "waking", "out"):
            self.assertFalse(self.quiet(state, kind="notice"), state)

    def test_the_setting_turns_it_off(self):
        self.assertFalse(self.quiet("asleep", {"daySense": False}, kind="notice"))

    def test_a_command_is_never_held_by_day_sense(self):
        self.assertFalse(self.quiet("asleep", kind="", clock=False))

    def test_a_repeat_call_gets_through_asleep(self):
        self.assertFalse(self.quiet("asleep", kind="call", who="Mom", vetted=True))


if __name__ == "__main__":
    unittest.main()


class EarlyGoodbye(unittest.TestCase):
    def sp(self):
        sp = make()
        sp.loop = mock.Mock()
        sp.now = lambda: __import__("datetime").datetime(2026, 12, 23, 14, 0)
        return sp

    def run_leave(self, sp, early_first=True):
        said = []
        settings = {**speaker.DEFAULTS, "address": "AA:BB:CC:DD:EE:FF"}
        with mock.patch.object(speaker, "get_settings", return_value=settings), \
                mock.patch.object(speaker, "has_output", return_value=True), \
                mock.patch.object(speaker.asyncio, "run_coroutine_threadsafe", side_effect=lambda c, l: (c.close(), said.append(1))), \
                mock.patch.object(sp, "_quiet", return_value=False), mock.patch.object(sp, "_quiet_event"), \
                mock.patch.object(sp, "_say_daily", new=mock.Mock(return_value=mock.Mock(close=lambda: None))), \
                mock.patch.object(sp, "_heads_up", new=mock.Mock(return_value=mock.Mock(close=lambda: None))):
            if early_first:
                sp.on_leaving()
            sp.on_leave()
        return len(said)

    def test_goodbye_is_said_once_when_the_early_call_comes_first(self):
        n = self.run_leave(self.sp())
        self.assertEqual(n, 2)                    # one goodbye + one heads-up, not two of each

    def test_goodbye_still_said_by_the_final_leave_if_there_was_no_early_call(self):
        n = self.run_leave(self.sp(), early_first=False)
        self.assertEqual(n, 2)

    def test_a_flap_back_lets_the_next_real_leave_say_goodbye(self):
        sp = self.sp()
        self.assertEqual(self.run_leave(sp, early_first=True), 2)
        sp.on_flap_back()
        sp._last_goodbye_at -= 100                # past the 45 s repeat guard
        self.assertEqual(self.run_leave(sp, early_first=True), 2)

    def test_no_goodbye_when_day_sense_had_you_asleep(self):
        sp = self.sp()
        with mock.patch.object(speaker.day_sense, "view", return_value={"state": "asleep"}):
            self.assertEqual(self.run_leave(sp, early_first=False), 0)
