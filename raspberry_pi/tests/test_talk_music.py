"""Talk's music and volume commands: volume is always the Pi's master volume (the user's decision),
"play <name>" prefers your playlist (exact, then fuzzy) over a Spotify search, plus shuffle and what's playing.

    cd raspberry_pi && python -m unittest tests.test_talk_music
"""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import spotify  # noqa: E402
import spotify_web as sw  # noqa: E402
import voice_assistant as va  # noqa: E402

PLAYING = {"status": "playing", "volume": 80, "item": {"decorations": {"identity": {"name": "Tum Hi Ho", "artists": ["Arijit Singh"]}}}}
MINE = [{"name": "Gym Mix!", "uri": "spotify:playlist:mine1"}, {"name": "Arijit Singh Hits", "uri": "spotify:playlist:mine2"}]


def volume(cmd, spotify_state=None, master=60):
    saved = {}
    fake = mock.Mock()
    fake.set_master = mock.AsyncMock()
    fake.master = {"ok": True, "why": ""}
    import speaker
    conn = SimpleNamespace(state=spotify_state, _ws=object(), set_volume=mock.AsyncMock())
    with mock.patch.object(spotify, "connect", conn), \
         mock.patch.object(speaker, "get_settings", return_value={"masterVolume": master}), \
         mock.patch.object(speaker, "save_settings", side_effect=lambda u: saved.update(u)), \
         mock.patch.object(speaker, "speaker", fake):
        res = asyncio.run(va.execute({"intent": "volume", **cmd}))
    return res, saved, conn


class VolumeIsMaster(unittest.TestCase):
    def test_while_spotify_plays_still_master(self):
        for cmd, want in (({"delta": -15}, 45), ({"level": 30}, 30), ({"delta": 15}, 75)):
            res, saved, conn = volume(cmd, PLAYING)
            self.assertEqual(saved["masterVolume"], want)
            self.assertEqual(res["say"], f"Volume at {want} percent")
            conn.set_volume.assert_not_awaited()

    def test_mute_and_unmute_use_master(self):
        res, saved, conn = volume({"mute": True}, PLAYING, master=70)
        self.assertEqual(saved["masterVolume"], 5)
        res, saved, conn = volume({"mute": False}, PLAYING)
        self.assertEqual(saved["masterVolume"], 70)
        conn.set_volume.assert_not_awaited()

    def test_spotify_idle_same(self):
        res, saved, _ = volume({"delta": -15}, None)
        self.assertEqual(saved["masterVolume"], 45)


class Phrasing(unittest.TestCase):
    def test_shuffle(self):
        for t, a in (("turn shuffle on", "shuffle_on"), ("shuffle on", "shuffle_on"), ("turn shuffle off", "shuffle_off"),
                     ("stop shuffling", "shuffle_off"), ("shuffle off", "shuffle_off"), ("shuffle my music", "shuffle_on")):
            self.assertEqual(va.parse_device(t), {"intent": "music", "action": a}, t)

    def test_play_named(self):
        for t, q in (("play arijit singh", "arijit singh"), ("put on lofi beats", "lofi beats"), ("play coldplay on spotify", "coldplay"),
                     ("play some jazz", "jazz"), ("Play the weeknd", "the weeknd")):
            self.assertEqual(va.parse_device(t), {"intent": "music", "action": "play_named", "query": q}, t)

    def test_resume_kept(self):
        for t in ("play", "play music", "play some music", "resume"):
            self.assertEqual(va.parse_device(t), {"intent": "music", "action": "play"}, t)

    def test_not_hijacked_by_play_named(self):
        self.assertEqual(va.parse_device("play next"), {"intent": "music", "action": "next"})
        self.assertEqual(va.parse_device("play previous"), {"intent": "music", "action": "previous"})
        self.assertEqual(va.parse_device("play music on spotify"), {"intent": "music", "action": "play"})
        for t in ("start the timer", "start focus", "start a timer for 5 minutes"):
            self.assertNotEqual((va.parse_device(t) or {}).get("action"), "play_named", t)

    def test_whats_playing_and_allowlist(self):
        self.assertEqual(va.parse_device("what song is this"), {"intent": "now_playing"})
        self.assertEqual(va.check_intent({"intent": "music", "action": "play_named", "query": " jazz "}),
                         {"intent": "music", "action": "play_named", "query": "jazz"})
        self.assertIsNone(va.check_intent({"intent": "music", "action": "play_named"}))


class Pick(unittest.TestCase):
    def test_exact_ignores_case_and_punctuation(self):
        self.assertEqual(sw.pick_playlist("gym mix", MINE)["uri"], "spotify:playlist:mine1")

    def test_fuzzy(self):
        self.assertEqual(sw.pick_playlist("arijit sing hits", MINE)["uri"], "spotify:playlist:mine2")

    def test_no_match(self):
        self.assertIsNone(sw.pick_playlist("coldplay", MINE))


def play(query, mine=None, user=True, ready=True):
    conn = SimpleNamespace(ready=ready, is_active=True, _send=mock.AsyncMock(), play_uri=mock.AsyncMock())
    settings = {"webClientId": "id12345678", "webClientSecret": "secret12345", "webRefresh": "r" if user else ""}
    with mock.patch.object(spotify, "connect", conn), mock.patch.object(spotify, "get_settings", return_value=settings), \
         mock.patch.object(sw, "_user_token", return_value="u" if user else ""), \
         mock.patch.object(sw, "my_playlists", return_value=mine or []):
        r = asyncio.run(va.execute({"intent": "music", "action": "play_named", "query": query}))
    return r, conn


class PlayNamed(unittest.TestCase):
    def test_plays_your_own_playlist(self):
        r, conn = play("gym mix", MINE)
        self.assertEqual(r["say"], "Playing Gym Mix!")
        conn.play_uri.assert_awaited_once_with("spotify:playlist:mine1")

    def test_a_name_that_is_not_your_playlist_is_not_searched_on_spotify(self):
        r, conn = play("lofi beats", MINE)
        self.assertFalse(r["ok"])
        self.assertEqual(r["say"], "I didn't find a playlist called lofi beats in your playlists.")
        conn.play_uri.assert_not_awaited()

    def test_library_not_connected(self):
        r, conn = play("jazz", user=False)
        self.assertFalse(r["ok"])
        self.assertIn("Connect your Spotify library", r["say"])
        conn.play_uri.assert_not_awaited()


class WhatsPlaying(unittest.TestCase):
    def run_it(self, state, media):
        conn = SimpleNamespace(state=state)
        with mock.patch.object(spotify, "connect", conn), mock.patch("phone_link.link", SimpleNamespace(media=media)):
            return asyncio.run(va.execute({"intent": "now_playing"}))

    def test_spotify(self):
        self.assertEqual(self.run_it(PLAYING, {})["say"], "Tum Hi Ho — Arijit Singh")

    def test_phone(self):
        self.assertEqual(self.run_it(None, {"title": "Song", "artist": "Band"})["say"], "Song — Band")


class WebRoutes(unittest.TestCase):
    def test_login_url_pkce_and_finish(self):
        with mock.patch.object(spotify, "get_settings", return_value={"webClientId": "id12345678"}):
            url = sw.login_url("https://sage.example/api/spotify/web/callback")
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("playlist-read-private", url.replace("%20", " ").replace("+", " "))
        state = url.split("state=")[1].split("&")[0]
        with mock.patch.object(spotify, "get_settings", return_value={"webClientId": "id12345678"}), \
             mock.patch.object(sw, "_post_token", return_value={"refresh_token": "RT", "access_token": "AT", "expires_in": 3600}), \
             mock.patch.object(spotify, "save_settings") as save:
            sw.finish_login("code", state)
            save.assert_called_once_with({"webRefresh": "RT"})
            with self.assertRaises(RuntimeError):
                sw.finish_login("code", state)     # the state is one use

    def test_bad_redirect_and_secrets_hidden(self):
        with mock.patch.object(spotify, "get_settings", return_value={"webClientId": "id12345678"}):
            with self.assertRaises(ValueError):
                sw.login_url("https://evil.example/steal")
        pub = spotify.public_settings({"webClientId": "id12345678", "webClientSecret": "s", "webRefresh": "r", "apiKey": "k"})
        self.assertNotIn("webClientSecret", pub)
        self.assertNotIn("webRefresh", pub)
        self.assertTrue(pub["webConnected"])


if __name__ == "__main__":
    unittest.main()
