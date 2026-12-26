"""Tests for desk/desk.py and its helpers: the Today list, alarms, reminder
cards, the phone's notifications and music, and the ambient bits.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import datetime
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "desk.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desk import ambient, art, today  # noqa: E402
from desk.alarms import Alarms  # noqa: E402
from desk.desk import Desk  # noqa: E402

TZ = ZoneInfo("Asia/Kolkata")


def at(h, m, s=0, day=7):
    return datetime.datetime(2026, 10, day, h, m, s, tzinfo=TZ)


class FakeLink:
    def __init__(self):
        self.sent = []
        self.binary = []
        self.connected = True
        self.on_ready = self.on_button = None

    async def send(self, command):
        self.sent.append(command)
        return True

    async def send_binary(self, data):
        self.binary.append(data)
        return True

    def cmds(self):
        return [c["cmd"] for c in self.sent]

    def last(self, cmd):
        return next(c for c in reversed(self.sent) if c["cmd"] == cmd)


class FakePhone:
    def __init__(self, available=True, home=True):
        self.available = available
        self.home = home
        self.media = {"title": "", "artist": "", "playing": False}
        self.commands = []
        self.last_seen = 0.0
        self.actions = []

    async def perform_action(self, note_id, positive):
        self.actions.append((note_id, positive))
        return True

    async def send_command(self, command):
        self.commands.append(command)
        return True


class FakeActions:
    """item_actions on a dict of items, recording each call."""

    def __init__(self, items):
        self.items = {i["id"]: i for i in items}
        self.calls = []
        self.rev = 100

    def _save(self, name, item_id, change):
        self.calls.append((name, item_id))
        if item_id not in self.items:
            return None
        change(self.items[item_id])
        self.rev += 1
        return self.items[item_id], self.rev

    def set_fields(self, item_id, fields, source):
        return self._save("set_fields", item_id, lambda i: i.update(fields))

    def mark_done(self, item_id, source):
        return self._save("done", item_id, lambda i: i.update(status="done"))

    def snooze(self, item_id, source, minutes=60):
        return self._save("snooze", item_id, lambda i: i.update(snoozedUntil=f"+{minutes}"))

    def move_to_tomorrow(self, item_id, source, day):
        return self._save("tomorrow", item_id, lambda i: i.update(dueDate=str(day + datetime.timedelta(days=1))))


RING = {"cmd": "ALARM_RING", "label": "Wake up", "tone": "pulse", "volume": 80, "snooze": 5}


def alarm(item_id="wake", h=7, m=0, day=7, remind=None):
    when = f"2026-10-{day:02d}T{h:02d}:{m:02d}"
    return {"id": item_id, "title": "Wake up", "labels": ["Alarm"], "entityType": "reminder",
            "startAt": when, "remindAt": remind if remind is not None else when, "dueDate": when[:10]}


class Helpers(unittest.TestCase):
    def test_today_lines(self):
        items = [
            {"id": "1", "title": "Gym", "dueDate": "2026-10-07", "dueTime": "07:30"},
            {"id": "2", "title": "Write the report", "dueDate": "2026-10-07"},
            {"id": "3", "title": "Taxes", "dueDate": "2026-10-01"},
            {"id": "4", "title": "Later", "dueDate": "2026-10-09"},
            alarm(),
        ]
        self.assertEqual(today.lines(items, at(6, 0), TZ), ["07:30 Gym", "Write the report", "Taxes (overdue)"])

    def test_today_keeps_five(self):
        items = [{"id": str(n), "title": f"Thing {n}", "dueDate": "2026-10-07"} for n in range(8)]
        self.assertEqual(len(today.lines(items, at(6, 0), TZ)), 5)

    def test_alarm_rings_once_and_again_after_snooze(self):
        alarms = Alarms(TZ)
        alarms.load([alarm(), {"id": "plain", "remindAt": "2026-10-07T07:00"}])
        self.assertEqual([a.id for a in alarms.alarms], ["wake"])
        self.assertIsNone(alarms.due(at(6, 59, 59)))
        self.assertEqual(alarms.due(at(7, 0, 0)).id, "wake")
        alarms.ringing = None
        self.assertIsNone(alarms.due(at(7, 0, 1)))  # not twice
        snoozed = alarm(remind=Alarms.snoozed(at(7, 0, 5))["remindAt"])
        self.assertEqual(snoozed["remindAt"], "2026-10-07T07:05")
        alarms.load([snoozed])
        self.assertEqual(alarms.next(at(7, 1)).h, 7)  # still shows as set for 07:00
        self.assertEqual(alarms.due(at(7, 5)).id, "wake")

    def test_missed_alarm_rolls_to_the_next_day(self):
        alarms = Alarms(TZ)
        alarms.load([alarm(h=6, m=30)])
        self.assertEqual([a.id for a in alarms.missed(at(9, 0))], ["wake"])
        self.assertEqual(Alarms.rolled(alarms.alarms[0], at(9, 0)),
                         {"remindAt": "2026-10-08T06:30", "startAt": "2026-10-08T06:30", "dueDate": "2026-10-08"})
        self.assertEqual(alarms.missed(at(6, 33)), [])  # still within the ringing window

    def test_switched_off_alarm_does_not_ring(self):
        alarms = Alarms(TZ)
        alarms.load([alarm(remind="")])
        self.assertIsNone(alarms.due(at(7, 0)))
        self.assertIsNone(alarms.next(at(6, 0)))

    def test_weather_icons(self):
        self.assertEqual([ambient.weather_icon(c) for c in (0, 2, 61, 73, 95)], ["clear", "cloudy", "rain", "snow", "storm"])

    def test_vitals_read_proc_and_sys(self):
        root = Path(tempfile.mkdtemp())
        (root / "proc").mkdir()
        (root / "sys/class/thermal/thermal_zone0").mkdir(parents=True)
        (root / "sys/class/thermal/thermal_zone0/temp").write_text("52300\n")
        (root / "proc/meminfo").write_text("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 250 kB\n")
        (root / "proc/stat").write_text("cpu  100 0 100 700 100 0 0 0\n")
        vitals = ambient.Vitals(str(root))
        vitals.cpu_pct()
        (root / "proc/stat").write_text("cpu  150 0 150 800 100 0 0 0\n")
        stats = vitals.command()
        self.assertEqual((stats["cpu_temp"], stats["cpu_pct"], stats["ram_pct"]), (52.3, 50, 75))

    def test_upcoming_alarms_are_the_next_day_soonest_first(self):
        alarms = Alarms(TZ)
        alarms.load([alarm("late", 22, 0), alarm("wake", 7, 0), alarm("old", 5, 0), alarm("far", 7, 0, day=9)])
        self.assertEqual([a.id for a in alarms.upcoming(at(6, 0))], ["wake", "late"])

    @unittest.skipIf(art.Image is None, "Pillow not installed")
    def test_art_frame(self):
        frame = art.encode(art.Image.new("RGB", (300, 300), (255, 0, 0)))
        self.assertEqual(len(frame), art.FRAME_LEN)
        self.assertEqual(frame[:6], bytes([0xAA, 0xBB, 100, 100, 0x00, 0xF8]))  # red, little-endian
        self.assertEqual(len(art.placeholder("Song", "Artist")), 20004)


class DeskTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = at(6, 0)
        self.items = [
            {"id": "gym", "title": "Gym", "dueDate": "2026-10-07", "dueTime": "07:30", "status": "todo"},
            alarm(),
        ]
        self.link = FakeLink()
        self.phone = FakePhone()
        self.actions = FakeActions(self.items)
        self.events = []
        self.covers = []

        async def broadcast(event):
            self.events.append(event)

        async def cover(title, artist):
            self.covers.append((title, artist))
            return b"\xaa\xbb\x64\x64" + bytes(art.FRAME_LEN - 4)

        async def weather():
            return {"cmd": "WEATHER", "temp_c": 24.5, "icon": "rain"}

        self.lookups = []

        async def about(title, artist, **details):
            self.lookups.append((title, details))
            return {"genre": "Alt rock", "bpm": 131, "energy": 0.7, "facts": ["Released in 2002 on A Rush of Blood to the Head."]}

        async def lyrics(title, artist, duration=0):
            return [(0.0, ""), (10.0, "The lights go out and I can't be saved"), (16.0, "Tides that I tried to swim against")]

        self.desk = Desk(
            self.link, lambda: self.clock, self.phone, broadcast,
            items=lambda: [i for i in self.items if i.get("status") != "done"],
            actions=self.actions, weather=weather, cover=cover, song_about=about, song_lyrics=lyrics,
        )
        self.desk.loop = asyncio.get_running_loop()

    async def test_refresh_sends_today_and_the_next_alarm(self):
        await self.desk.refresh()
        self.assertEqual(self.link.last("SHOW_TASKS")["items"], ["07:30 Gym"])
        clock = self.link.last("CLOCK")
        self.assertEqual((clock["alarm_h"], clock["alarm_m"]), (7, 0))
        self.link.sent.clear()
        await self.desk.refresh()
        self.assertEqual(self.link.sent, [])  # nothing changed, nothing sent

    async def test_sync_events_refresh_the_list(self):
        await self.desk.refresh()
        self.items[0]["status"] = "done"
        self.desk.on_event({"type": "SYNC_APPLIED", "changes": []})
        self.desk.on_event({"type": "SYNC_APPLIED", "changes": []})  # one refresh for a burst
        await asyncio.sleep(0.7)
        self.assertEqual(self.link.last("SHOW_TASKS")["items"], [])
        self.assertEqual(self.link.cmds().count("SHOW_TASKS"), 2)

    async def test_missed_alarm_is_set_for_tomorrow(self):
        self.clock = at(9, 0)
        await self.desk.refresh()
        self.assertEqual(self.actions.calls, [("set_fields", "wake")])
        self.assertEqual(self.items[1]["remindAt"], "2026-10-08T07:00")
        self.assertEqual(self.events[0]["changes"][0]["entityId"], "wake")

    async def test_alarm_rings_then_snoozes_then_stops(self):
        await self.desk.refresh()
        self.clock = at(7, 0, 0)
        await self.desk.ring()
        self.assertEqual(self.link.sent[-1], RING)
        await self.desk.controller.on_button("RIGHT")
        self.assertEqual(self.link.sent[-1], {"cmd": "ALARM_OFF"})
        self.assertEqual(self.items[1]["remindAt"], "2026-10-07T07:05")
        self.assertEqual(self.items[1]["startAt"], "2026-10-07T07:00")

        await self.desk.refresh()
        self.clock = at(7, 5, 0)
        await self.desk.ring()
        self.assertEqual(self.link.sent[-1], RING)
        await self.desk.controller.on_button("OK")
        self.assertIn({"cmd": "ALARM_OFF"}, self.link.sent[-3:])
        self.assertEqual(self.items[1]["remindAt"], "2026-10-08T07:00")
        self.assertNotIn("EMOTION", self.link.cmds())  # no face any more

    async def test_unanswered_alarm_stops(self):
        await self.desk.refresh()
        self.clock = at(7, 0)
        await self.desk.ring()
        self.clock = at(7, 11)
        await self.desk.ring()
        self.assertEqual(self.link.last("ALARM_OFF"), {"cmd": "ALARM_OFF"})
        self.assertEqual(self.items[1]["remindAt"], "2026-10-08T07:00")

    async def test_reminder_at_home_is_a_card_with_actions(self):
        message = {"title": "Gym", "body": "Due today at 7:30 AM"}
        took = await asyncio.to_thread(self.desk.clock_reminder, self.items[0], message)
        self.assertTrue(took)
        await asyncio.sleep(0.05)
        self.assertNotIn("SCREEN", self.link.cmds())  # firmware 2 shows cards over any screen
        self.assertEqual(self.link.last("NOTIF"), {"cmd": "NOTIF", "app": "Reminder", "title": "Gym", "body": "Due today at 7:30 AM",
                                                   "color": "#FF9F43", "kind": "sage"})
        self.assertEqual(self.link.last("ACTIONS"), {"cmd": "ACTIONS", "left": "Tomorrow", "ok": "Done", "right": "Snooze"})
        await self.desk.controller.on_button("OK")
        self.assertEqual(self.actions.calls, [("done", "gym")])
        self.assertEqual(self.events[-1]["type"], "SYNC_APPLIED")
        self.assertEqual(self.events[-1]["changes"][0]["clientId"], "desk")

    async def test_reminder_buttons_snooze_and_tomorrow(self):
        for button, call in (("RIGHT", "snooze"), ("LEFT", "tomorrow")):
            await self.desk.show_reminder(self.items[0], {"title": "Gym", "body": ""})
            await self.desk.controller.on_button(button)
            self.assertEqual(self.actions.calls[-1], (call, "gym"))
        self.assertEqual(self.items[0]["dueDate"], "2026-10-08")

    async def test_reminder_routing(self):
        message = {"title": "Gym", "body": ""}
        self.phone.home = False
        self.assertFalse(await asyncio.to_thread(self.desk.clock_reminder, self.items[0], message))
        self.phone.available = False  # can't tell: both get it
        self.assertFalse(await asyncio.to_thread(self.desk.clock_reminder, self.items[0], message))
        await asyncio.sleep(0.05)
        self.assertEqual(self.link.cmds().count("NOTIF"), 1)
        self.assertTrue(await asyncio.to_thread(self.desk.clock_reminder, self.items[1], message))  # alarms ring themselves
        self.link.connected = False
        self.phone.available = self.phone.home = True
        self.assertFalse(await asyncio.to_thread(self.desk.clock_reminder, self.items[0], message))

    async def test_phone_notification_is_shown_unless_a_reminder_waits(self):
        await self.desk.controller.show_screen("CLOCK")
        await self.desk.show_notification({"app": "WhatsApp", "title": "Mum", "message": "Call me"})
        self.assertEqual(self.link.last("SCREEN")["mode"], "CLOCK")
        self.assertEqual(self.link.last("NOTIF"), {"cmd": "NOTIF", "app": "WhatsApp", "title": "Mum", "body": "Call me",
                                                   "color": "#FF9F43", "kind": "note"})
        await self.desk.show_reminder(self.items[0], {"title": "Gym", "body": ""})
        await self.desk.show_notification({"app": "WhatsApp", "title": "Mum", "message": "Again"})
        self.assertEqual(self.link.last("NOTIF")["title"], "Gym")

    async def test_phone_cards_clear_answer_and_go(self):
        await self.desk.show_notification({"id": "5", "app": "WhatsApp", "title": "Mum", "message": "Call me",
                                           "color": "#25D366", "actions": {"positive": False, "negative": True}})
        self.assertEqual((self.link.last("NOTIF")["color"], self.link.last("NOTIF")["kind"]), ("#25D366", "note"))
        self.assertEqual(self.link.last("ACTIONS"), {"cmd": "ACTIONS", "left": "Clear", "ok": "Close"})
        await self.desk.controller.on_button("LEFT")
        self.assertEqual(self.phone.actions, [("5", False)])
        self.assertEqual(self.link.last("ACTIONS"), {"cmd": "ACTIONS"})
        # A call: Decline and Answer, and it goes when the phone drops it.
        await self.desk.show_notification({"id": "6", "app": "Phone", "title": "Amma", "category": "incoming call",
                                           "message": "", "actions": {"positive": True, "negative": True}})
        self.assertEqual((self.link.last("NOTIF")["kind"], self.link.last("NOTIF")["body"]), ("call", "Calling"))
        self.assertEqual(self.link.last("ACTIONS"), {"cmd": "ACTIONS", "left": "Decline", "right": "Answer"})
        # A newer message takes over the call's card; the old one's removal leaves it be.
        await self.desk.show_notification({"id": "7", "app": "Messages", "title": "Ravi", "message": "Here"})
        self.desk.on_event({"type": "PHONE_NOTIFICATION_REMOVED", "id": "6"})
        await asyncio.sleep(0.05)
        self.assertEqual(self.desk.controller.card.tag, "phone:7")
        self.desk.on_event({"type": "PHONE_NOTIFICATION_REMOVED", "id": "7"})
        await asyncio.sleep(0.05)
        self.assertIsNone(self.desk.controller.card)

    async def test_phone_cards_close_by_themselves(self):
        from desk import desk as desk_module
        was = desk_module.NOTE_CARD_SECONDS
        desk_module.NOTE_CARD_SECONDS = 0.05
        try:
            await self.desk.show_notification({"id": "8", "app": "Mail", "title": "Bank", "message": "Statement"})
            self.assertIsNotNone(self.desk.controller.card)
            await asyncio.sleep(0.15)
            self.assertIsNone(self.desk.controller.card)
            self.assertEqual(self.link.last("ACTIONS"), {"cmd": "ACTIONS"})
        finally:
            desk_module.NOTE_CARD_SECONDS = was

    async def test_playing_with_no_title_names_the_app(self):
        await self.desk.show_media({"title": "", "artist": "", "app": "YouTube Music", "playing": True})
        self.assertEqual((self.link.last("SPOTIFY")["title"], self.link.last("SPOTIFY")["artist"]), ("YouTube Music", "Playing"))
        self.assertEqual(self.covers, [])  # not a song to look up
        await self.desk.show_media({"title": "", "artist": "", "app": "YouTube Music", "playing": False})
        self.assertEqual(self.link.last("SPOTIFY")["title"], "")

    async def test_music_shows_with_cover_and_buttons_control_it(self):
        media = {"title": "Clocks", "artist": "Coldplay", "playing": True}
        await self.desk.show_media(media)
        self.assertEqual(self.link.last("SPOTIFY")["title"], "Clocks")
        self.assertEqual(self.link.binary, [])  # firmware before 2.2 restarts on a cover
        await self.desk.show_media({**media, "playing": False})
        self.assertEqual(self.covers, [("Clocks", "Coldplay")])  # same song: no second lookup

        await self.desk.controller.on_button("OK")  # not on the music screen: nothing
        self.assertEqual(self.phone.commands, [])
        await self.desk.controller.show_screen("SPOTIFY")
        for button in ("LEFT", "OK", "RIGHT"):
            await self.desk.controller.on_button(button)
        self.assertEqual(self.phone.commands, ["previous", "toggle", "next"])

    async def test_song_info_and_lyrics_follow_the_song(self):
        import time
        self.phone.media = {"title": "Clocks", "artist": "Coldplay", "playing": True, "album": "A Rush of Blood to the Head",
                            "duration": 307.0, "app": "Spotify", "elapsed": 9.9, "rate": 1.0, "elapsedAt": time.time()}
        await self.desk.show_media(self.phone.media)
        for _ in range(200):
            await asyncio.sleep(0.01)
            if "LYRIC" in self.link.cmds():
                break
        info = self.link.last("SONG_INFO")
        self.assertEqual((info["title"], info["genre"], info["bpm"], info["lyrics"]), ("Clocks", "Alt rock", 131, True))
        self.assertEqual(self.link.last("LYRIC")["line"], "The lights go out and I can't be saved")

        # The phone seeks on: the line follows.
        self.phone.media = {**self.phone.media, "elapsed": 17.0, "elapsedAt": time.time()}
        await self.desk.follow_lyrics(("Clocks", "Coldplay"))
        self.assertEqual(self.link.last("LYRIC")["line"], "Tides that I tried to swim against")

        # A reconnecting clock gets the song and the line back; the song isn't looked up again.
        self.link.sent.clear()
        await self.desk.controller.redraw()
        self.assertIn("SONG_INFO", self.link.cmds())
        self.assertEqual(self.link.last("LYRIC")["line"], "Tides that I tried to swim against")
        self.assertEqual(self.lookups, [("Clocks", {"album": "A Rush of Blood to the Head", "duration": 307.0, "app": "Spotify"})])
        self.desk.track = None  # stops following

    async def test_no_lyrics_until_the_phone_says_where_it_is(self):
        self.phone.media = {"title": "Clocks", "artist": "Coldplay", "playing": True}
        await self.desk.show_media(self.phone.media)
        await asyncio.sleep(1.1)
        self.assertIn("SONG_INFO", self.link.cmds())
        self.assertNotIn("LYRIC", self.link.cmds())
        self.desk.track = None

    async def test_cover_goes_in_small_strips_to_new_firmware(self):
        self.link.fw = "2.2.0"
        await self.desk.show_media({"title": "Clocks", "artist": "Coldplay", "playing": True})
        self.assertEqual(len(self.link.binary), 17)
        self.assertTrue(all(len(b) <= 1204 and b[:2] == b"\xaa\xbd" for b in self.link.binary))
        self.assertEqual(sum(b[3] for b in self.link.binary), 100)

    async def test_reconnected_clock_gets_everything_back(self):
        await self.desk.refresh()
        await self.desk.update_weather()
        await self.desk.show_media({"title": "Clocks", "artist": "Coldplay", "playing": True})
        self.link.sent.clear()
        self.link.binary.clear()
        self.link.fw = "2.2.0"
        await self.desk.controller.redraw()
        for cmd in ("CLOCK", "SCREEN", "LIGHTS", "SHOW_TASKS", "ALARMS", "WEATHER", "SPOTIFY"):
            self.assertIn(cmd, self.link.cmds())
        for cmd in ("EYE_COLOR", "EMOTION", "ANIM"):
            self.assertNotIn(cmd, self.link.cmds())
        self.assertEqual(len(self.link.binary), 17)  # the cover, once, in strips

    async def test_firmware_1_gets_its_cards_on_the_face(self):
        self.link.fw = "1.6.0"
        await self.desk.controller.show_screen("CLOCK")
        await self.desk.show_notification({"app": "WhatsApp", "title": "Mum", "message": "Call me"})
        self.assertEqual(self.link.last("SCREEN")["mode"], "FACE")
        await self.desk.controller.on_button("DOWN")  # off the face, back into the loop
        self.assertEqual(self.link.last("SCREEN")["mode"], "CLOCK")

    async def test_alarms_for_the_next_day_go_to_the_clock_when_they_change(self):
        await self.desk.refresh()
        # w: the day it rings next (Wednesday); d: the days it repeats on (every day), so a
        # clock cut off for days keeps ringing it on the right ones.
        self.assertEqual(self.link.last("ALARMS"), {"cmd": "ALARMS", "list": [{"h": 7, "m": 0, "w": 2, "d": 127}], "snooze": 5})
        await self.desk.refresh()
        self.assertEqual(self.link.cmds().count("ALARMS"), 1)  # unchanged: not sent again
        self.clock = at(7, 0)
        await self.desk.ring()
        await self.desk.controller.on_button("RIGHT")  # snooze to 7:05
        await self.desk.refresh()
        # The snooze rings once; the alarm itself is still there for tomorrow on.
        self.assertEqual(self.link.last("ALARMS")["list"], [{"h": 7, "m": 5, "w": 2, "d": 0}, {"h": 7, "m": 0, "w": 3, "d": 127}])

    async def test_alarm_deleted_or_switched_off_while_ringing_goes_quiet_and_stays_off(self):
        await self.desk.refresh()
        self.clock = at(7, 0, 5)
        await self.desk.ring()
        self.assertIsNotNone(self.desk.alarms.ringing)
        self.items[1]["remindAt"] = None  # switched off in Sage
        await self.desk.refresh()
        self.assertIsNone(self.desk.alarms.ringing)
        self.assertIn({"cmd": "ALARM_OFF"}, self.link.sent)
        self.clock = at(7, 20)
        await self.desk.ring()
        self.assertIsNone(self.items[1]["remindAt"])  # not set again when its ring would have run out
        self.assertEqual(self.actions.calls, [])

    async def test_new_label_while_ringing_keeps_it_ringing(self):
        await self.desk.refresh()
        self.clock = at(7, 0, 5)
        await self.desk.ring()
        self.items[1]["title"] = "Up!"
        await self.desk.refresh()
        self.assertEqual(self.desk.alarms.ringing.title, "Up!")
        self.assertNotIn("ALARM_OFF", self.link.cmds())

    async def test_snooze_on_a_cut_off_clock_carries_over_after_the_pi_set_it_for_tomorrow(self):
        # The Pi was down from before 7:00 to 7:08; the clock rang at 7:00 and was snoozed at 7:06.
        self.clock = at(7, 8)
        await self.desk.refresh()
        self.assertEqual(self.items[1]["remindAt"], "2026-10-08T07:00")  # missed, so set for tomorrow
        await self.desk.offline_reports([{"a": "snooze", "h": 7, "m": 0, "ago": 120}])
        self.assertEqual(self.items[1]["remindAt"], "2026-10-07T07:11")
        self.assertEqual(self.items[1]["startAt"], "2026-10-08T07:00")
        # A snooze that ran out while the Pi was away changes nothing.
        self.items[1]["remindAt"] = "2026-10-08T07:00"
        await self.desk.refresh()
        await self.desk.offline_reports([{"a": "snooze", "h": 7, "m": 0, "ago": 900}])
        self.assertEqual(self.items[1]["remindAt"], "2026-10-08T07:00")

    async def test_clock_gets_the_weekday_and_utc_offset(self):
        await self.desk.controller.send_clock()
        clock = self.link.last("CLOCK")
        self.assertEqual((clock["wd"], clock["utc_off"]), (2, 330))

    async def test_alarm_stopped_on_a_cut_off_clock_is_not_rung_again(self):
        await self.desk.refresh()
        self.clock = at(7, 0, 5)
        await self.desk.ring()
        self.assertIsNotNone(self.desk.alarms.ringing)
        # The clock lost the Pi, rang it itself and was stopped; it says so on its way back.
        await self.desk.offline_reports([{"a": "stop", "h": 7, "m": 0, "ago": 20}])
        self.assertIsNone(self.desk.alarms.ringing)
        self.assertEqual(self.link.last("ALARM_OFF"), {"cmd": "ALARM_OFF"})
        self.assertTrue(self.items[1]["remindAt"].startswith("2026-10-08T07:00"))

    async def test_snooze_on_a_cut_off_clock_carries_over_when_the_pi_missed_the_alarm(self):
        await self.desk.refresh()
        self.clock = at(7, 3)
        # The Pi was down at 7:00; the clock rang and was snoozed at 7:01.
        await self.desk.offline_reports([{"a": "snooze", "h": 7, "m": 0, "ago": 120}])
        self.assertTrue(self.items[1]["remindAt"].startswith("2026-10-07T07:06"))
        await self.desk.ring()
        self.assertIsNone(self.desk.alarms.ringing)  # not rung a second time by the Pi

    async def test_reports_about_unknown_alarms_change_nothing(self):
        await self.desk.refresh()
        self.clock = at(9, 0)
        await self.desk.offline_reports([{"a": "stop", "h": 3, "m": 15, "ago": 10}, {"a": "dance"}, {"a": "timer_stop"}])
        self.assertEqual(self.actions.calls, [])

    async def test_finished_timer_stopped_on_a_cut_off_clock(self):
        self.desk.timer.state = "done"
        await self.desk.offline_reports([{"a": "timer_stop"}])
        self.assertEqual(self.desk.timer.state, "idle")

    async def test_system_screen_gets_vitals(self):
        await self.desk.controller.show_screen("SYSTEM")
        self.assertEqual(self.link.sent[-1]["cmd"], "SYSTEM_STATS")

    async def test_welcome_back_after_a_while_out(self):
        await self.desk.refresh()
        self.phone.last_seen = time.time() - 40 * 60
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(True)
        card = self.link.last("NOTIF")
        self.assertEqual(card["title"], "Welcome back to your room")
        self.assertEqual(card["body"], "Up next: 07:30 Gym, next alarm 07:00")

    async def test_no_welcome_after_a_short_trip_when_off_or_after_a_restart(self):
        self.phone.last_seen = time.time() - 6 * 60
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(True)
        await self.desk.phone_presence(True)   # Sage started with the phone already home
        self.desk.settings["welcome"]["enabled"] = False
        self.phone.last_seen = time.time() - 60 * 60
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(True)
        self.assertNotIn("NOTIF", self.link.cmds())

    async def test_away_gallery_starts_when_out_and_stops_at_home(self):
        self.desk.settings["gallery"]["sources"] = ["quotes"]
        await self.desk.phone_presence(False)
        self.assertTrue(self.desk.gallery.active)
        self.assertIn("MEMORY_META", self.link.cmds())
        await self.desk.phone_presence(True)
        self.assertFalse(self.desk.gallery.active)
        self.assertEqual(self.link.last("SCREEN")["mode"], self.desk.settings["homeScreen"])

    async def test_photo_frame_mode_shows_the_gallery_while_home(self):
        new = dict(self.desk.settings)
        new["gallery"] = {**new["gallery"], "mode": "always", "sources": ["quotes"]}
        await self.desk.apply_settings(new)
        self.assertTrue(self.desk.gallery.active)
        self.assertEqual(self.desk.state()["gallery"]["mode"], "always")
        await self.desk.phone_presence(True)       # being home doesn't stop it
        self.assertTrue(self.desk.gallery.active)
        # Back to Auto: home, so the clock comes back.
        await self.desk.apply_settings({**new, "gallery": {**new["gallery"], "mode": "away"}})
        self.assertFalse(self.desk.gallery.active)

    async def test_a_press_in_photo_frame_mode_peeks_at_the_clock(self):
        new = dict(self.desk.settings)
        new["gallery"] = {**new["gallery"], "mode": "always", "sources": ["quotes"]}
        await self.desk.apply_settings(new)
        self.link.sent.clear()
        await self.desk.controller.on_button("OK")
        self.assertEqual(self.link.last("SCREEN")["mode"], self.desk.controller.screen)
        self.assertTrue(self.desk.state()["gallery"]["peeking"])
        await self.desk.gallery_tick()             # held while peeking
        self.assertNotIn("MEMORY_META", self.link.cmds())
        self.desk.gallery_peek_until = 0
        await self.desk.gallery_tick()
        self.assertIn("MEMORY_META", self.link.cmds())

    async def test_gallery_interleaves_images_and_quotes(self):
        g = self.desk.gallery
        g.sources = ["quotes", "photos"]
        g.photos_dir = "/tmp/test_gallery_photos"
        import os, tempfile
        os.makedirs(g.photos_dir, exist_ok=True)
        for i in range(3):
            with open(os.path.join(g.photos_dir, f"img{i}.jpg"), "wb") as f:
                f.write(b"\xff")
        slides = g._build_slides()
        # With 3 photos and quotes: pattern should be photo, quote, photo, quote, photo, quote
        self.assertEqual(len(slides), 6)
        for i, s in enumerate(slides):
            if i % 2 == 0:
                self.assertEqual(s["type"], "photo", f"slide {i} should be a photo")
            else:
                self.assertEqual(s["type"], "quote", f"slide {i} should be a quote")
        import shutil
        shutil.rmtree(g.photos_dir, ignore_errors=True)

    async def test_gallery_only_quotes_when_no_images(self):
        g = self.desk.gallery
        g.sources = ["quotes"]
        slides = g._build_slides()
        self.assertTrue(all(s["type"] == "quote" for s in slides))
        self.assertGreater(len(slides), 0)

    async def test_gallery_memories_are_what_you_finished_lately(self):
        g = self.desk.gallery
        g.sources = ["memories"]
        self.desk.completed = lambda since: [
            {"id": "a", "title": "Book the tickets", "status": "done", "completedAt": "2026-10-06T10:00:00Z"},
            {"id": "b", "title": "Secret", "status": "done", "completedAt": "2026-10-06T10:00:00Z", "isHidden": True},
        ]
        slides = g._build_slides()
        self.assertEqual([(s["type"], s["title"], s["date"]) for s in slides],
                         [("memory", "Book the tickets", "2026-10-06")])

    async def test_gallery_shows_plain_notes_only(self):
        g = self.desk.gallery
        g.sources = ["notes"]
        notes = [{"title": "Plants", "content": "Water them on Sunday"},
                 {"title": "Report", "content": "<p>x</p>", "kind": "html"},
                 {"title": "Snippet", "content": "x = 1", "kind": "code"},
                 {"title": "Choice", "content": "", "kind": "map"},
                 {"title": "Locked", "content": "no", "locked": True},
                 {"title": "Private", "content": "no", "isPrivate": True},
                 {"title": "Hidden", "content": "no", "isHidden": True}]
        g.notes = lambda: notes
        self.assertEqual([s["title"] for s in g._build_slides()], ["Plants"])

    async def test_no_firmware_update_near_an_alarm_or_while_busy(self):
        await self.desk.refresh()
        self.assertEqual(self.desk.update_blocker(), "")            # 6:00, alarm at 7:00
        self.clock = at(6, 55)
        self.assertEqual(self.desk.update_blocker(), "an alarm is due soon")
        self.clock = at(8, 0)
        await self.desk.timer_do("start", 60)
        self.assertEqual(self.desk.update_blocker(), "a timer is running")
        self.assertIn("updates", self.desk.state())

    async def test_welcome_waits_for_a_reminder_card(self):
        await self.desk.show_reminder(self.items[0], {"title": "Gym", "body": ""})
        self.phone.last_seen = time.time() - 60 * 60
        await self.desk.phone_presence(False)
        await self.desk.phone_presence(True)
        self.assertEqual(self.link.last("NOTIF")["title"], "Gym")


if __name__ == "__main__":
    unittest.main()
