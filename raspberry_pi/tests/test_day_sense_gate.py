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
