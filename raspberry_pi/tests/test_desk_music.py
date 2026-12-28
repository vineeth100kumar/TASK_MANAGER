"""Tests for LUMO turning to the now-playing screen while music plays
(Desk.music_tick).

    cd raspberry_pi && python -m unittest discover -s tests
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import settings  # noqa: E402
from desk.desk import MUSIC_BACK_SECONDS  # noqa: E402
from test_desk_scenes import Scene  # noqa: E402


class Music(Scene):
    def play(self, on=True):
        self.phone.media = {"title": "Clocks", "artist": "Coldplay", "playing": on}

    async def run_for(self, seconds):
        for _ in range(seconds):
            self.t += 1
            await self.desk.music_tick()

    @property
    def screen(self):
        return self.desk.controller.screen

    def shown(self):
        return [c["mode"] for c in self.sent("SCREEN")]

    async def test_turns_to_music_and_back(self):
        await self.desk.controller.show_screen("TASKS")
        self.play()
        await self.run_for(2)
        self.assertEqual(self.screen, "TASKS")   # a blip doesn't count
        await self.run_for(3)
        self.assertEqual(self.screen, "SPOTIFY")
        self.play(False)
        await self.run_for(MUSIC_BACK_SECONDS - 5)
        self.assertEqual(self.screen, "SPOTIFY")
        await self.run_for(10)
        self.assertEqual(self.shown(), ["TASKS", "SPOTIFY", "TASKS"])

    async def test_a_short_pause_changes_nothing(self):
        self.play()
        await self.run_for(5)
        self.play(False)
        await self.run_for(20)
        self.play()
        await self.run_for(100)
        self.assertEqual(self.shown(), ["SPOTIFY"])

    async def test_stepping_away_sticks_until_the_next_listen(self):
        self.play()
        await self.run_for(5)
        await self.press("UP")
        self.assertEqual(self.screen, "TASKS")
        await self.run_for(100)
        self.play(False)
        await self.run_for(100)
        self.assertEqual(self.screen, "TASKS")
        self.play()
        await self.run_for(5)
        self.assertEqual(self.screen, "SPOTIFY")

    async def test_opened_by_hand_it_stays(self):
        await self.desk.controller.show_screen("SPOTIFY")
        self.play()
        await self.run_for(5)
        self.play(False)
        await self.run_for(100)
        self.assertEqual(self.shown(), ["SPOTIFY"])

    async def test_waits_for_a_card(self):
        await self.desk.controller.show_card("Reminder", "Gym", actions={"OK": ("Done", None)})
        self.play()
        await self.run_for(10)
        self.assertEqual(self.screen, "CLOCK")
        await self.desk.controller.clear_card()
        await self.run_for(1)
        self.assertEqual(self.screen, "SPOTIFY")

    async def test_waits_for_a_running_timer_on_screen(self):
        await self.desk.timer_do("start", 600)
        self.play()
        await self.run_for(10)
        self.assertEqual(self.screen, "TIMER")
        await self.desk.timer_do("cancel")
        await self.run_for(1)
        self.assertEqual(self.screen, "SPOTIFY")

    async def test_missed_list_is_read_first(self):
        self.desk.missed = [{"app": "WhatsApp", "who": "Sansa"}]
        self.desk.missed_shown_at = self.t
        await self.desk.show_info("MISSED")
        self.play()
        await self.run_for(20)
        self.assertEqual(self.screen, "MISSED")
        await self.run_for(15)
        self.assertEqual((self.screen, self.desk.missed), ("SPOTIFY", []))
        self.play(False)
        await self.run_for(MUSIC_BACK_SECONDS + 5)
        self.assertEqual(self.screen, "CLOCK")

    async def test_leaving_home_goes_back(self):
        self.play()
        await self.run_for(5)
        self.desk.phone_away = True
        await self.run_for(1)
        self.assertEqual(self.screen, "CLOCK")
        await self.run_for(10)
        self.assertEqual(self.screen, "CLOCK")

    async def test_photo_frame_gives_way_and_returns(self):
        self.desk.gallery.active = True
        with mock.patch.object(self.desk.gallery, "show_current", new=mock.AsyncMock()) as photo, \
                mock.patch.object(self.desk.gallery, "advance", new=mock.AsyncMock()) as advance:
            self.play()
            await self.run_for(5)
            self.assertEqual(self.screen, "SPOTIFY")
            await self.desk.gallery_tick()
            advance.assert_not_awaited()
            await self.press("OK")
            self.assertEqual(self.phone.commands, ["toggle"])
            self.play(False)
            await self.run_for(MUSIC_BACK_SECONDS + 5)
            photo.assert_awaited_once()
        self.assertEqual(self.screen, "CLOCK")

    async def test_switched_off(self):
        self.desk.settings = settings.merge(self.desk.settings, {"music": {"auto": False}})
        self.play()
        await self.run_for(20)
        self.assertEqual(self.screen, "CLOCK")
        with self.assertRaises(ValueError):
            settings.merge(settings.defaults(), {"music": {"auto": "yes"}})


del Scene

if __name__ == "__main__":
    unittest.main()
