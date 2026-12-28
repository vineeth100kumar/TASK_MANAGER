"""Tests for LUMO acting with Sage and Herald (desk/together.py).

    cd raspberry_pi && python -m unittest discover -s tests
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from desk import desk as desk_module, run as desk_run, settings  # noqa: E402
from desk.together import BRIEF_SECONDS  # noqa: E402
from test_desk_scenes import Scene  # noqa: E402


def note(category="social"):
    return {"id": 7, "app": "WhatsApp", "title": "Sansa", "message": "hi", "category": category}


class Together(Scene):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # The wall clock moves with the test's, as the session's end needs.
        patcher = mock.patch("desk.together.time", mock.Mock(time=lambda: 1_000_000 + self.t))
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_herald(self, **values):
        self.desk.settings = settings.merge(self.desk.settings, {"herald": values})

    def hook(self, name, **kwargs):
        fake = mock.Mock(**kwargs)
        patcher = mock.patch.object(desk_module, name, fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    async def run_for(self, seconds):
        for _ in range(seconds):
            self.t += 1
            await self.desk.tools_tick()

    @property
    def screen(self):
        return self.desk.controller.screen

    # --- Sleep ---

    async def test_asleep_takes_the_night_look_at_once(self):
        await self.desk.moment(True, False)
        self.assertTrue(self.desk.night)
        self.assertEqual(self.link.last("LIGHTS")["brightness"], 12)
        self.assertEqual(self.link.last("CLOCK")["style"], "nightstand")
        self.assertTrue(self.link.last("NIGHT")["on"])
        await self.desk.apply_settings(self.desk.settings)
        self.assertTrue(self.desk.night)
        await self.desk.moment(False, False)
        self.assertFalse(self.desk.night)
        self.assertFalse(self.link.last("NIGHT")["on"])

    async def test_no_sleep_look_when_off_or_away(self):
        self.set_herald(sleep=False)
        await self.desk.moment(True, False)
        self.assertFalse(self.desk.night)
        self.set_herald(sleep=True)
        self.desk.phone_away = True
        await self.desk.night_tick()
        self.assertFalse(self.desk.night)

    # --- Holding cards ---

    async def test_holds_phone_cards_but_not_calls(self):
        for asleep, call in ((True, False), (False, True)):
            await self.desk.moment(asleep, call)
            self.link.sent.clear()
            await self.desk.show_notification(note())
            self.assertEqual(self.sent("NOTIF"), [])
        await self.desk.show_notification(note("incoming call"))
        self.assertEqual(len(self.sent("NOTIF")), 1)
        await self.desk.controller.clear_card()
        self.set_herald(hold=False)
        await self.desk.show_notification(note())
        self.assertEqual(len(self.sent("NOTIF")), 2)

    async def test_holds_in_a_work_session_only(self):
        await self.desk.run_focus(25, "", "", 1, 4)
        self.assertTrue(self.desk.holds_notes())
        self.set_herald(focus=False)
        self.assertFalse(self.desk.holds_notes())
        self.set_herald(focus=True)
        await self.desk.timer_do("pause")
        self.assertFalse(self.desk.holds_notes())
        await self.desk.run_focus(5, "", "", 1, 4, is_break=True)
        self.assertFalse(self.desk.holds_notes())

    # --- Focus ---

    async def test_focus_is_told_once_and_again_when_it_ends(self):
        hook = self.hook("on_focus")
        await self.desk.run_focus(5, "", "", 1, 4)
        await self.run_for(100)
        self.assertEqual(hook.call_count, 1)
        self.assertGreater(hook.call_args.args[0], 0)
        await self.run_for(200)
        self.assertEqual(hook.call_args.args, (0.0, True))
        await self.press("RIGHT")          # the break
        await self.run_for(10)
        self.assertEqual(hook.call_count, 2)

    async def test_focus_paused_cancelled_or_switched_off(self):
        hook = self.hook("on_focus")
        await self.desk.run_focus(25, "", "", 1, 4)
        await self.run_for(1)
        await self.desk.timer_do("pause")
        await self.run_for(1)
        self.assertEqual(hook.call_args.args, (0.0, False))
        await self.desk.timer_do("resume")
        await self.run_for(1)
        self.set_herald(focus=False)
        await self.run_for(5)
        self.assertEqual(hook.call_args.args, (0.0, False))
        self.assertEqual(hook.call_count, 4)

    async def test_a_failing_hook_leaves_the_tick_running(self):
        self.hook("on_focus", side_effect=RuntimeError("no"))
        await self.desk.run_focus(5, "", "", 1, 4)
        await self.run_for(300)
        self.assertEqual(self.link.last("TIMER")["state"], "done")

    # --- The briefing ---

    async def briefed(self):
        await self.desk.refresh()
        await self.desk.briefed()

    async def test_today_shows_after_the_briefing_then_goes_back(self):
        await self.briefed()
        self.assertEqual(self.screen, "TASKS")
        await self.run_for(BRIEF_SECONDS - 1)
        self.assertEqual(self.screen, "TASKS")
        await self.run_for(1)
        self.assertEqual(self.screen, "CLOCK")

    async def test_a_press_keeps_today_up(self):
        await self.briefed()
        await self.press("RIGHT")
        await self.desk.select(None)
        await self.run_for(BRIEF_SECONDS + 5)
        self.assertEqual(self.screen, "TASKS")

    async def test_music_waits_for_today(self):
        await self.briefed()
        self.phone.media = {"title": "Clocks", "artist": "Coldplay", "playing": True}
        for _ in range(10):
            self.t += 1
            await self.desk.music_tick()
        self.assertEqual(self.screen, "TASKS")
        await self.run_for(BRIEF_SECONDS)
        await self.desk.music_tick()
        self.assertEqual((self.screen, self.desk.music_back), ("SPOTIFY", "CLOCK"))

    async def test_info_screen_over_today_goes_back_to_the_clock(self):
        await self.briefed()
        await self.desk.show_info("RAIN")
        await self.run_for(BRIEF_SECONDS)
        await self.desk.close_info()
        self.assertEqual(self.screen, "CLOCK")

    async def test_no_today_when_it_would_be_in_the_way(self):
        await self.desk.briefed()          # nothing on the list yet
        self.assertEqual(self.screen, "CLOCK")
        await self.desk.refresh()
        self.set_herald(brief=False)
        await self.desk.briefed()
        self.set_herald(brief=True)
        self.desk.phone_away = True
        await self.desk.briefed()
        self.assertEqual(self.screen, "CLOCK")
        self.desk.phone_away = False
        await self.desk.controller.show_screen("SYSTEM")
        await self.desk.briefed()
        self.assertEqual(self.screen, "SYSTEM")

    # --- The button ---

    async def test_hold_ok_toggles_quiet(self):
        hook = self.hook("on_quiet", side_effect=[True, False])
        await self.press("HOLD_OK")
        self.assertEqual(self.link.last("NOTIF")["title"], "Quiet for an hour")
        await self.press("HOLD_OK")
        self.assertEqual(self.link.last("NOTIF")["title"], "Herald is back")
        self.assertEqual(hook.call_count, 2)

    async def test_quiet_leaves_a_reminder_up(self):
        self.hook("on_quiet", return_value=True)
        await self.desk.controller.show_card("Reminder", "Gym", actions={"OK": ("Done", None)})
        await self.press("HOLD_OK")
        self.assertEqual([c["title"] for c in self.sent("NOTIF")], ["Gym"])

    async def test_no_hook_or_a_failing_one_shows_nothing(self):
        with mock.patch.object(desk_module, "on_quiet", None):
            await self.press("HOLD_OK")
        self.hook("on_quiet", side_effect=RuntimeError("no"))
        await self.press("HOLD_OK")
        self.assertEqual(self.sent("NOTIF"), [])

    # --- Settings and hooks ---

    async def test_settings(self):
        with self.assertRaises(ValueError):
            settings.merge(settings.defaults(), {"herald": {"hold": "yes"}})
        own = settings.merge(settings.defaults(), {"buttons": {"map": {"CLOCK": {"HOLD_OK": "screen:SYSTEM"}}}})
        self.assertEqual(settings.action_for(own, "HOLD_OK", "CLOCK", False), "screen:SYSTEM")
        older = settings.defaults()
        del older["herald"], older["buttons"]["map"]["CLOCK"]
        loaded = settings.merge(settings.defaults(), older)
        self.assertEqual(settings.action_for(loaded, "HOLD_OK", "CLOCK", False), "herald_quiet")
        self.assertTrue(loaded["herald"]["sleep"])

    async def test_run_hooks(self):
        with mock.patch.object(desk_run, "desk", None):
            await desk_run.moment(True, False)
            await desk_run.briefed()
        await self.desk.refresh()
        with mock.patch.object(desk_run, "desk", self.desk):
            await desk_run.moment(True, False)
            await desk_run.briefed()
        self.assertEqual((self.desk.night, self.screen), (True, "TASKS"))


del Scene

if __name__ == "__main__":
    unittest.main()
