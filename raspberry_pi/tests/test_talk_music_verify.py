"""Talk's music command only says "Music resumed" once Spotify really reports playing.

    cd raspberry_pi && python -m unittest tests.test_talk_music_verify
"""

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import spotify  # noqa: E402
import voice_assistant as va  # noqa: E402

PLAYING = {"status": "playing", "item": {"decorations": {"identity": {"name": "Song", "artists": ["A"]}}}}
PAUSED = {"status": "paused", "item": {"decorations": {"identity": {"name": "Song", "artists": ["A"]}}}}


def run(action, ready=True, state=None, after=None, phone=None):
    conn = SimpleNamespace(ready=ready, state=state, control=mock.AsyncMock())

    async def control(a):
        if after is not None:
            conn.state = after
    conn.control.side_effect = control
    link = SimpleNamespace(media=phone or {}, send_command=mock.AsyncMock(return_value=True))

    async def fast_sleep(_):
        return None
    with mock.patch.object(spotify, "connect", conn), mock.patch("phone_link.link", link), \
            mock.patch.object(va.asyncio, "sleep", fast_sleep):
        r = asyncio.run(va.execute({"intent": "music", "action": action}))
    return r, conn, link


class MusicVerify(unittest.TestCase):
    def test_resumes_when_it_starts_playing(self):
        r, conn, _ = run("play", state=PAUSED, after=PLAYING)
        self.assertEqual(r["say"], "Music resumed")
        conn.control.assert_awaited_once_with("resume")

    def test_not_ready_is_honest(self):
        r, conn, _ = run("play", ready=False)
        self.assertEqual(r["say"], "Spotify isn't running on Sage yet, sir.")
        self.assertFalse(r["ok"])
        conn.control.assert_not_awaited()

    def test_sent_but_never_plays(self):
        r, _, _ = run("play", state=PAUSED, after=PAUSED)
        self.assertIn("nothing started", r["say"])
        self.assertFalse(r["ok"])
        self.assertTrue(r["answer"])

    def test_phone_fallback_when_no_spotify_session(self):
        r, conn, link = run("play", state=None, phone={"title": "Tune", "app": "YouTube Music"})
        self.assertEqual(r["say"], "Playing on your phone")
        link.send_command.assert_awaited_once_with("play")
        conn.control.assert_not_awaited()

    def test_phone_fallback_when_not_ready(self):
        r, _, link = run("play", ready=False, phone={"title": "Tune"})
        self.assertEqual(r["say"], "Playing on your phone")

    def test_no_phone_media_no_fallback(self):
        r, _, link = run("play", ready=False, phone={"title": "", "app": ""})
        link.send_command.assert_not_awaited()
        self.assertIn("isn't running", r["say"])

    def test_pause_and_next_unchanged(self):
        r, conn, _ = run("pause", state=PLAYING)
        self.assertEqual(r["say"], "Music paused")
        conn.control.assert_awaited_once_with("pause")
        r, conn, _ = run("next", state=PLAYING)
        self.assertEqual(r["say"], "Skipping to the next song")
        conn.control.assert_awaited_once_with("next")

    def test_next_not_ready_is_honest(self):
        r, _, _ = run("next", ready=False)
        self.assertFalse(r["ok"])


if __name__ == "__main__":
    unittest.main()
