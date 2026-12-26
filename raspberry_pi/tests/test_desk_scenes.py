"""Tests for firmware 2.25's extras (desk/scenes.py and friends): ticking
tasks and focus sessions from the clock, the next event, weather and rain,
what you missed, away, Sage's words and the sunrise.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import datetime
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import notifier  # noqa: E402
import speaker  # noqa: E402
from desk import ambient, complete, gallery, missed, settings  # noqa: E402
from desk.desk import Desk  # noqa: E402
from test_desk_features import TZ, FakeActions, FakeLink, FakePhone, alarm, at  # noqa: E402

TODAY = "2026-10-07"


class Actions(FakeActions):
    def mark_done(self, item_id, source):
        return self._save("done", item_id, lambda i: i.update(status="done", completedAt=self.stamp()))

    def create_item(self, payload, source, label):
        self.calls.append(("create", payload["id"]))
        self.list.append(payload)
        self.items[payload["id"]] = payload
        self.rev += 1
        return payload, self.rev


def task(item_id, title, **extra):
    return {"id": item_id, "title": title, "dueDate": TODAY, "status": "todo", "entityType": "task", **extra}


def hours(**chances):
    """Today's hourly rain chances: hours(h11=80, h12=70)."""
    return [(f"{TODAY}T{h:02d}:00", chances.get(f"h{h}", 0)) for h in range(24)]


class Scene(unittest.IsolatedAsyncioTestCase):
    fw = "2.25.0"

    async def asyncSetUp(self):
        self.clock = at(10, 0)
        self.t = 1000.0
        self.items = [task("gym", "Gym", dueTime="17:30"), task("rent", "Pay rent"),
                      task("taxes", "Taxes", dueDate="2026-10-01"), task("hid", "Surprise party", isHidden=True)]
        self.link = FakeLink()
        self.link.fw = self.fw
        self.phone = FakePhone()
        self.actions = Actions(self.items)
        self.actions.list = self.items
        self.actions.stamp = lambda: self.clock.astimezone(datetime.timezone.utc).isoformat()
        self.events = []
        self.forecast = None

        async def broadcast(event):
            self.events.append(event)

        async def weather():
            return self.forecast

        async def none(*args, **kwargs):
            return None

        self.desk = Desk(
            self.link, lambda: self.clock, self.phone, broadcast,
            items=lambda: [i for i in self.items if i.get("status") != "done"],
            completed=lambda since: [i for i in self.items if i.get("status") == "done" and not i.get("isHidden")],
            notes=lambda: [], actions=self.actions, weather=weather, cover=none, song_about=none,
            song_lyrics=none, mono=lambda: self.t,
        )
        self.desk.controller._clock = lambda: self.t
        self.desk.timer._clock = lambda: self.t
        self.desk.tick_delay = 0.01
        self.desk.loop = asyncio.get_running_loop()

    async def settle(self):
        await asyncio.sleep(0.05)

    def sent(self, cmd):
        return [c for c in self.link.sent if c["cmd"] == cmd]

    async def press(self, button):
        await self.desk.controller.on_button(button)

    async def on_tasks(self):
        await self.desk.refresh()
        await self.desk.controller.show_screen("TASKS")
        self.link.sent.clear()

    def finish_elsewhere(self, *ids, ago=5):
        for i in self.items:
            if i["id"] in ids:
                i["status"] = "done"
                i["completedAt"] = (self.clock - datetime.timedelta(seconds=ago)).isoformat()


class Tasks(Scene):
    async def test_list_carries_the_tally_and_leaves_out_hidden(self):
        self.finish_elsewhere("rent")
        await self.desk.refresh()
        self.assertEqual(self.link.last("SHOW_TASKS"),
                         {"cmd": "SHOW_TASKS", "items": ["17:30 Gym", "Taxes (overdue)"], "done": 1, "total": 3, "sel": -1})

    async def test_left_and_right_choose_and_wrap(self):
        await self.on_tasks()
        for button in ("RIGHT", "RIGHT", "RIGHT", "RIGHT", "LEFT"):
            await self.press(button)
        self.assertEqual([c["i"] for c in self.sent("TASK_SEL")], [0, 1, 2, 0, 2])

    async def test_choice_is_let_go_when_idle_or_on_leaving(self):
        await self.on_tasks()
        await self.press("RIGHT")
        self.t += 59
        await self.desk.scene_tick()
        self.assertEqual(self.desk.sel_row(), 0)
        self.t += 2
        await self.desk.scene_tick()
        self.assertEqual(self.link.last("TASK_SEL")["i"], -1)
        await self.press("RIGHT")
        await self.press("DOWN")
        self.assertEqual((self.desk.sel_id, self.link.last("TASK_SEL")["i"]), (None, -1))

    async def test_ok_chooses_first_then_ticks(self):
        await self.on_tasks()
        await self.press("OK")
        self.assertEqual((self.link.last("TASK_SEL")["i"], self.actions.calls), (0, []))
        await self.press("OK")
        self.assertEqual(self.items[0]["status"], "done")
        self.assertEqual(self.link.last("TASK_DONE"), {"cmd": "TASK_DONE", "i": 0, "done": 1, "total": 3})
        self.assertEqual(self.sent("SHOW_TASKS"), [])     # the tick shows first
        self.assertEqual(self.events[0]["changes"][0]["entityId"], "gym")
        await self.settle()
        self.assertEqual(self.link.last("SHOW_TASKS")["items"], ["Pay rent", "Taxes (overdue)"])
        self.assertEqual(len(self.sent("TASK_DONE")), 1)  # its own tick isn't lit twice

    async def test_a_repeating_task_gets_its_next_copy(self):
        self.items[1].update(repeatRule="daily", doseTimes=["08:00", "20:00"], key="TASK-4")
        await self.on_tasks()
        await self.desk.tick_task("rent")
        copy = self.items[-1]
        self.assertEqual((copy["title"], copy["dueDate"], copy["status"], copy["spawnedFromId"]),
                         ("Pay rent", "2026-10-08", "todo", "rent"))
        self.assertNotIn("key", copy)
        self.assertEqual((self.items[1]["spawnedNextId"], self.items[1]["dosesDone"]), (copy["id"], ["08:00", "20:00"]))
        self.assertEqual(len(self.events), 3)

    async def test_ticked_elsewhere_lights_once(self):
        await self.desk.refresh()
        self.finish_elsewhere("rent")
        await self.desk.refresh()
        self.assertEqual(self.link.last("TASK_DONE"), {"cmd": "TASK_DONE", "i": 1, "done": 1, "total": 3})
        await self.settle()
        self.finish_elsewhere("gym")          # within a few seconds: no second light
        await self.desk.refresh()
        self.assertEqual(len(self.sent("TASK_DONE")), 1)
        self.assertEqual(self.link.last("SHOW_TASKS")["done"], 2)

    async def test_a_bulk_or_old_sync_is_quiet(self):
        await self.desk.refresh()
        self.finish_elsewhere("rent", ago=3600)
        await self.desk.refresh()
        self.items += [task(f"b{n}", f"Bulk {n}") for n in range(5)]
        await self.desk.refresh()
        self.finish_elsewhere("b0", "b1", "b2", "b3", "b4")
        await self.desk.refresh()
        self.assertEqual(self.sent("TASK_DONE"), [])


    async def test_a_new_connection_gets_the_tally_at_once(self):
        self.link.fw = ""
        await self.desk.refresh()
        self.finish_elsewhere("rent")
        self.link.fw = "2.25.0"
        await self.desk.controller.redraw()
        self.assertEqual((self.link.last("SHOW_TASKS")["done"], self.link.last("SHOW_TASKS")["sel"]), (1, -1))


class Song(Scene):
    async def test_position_for_new_firmware_only(self):
        self.phone.media = {"title": "Clocks", "artist": "Coldplay", "playing": False, "duration": 307.0,
                            "elapsed": 61.5, "elapsedAt": time.time(), "rate": 1.0}
        await self.desk.show_media(self.phone.media)
        song = self.link.last("SPOTIFY")
        self.assertEqual((song["progress_ms"], song["duration_ms"]), (61500, 307000))
        self.link.fw = "2.24.1"
        await self.desk.show_media(self.phone.media)
        song = self.link.last("SPOTIFY")
        self.assertEqual((song["progress_ms"], song["duration_ms"]), (0, 0))


class OlderClock(Scene):
    fw = "2.24.1"

    async def test_gets_exactly_what_it_did(self):
        self.forecast = {"cmd": "WEATHER", "temp_c": 20.0, "icon": "clear", "hi": 30, "lo": 20, "sunrise": 360,
                         "sunset": 1080, "hours": hours(h11=90)}
        await self.desk.controller.redraw()
        await self.desk.refresh()
        await self.desk.update_weather()
        await self.desk.scene_tick()
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(True)
        await self.desk.voice("Hello")
        await self.desk.controller.show_screen("TASKS")
        for button in ("LEFT", "OK", "RIGHT", "HOLD_OK"):
            await self.press(button)
        new = {"TASK_SEL", "TASK_DONE", "NEXT", "RAIN", "AWAY", "MISSED", "SUNRISE", "VOICE_STATE"}
        self.assertEqual(new & set(self.link.cmds()), set())
        self.assertEqual(set(self.link.last("SHOW_TASKS")), {"cmd", "items"})
        self.assertEqual(self.link.last("WEATHER"), {"cmd": "WEATHER", "temp_c": 20.0, "icon": "clear"})
        self.assertNotIn("press", self.link.last("LIGHTS"))
        self.assertEqual(self.link.last("NIGHT"), {"cmd": "NIGHT", "on": False})
        self.assertEqual((self.actions.calls, self.desk.timer.state), ([], "idle"))


class Focus(Scene):
    async def finish(self):
        self.t = self.desk.timer.ends_at
        await self.desk.tools_tick()
        self.assertEqual(self.desk.timer.state, "done")

    async def start(self):
        await self.on_tasks()
        await self.press("RIGHT")
        await self.press("HOLD_OK")

    async def test_sessions_and_breaks(self):
        await self.start()
        timer = self.link.last("TIMER")
        self.assertEqual((timer["label"], timer["focus"], timer["break"], timer["session"], timer["sessions"],
                          timer["total_ms"]), ("Gym", True, False, 1, 4, 25 * 60000))
        self.assertEqual(self.desk.controller.screen, "TIMER")
        await self.finish()
        await self.press("RIGHT")
        timer = self.link.last("TIMER")
        self.assertEqual((timer["break"], timer["session"], timer["total_ms"]), (True, 1, 5 * 60000))
        await self.finish()
        await self.press("OK")
        timer = self.link.last("TIMER")
        self.assertEqual((timer["break"], timer["session"], timer["label"]), (False, 2, "Gym"))
        self.assertEqual(self.actions.calls, [])

    async def test_ok_on_a_finished_session_ticks_its_task(self):
        await self.start()
        await self.finish()
        await self.press("OK")
        self.assertEqual(self.items[0]["status"], "done")
        self.assertEqual(self.link.last("TIMER")["state"], "idle")
        self.assertNotIn("focus", self.link.last("TIMER"))

    async def test_other_buttons_and_cancel_leave_nothing_behind(self):
        await self.desk.focus_start()
        self.assertEqual(self.link.last("TIMER")["label"], "Focus")
        await self.finish()
        await self.press("UP")
        self.assertEqual(self.link.last("TIMER"), {"cmd": "TIMER", "state": "idle", "left_ms": 0,
                                                   "total_ms": 25 * 60000, "label": ""})
        await self.desk.focus_start()
        await self.desk.timer_do("start", 60, "Eggs")
        self.assertNotIn("focus", self.link.last("TIMER"))
        self.assertEqual(self.desk.timer.task_id, "")

    async def test_toggle(self):
        await self.desk.focus_toggle()
        await self.desk.focus_toggle()
        self.assertEqual(self.desk.timer.state, "paused")


class Next(Scene):
    async def test_next_timed_thing_today(self):
        await self.desk.refresh()
        self.assertEqual(self.link.last("NEXT"), {"cmd": "NEXT", "title": "Gym", "h": 17, "m": 30, "in_s": 27000})
        self.link.sent.clear()
        self.clock = at(10, 1)
        await self.desk.scene_tick()
        self.assertEqual(self.sent("NEXT"), [])                   # unchanged
        self.clock = at(17, 31)
        await self.desk.scene_tick()
        self.assertEqual(self.link.last("NEXT"), {"cmd": "NEXT"})

    async def test_switched_off(self):
        self.desk.settings["lights"]["scenes"]["next"] = False
        await self.desk.refresh()
        self.assertEqual(self.link.last("NEXT"), {"cmd": "NEXT"})


class Weather(unittest.IsolatedAsyncioTestCase):
    async def test_reads_the_day_and_the_hours(self):
        data = {"current_weather": {"temperature": 21.34, "weathercode": 2},
                "daily": {"temperature_2m_max": [29.6], "temperature_2m_min": [19.2],
                          "sunrise": [f"{TODAY}T06:12"], "sunset": [f"{TODAY}T18:05"]},
                "hourly": {"time": [f"{TODAY}T00:00"], "precipitation_probability": [None]}}
        urls = []

        class Client:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def get(self, url):
                urls.append(url)
                return mock.Mock(json=lambda: data, raise_for_status=lambda: None)

        with mock.patch.object(ambient.httpx, "AsyncClient", Client):
            weather = await ambient.fetch_weather()
            self.assertEqual(weather, {"cmd": "WEATHER", "temp_c": 21.3, "icon": "cloudy", "hi": 30, "lo": 19,
                                       "sunrise": 372, "sunset": 1085, "hours": [(f"{TODAY}T00:00", 0)]})
            data.pop("daily")
            data.pop("hourly")
            self.assertEqual(set(await ambient.fetch_weather()), {"cmd", "temp_c", "icon"})
        self.assertIn("precipitation_probability", urls[0])


class Rain(Scene):
    async def forecast_is(self, icon="clear", **chances):
        self.forecast = {"cmd": "WEATHER", "temp_c": 20.0, "icon": icon, "hi": 30, "lo": 20, "sunrise": 360,
                         "sunset": 1080, "hours": hours(**chances)}
        await self.desk.update_weather()
        await self.desk.rain_tick()

    async def test_warns_once_and_clears(self):
        await self.desk.refresh()
        await self.forecast_is(h11=80, h12=70)
        rain = self.link.last("RAIN")
        self.assertEqual((rain["title"], rain["note"], rain["h0"], rain["pct"][:3], rain["alert"]),
                         ("Rain from about 11:00", "Take an umbrella if you go out", 10, [0, 80, 70], True))
        self.assertEqual((len(rain["pct"]), self.desk.controller.screen), (12, "RAIN"))
        self.assertNotIn("hours", self.link.last("WEATHER"))
        await self.press("OK")
        self.assertEqual(self.desk.controller.screen, "CLOCK")
        self.clock = at(11, 30)
        await self.forecast_is(h11=80, h12=75, h13=65)
        self.assertEqual([c["alert"] for c in self.sent("RAIN")], [True, False])
        self.clock = at(14, 1)
        await self.desk.rain_tick()
        self.assertEqual(self.link.last("RAIN"), {"cmd": "RAIN", "on": False})
        self.assertEqual(len(self.sent("RAIN")), 3)

    async def test_names_the_next_event_and_12_hour_time(self):
        self.desk.settings["clock"]["hour24"] = False
        self.clock = at(16, 0)
        await self.desk.refresh()
        await self.forecast_is(h17=90)
        rain = self.link.last("RAIN")
        self.assertEqual((rain["title"], rain["note"]), ("Rain from about 5 PM", "Take an umbrella to Gym"))

    async def test_screen_goes_back_by_itself(self):
        self.desk.rain_shows = 0.01
        await self.forecast_is(h11=80)
        await self.settle()
        self.assertEqual(self.desk.controller.screen, "CLOCK")

    async def test_not_when_raining_far_off_or_switched_off(self):
        await self.forecast_is(icon="rain", h10=90, h11=80)
        await self.forecast_is(h10=90, h11=80)       # a lull in the same spell
        await self.forecast_is(h18=90)
        self.desk.settings["lights"]["scenes"]["rain"] = False
        self.desk.rain_end = None
        await self.forecast_is(h11=80)
        self.assertEqual(self.sent("RAIN"), [])

    async def test_waits_out_the_night_an_absence_and_a_card(self):
        self.clock = at(6, 0)
        await self.forecast_is(h8=80)
        self.assertEqual(self.sent("RAIN"), [])
        self.clock = at(7, 0)
        self.desk.phone_away = True
        await self.desk.rain_tick()
        self.desk.phone_away = False
        await self.desk.controller.show_card("Sage", "x", actions={"OK": ("Ok", self.settle)})
        await self.desk.rain_tick()
        self.assertEqual(self.sent("RAIN"), [])
        await self.desk.controller.clear_card()
        await self.desk.rain_tick()
        self.assertEqual(self.link.last("RAIN")["on"], True)

    async def test_a_failed_fetch_keeps_the_last(self):
        await self.forecast_is(h11=80)
        self.forecast = None
        await self.desk.update_weather()
        self.assertEqual(self.desk.weather["icon"], "clear")
        self.assertTrue(self.desk.rain_hours)


def note(title, app="WhatsApp", app_id="net.whatsapp.WhatsApp", message="the secret words", **extra):
    return {"id": title, "app": app, "appId": app_id, "title": title, "message": message, "color": "#25D366", **extra}


class Missed(Scene):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.desk.missed_wait = 30

    def test_filters(self):
        self.assertIsNone(missed.who(note("+91 98765 43210")))
        self.assertIsNone(missed.who(note("Swiggy", app="Swiggy", app_id="in.swiggy.ios")))
        self.assertIsNone(missed.who(note("TACBEL-P", app="Messages", app_id="com.apple.MobileSMS")))
        self.assertIsNone(missed.who(note("Shop", app_id="com.apple.MobileSMS", message="50% off, use code X")))
        self.assertIsNone(missed.who(note("Mum", category="incoming call")))
        self.assertIsNone(missed.who(note("Sage", app_id="com.apple.mobilemail")))
        self.assertEqual(missed.who(note("Big headline", app="News", app_id="com.apple.news"))["sender"], "")

    def test_grouped_newest_first_names_only(self):
        entries = [missed.who(n) for n in (
            note("Priya"), note("Priya"), note("Insta", app="Instagram", app_id="com.burbn.instagram"),
            note("Headline", app="News", app_id="x.news"), note("Family group"))]
        self.assertEqual([(m["app"], m["text"], m["n"]) for m in missed.summary(entries)],
                         [("WhatsApp", "Family group, Priya", 3), ("News", "1 new", 1), ("Instagram", "Insta", 1)])

    async def leave_and_return(self):
        self.phone.last_seen = 1.0
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(True)

    async def test_shown_once_after_the_welcome(self):
        self.desk.on_event({"type": "PHONE_NOTIFICATION", "notification": note("Seen at home")})
        await self.settle()
        await self.desk.controller.clear_card()
        await self.leave_and_return()
        self.assertEqual(self.link.last("NOTIF")["app"], "Sage")
        self.assertTrue(self.desk.wants_missed())
        self.desk.phone_note(note("Seen at home", preExisting=True))   # shown before you left
        self.desk.phone_note(note("Priya", preExisting=True))
        await self.desk.scene_tick()
        self.assertEqual(self.sent("MISSED"), [])
        self.t += 31
        await self.desk.scene_tick()
        await self.desk.scene_tick()
        self.assertEqual(self.sent("MISSED"), [{"cmd": "MISSED", "list": [
            {"app": "WhatsApp", "text": "Priya", "n": 1, "color": "#25D366"}]}])
        self.assertEqual(self.desk.controller.screen, "MISSED")
        self.assertNotIn("secret words", str(self.sent("MISSED")))
        await self.press("OK")
        self.assertEqual(self.link.last("MISSED"), {"cmd": "MISSED", "list": []})
        self.assertEqual((self.desk.controller.screen, self.desk.missed), ("CLOCK", []))

    async def test_live_ones_while_out_and_gone_after_half_an_hour(self):
        await self.desk.phone_presence(False)
        self.desk.on_event({"type": "PHONE_NOTIFICATION", "notification": note("Priya")})
        self.phone.last_seen = 1.0
        await self.desk.phone_presence(True)
        self.t += 31
        await self.desk.scene_tick()
        self.assertEqual(self.desk.controller.screen, "MISSED")
        self.t += 30 * 60
        await self.desk.scene_tick()
        self.assertEqual((self.desk.controller.screen, self.desk.missed), ("CLOCK", []))

    async def test_switched_off(self):
        self.desk.settings["lights"]["scenes"]["missed"] = False
        await self.leave_and_return()
        self.assertFalse(self.desk.wants_missed())
        self.desk.phone_note(note("Priya", preExisting=True))
        self.assertEqual(self.desk.missed, [])


class AwayVoiceSunrise(Scene):
    async def test_away_follows_the_phone_and_is_resent(self):
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(False)
        self.assertEqual(self.sent("AWAY"), [{"cmd": "AWAY", "on": True}])
        self.link.sent.clear()
        await self.desk.controller.redraw()
        self.assertEqual(self.link.last("AWAY"), {"cmd": "AWAY", "on": True})
        for cmd in ("SHOW_TASKS", "NEXT", "RAIN", "MISSED", "VOICE_STATE", "SUNRISE", "NIGHT", "LIGHTS"):
            self.assertIn(cmd, self.link.cmds())
        self.assertEqual(self.link.last("NIGHT")["screen"], 30)
        self.assertEqual(self.link.last("LIGHTS")["press"], True)

    async def test_voice(self):
        await self.desk.voice("Caf\u00e9 is ready. " + "word " * 40)
        said = self.link.last("VOICE_STATE")
        self.assertEqual(said["state"], "SPEAKING")
        self.assertTrue(said["subtitle"].startswith("Cafe is ready. word"))
        self.assertTrue(said["subtitle"].endswith("word"))
        self.assertLessEqual(len(said["subtitle"]), 110)
        await self.desk.voice("")
        self.assertEqual(self.link.last("VOICE_STATE"), {"cmd": "VOICE_STATE", "state": "IDLE"})

    async def test_voice_says_nothing_on_screen_about_hidden_things(self):
        await self.desk.voice("Don't forget the surprise party, sir.")
        await self.desk.voice("")
        await self.desk.controller.show_card("Sage", "x", actions={"OK": ("Ok", self.settle)})
        await self.desk.voice("Hello")
        self.assertEqual(self.sent("VOICE_STATE"), [])

    async def test_speaker_reports_real_playback_and_survives_failure(self):
        said = []

        async def hook(text):
            said.append(text)

        async def fail(*args):
            raise RuntimeError("no sound")

        async def yes(*args, **kwargs):
            return True

        async def rendered(*args, **kwargs):
            self.assertEqual(said, [])   # nothing on screen while the speech is made
            return str(Path(tempfile.mkdtemp()) / "a.wav")

        voice = speaker.Speaker()
        voice.on_voice = hook
        with mock.patch.object(speaker, "get_settings", lambda: dict(speaker.DEFAULTS)), \
                mock.patch.object(speaker, "has_output", lambda s: True), \
                mock.patch.object(speaker, "voice_problem", lambda: ""), \
                mock.patch.object(speaker.shutil, "which", lambda n: n), \
                mock.patch.object(voice, "_quiet", lambda *a, **k: False), \
                mock.patch.object(voice, "_publish", yes), \
                mock.patch.object(voice, "ensure_connected", yes), \
                mock.patch.object(voice, "_render", rendered), \
                mock.patch.object(voice, "_play", fail):
            with self.assertRaises(RuntimeError):
                await voice._speak("Hello", "test")
        self.assertEqual(said, ["Hello", ""])

    async def test_sunrise(self):
        self.items.append(alarm(h=7, m=0))
        self.clock = at(6, 40)
        await self.desk.refresh()
        await self.desk.scene_tick()
        self.assertEqual(self.sent("SUNRISE"), [])
        self.clock = at(6, 50)
        await self.desk.scene_tick()
        await self.desk.scene_tick()
        self.assertEqual(self.sent("SUNRISE"), [{"cmd": "SUNRISE", "left_s": 600, "total_s": 600}])
        self.clock = at(6, 55)
        self.link.sent.clear()
        await self.desk.controller.redraw()
        self.assertEqual(self.sent("SUNRISE"), [{"cmd": "SUNRISE", "left_s": 300, "total_s": 600}])
        self.items[-1]["remindAt"] = None              # switched off
        await self.desk.refresh()
        await self.desk.scene_tick()
        self.assertEqual(self.link.last("SUNRISE"), {"cmd": "SUNRISE", "left_s": 0, "total_s": 0})

    async def test_sunrise_ends_when_the_alarm_is_stopped_not_when_it_rings(self):
        self.items.append(alarm(h=7, m=0))
        self.clock = at(6, 55)
        await self.desk.refresh()
        await self.desk.scene_tick()
        self.link.sent.clear()
        self.clock = at(7, 0)
        await self.desk.scene_tick()           # ring() hasn't run yet
        await self.desk.ring()
        await self.desk.scene_tick()
        self.assertEqual(self.sent("SUNRISE"), [])
        await self.press("OK")
        self.assertEqual(self.sent("SUNRISE"), [{"cmd": "SUNRISE", "left_s": 0, "total_s": 0}])

    async def test_no_sunrise_while_away_or_when_off(self):
        self.items.append(alarm(h=7, m=0))
        self.clock = at(6, 55)
        await self.desk.refresh()
        self.desk.phone_away = True
        await self.desk.scene_tick()
        self.desk.phone_away = False
        self.desk.settings["alarm"]["sunriseMinutes"] = 0
        await self.desk.scene_tick()
        self.assertEqual(self.sent("SUNRISE"), [])


class Settings(unittest.TestCase):
    def test_new_settings(self):
        s = settings.defaults()
        self.assertEqual(s["focus"], {"minutes": 25, "breakMinutes": 5, "sessions": 4})
        self.assertEqual((s["alarm"]["sunriseMinutes"], s["night"]["screenBrightness"]), (10, 30))
        self.assertEqual(set(s["lights"]["scenes"].values()), {True})
        s = settings.merge(s, {"lights": {"scenes": {"rain": False}}, "clock": {"style": "horizon"},
                               "focus": {"sessions": 2}, "buttons": {"map": {"TASKS": {"OK": "focus_toggle"}}}})
        self.assertEqual((s["lights"]["scenes"]["rain"], s["lights"]["scenes"]["voice"]), (False, True))
        for bad in ({"lights": {"scenes": {"disco": True}}}, {"focus": {"minutes": 4}},
                    {"focus": {"breakMinutes": 31}}, {"focus": {"sessions": 9}},
                    {"alarm": {"sunriseMinutes": 31}}, {"night": {"screenBrightness": 5}},
                    {"night": {"brightness": 101}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.merge(s, bad)

    def test_old_brightness_is_clamped(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(notifier, "DB_PATH", str(Path(tmp) / "s.db")):
            notifier.init_tables()
            conn = notifier._connect()
            conn.execute("INSERT INTO metadata (key, value) VALUES (?, ?)",
                         (settings.KEY, '{"lights": {"brightness": 255}, "night": {"brightness": 140}}'))
            conn.commit()
            conn.close()
            loaded = settings.load()
        self.assertEqual((loaded["lights"]["brightness"], loaded["night"]["brightness"]), (100, 100))

    def test_forty_percent_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(notifier, "DB_PATH", str(Path(tmp) / "s.db")):
            settings.save({"lights": {"brightness": 40}})   # 40 of 255 was once the default, and is read as 100
            self.assertEqual(settings.load()["lights"]["brightness"], 40)


class Repeats(unittest.TestCase):
    def test_next_occurrence_matches_the_app(self):
        today = datetime.date(2026, 10, 7)   # a Wednesday
        cases = [("daily", "2026-10-01", "2026-10-08"), ("weekdays", "2026-10-09", "2026-10-12"),
                 ("weekly", "2026-10-07", "2026-10-14"), ("weekly:0,5", "2026-10-07", "2026-10-09"),
                 ("monthly", "2026-01-31", "2026-10-31"), ("monthly:last", "2026-10-07", "2026-11-30"),
                 ("yearly", "2026-10-07", "2027-10-07"), ("every:2:weeks", "2026-10-07", "2026-10-21"),
                 ("after:3:days", "2026-09-01", "2026-10-10")]
        for rule, due, expected in cases:
            with self.subTest(rule=rule):
                self.assertEqual(complete.next_occurrence(rule, due, today).isoformat(), expected)
        self.assertIsNone(complete.next_occurrence("now and then", None, today))

    def test_a_lead_reminder_moves_with_the_copy(self):
        copy = complete.next_copy({"id": "a", "repeatRule": "daily", "dueDate": "2026-10-07", "dueTime": "18:00",
                                   "reminderLeadMinutes": 30, "remindAt": "2026-10-07T17:30"}, datetime.date(2026, 10, 7))
        self.assertEqual(copy["remindAt"], "2026-10-08T17:30")


class Slides(unittest.TestCase):
    def test_only_a_new_clock_gets_a_slide_already_placed(self):
        sent = []

        async def send(message):
            sent.append(message)
            return True

        for placed in (True, False):
            g = gallery.Gallery(send_binary=send, send_json=send, completed=list, notes=list)
            g.configure({}, {"left": 10, "right": 0, "top": 0, "bottom": 0, "frame": True})
            g.placed = lambda: placed
            g.slides = [{"type": "quote", "text": "Hello", "author": "Me"}]
            sent.clear()
            asyncio.run(g.show_current())
            self.assertEqual(sent[0].get("placed", False), placed)
            row = sent[1 + 6][8:8 + 640]     # the first row of the strip at 120
            self.assertEqual(row[:2] == bytes(2), placed)   # black at the left only when the Pi makes room itself

    def test_text_stays_on_the_card(self):
        self.assertEqual(gallery.card_rect({}), (6, 0, 314, 236))
        self.assertEqual(gallery.card_rect({"left": 10, "right": 0, "top": 0, "bottom": 0, "frame": True}),
                         (28, 20, 292, 200))
        screen = {"left": 10, "right": 8, "top": 6, "bottom": 4, "frame": True}
        x, y, w, h = gallery.card_rect(screen)
        for text in ("Short.", "A very long note " * 30, "x" * 200):
            img = gallery._render_slide(text, "footer " * 20, "label " * 20, screen=screen)
            self.assertEqual(img.size, (320, 240))
            # Black outside the card, and no text in the card's margins.
            self.assertEqual(img.getpixel((x - 1, y + 50)), (0, 0, 0))
            for edge in ((x, y, x + 20, y + h), (x + w - 20, y, x + w, y + h), (x, y, x + w, y + 8),
                         (x, y + h - 8, x + w, y + h)):
                self.assertLess(max(img.crop(edge).convert("L").getdata()), 120, (text[:10], edge))


if __name__ == "__main__":
    unittest.main()
