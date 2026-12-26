"""Tests for phone_link.py: decoding Apple's ANCS and AMS packets, and the
notification, presence and media state the web app shows.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import phone_link  # noqa: E402


def attrs_packet(uid, app, title, message):
    out = bytes([0]) + struct.pack("<I", uid)
    for attr, text in ((0, app), (1, title), (3, message)):
        raw = text.encode()
        out += bytes([attr]) + struct.pack("<H", len(raw)) + raw
    return out


class Decoding(unittest.TestCase):
    def test_notification_source(self):
        note = phone_link.parse_notification_source(bytes([0, 0, 4, 1]) + struct.pack("<I", 77))
        self.assertEqual(note, {"event": "added", "silent": False, "important": False, "preExisting": False,
                                "positive": False, "negative": False, "category": "social", "uid": 77})
        call = phone_link.parse_notification_source(bytes([0, 2 | 8 | 16, 1, 1]) + struct.pack("<I", 78))
        self.assertEqual((call["category"], call["important"], call["positive"], call["negative"]), ("incoming call", True, True, True))
        self.assertTrue(phone_link.parse_notification_source(bytes([2, 4, 0, 0, 1, 0, 0, 0]))["preExisting"])
        self.assertIsNone(phone_link.parse_notification_source(b"\x00\x01"))

    def test_attributes_whole_and_split(self):
        packet = attrs_packet(9, "com.apple.MobileSMS", "Asha", "Dinner at 8? 🍜")
        self.assertEqual(phone_link.parse_attributes(packet), {"uid": 9, "appId": "com.apple.MobileSMS", "title": "Asha", "message": "Dinner at 8? 🍜"})
        self.assertIsNone(phone_link.parse_attributes(packet[:20]))

    def test_entity_update(self):
        self.assertEqual(phone_link.parse_entity_update(bytes([2, 2, 0]) + b"Yellow"), (2, 2, "Yellow"))

    def test_app_color(self):
        self.assertEqual(phone_link.app_color("net.whatsapp.WhatsApp"), "#25D366")
        made_up = phone_link.app_color("com.example.thing")
        self.assertIn(made_up, phone_link.APP_PALETTE)
        self.assertEqual(phone_link.app_color("com.example.thing"), made_up)   # always the same
        self.assertEqual(phone_link.app_color("", "email"), "#0A84FF")

    def test_app_label(self):
        self.assertEqual(phone_link.app_label("com.apple.MobileSMS"), "Messages")
        self.assertEqual(phone_link.app_label("com.example.slack"), "Slack")


class State(unittest.TestCase):
    def setUp(self):
        self.link = phone_link.PhoneLink()
        self.sent = []

        async def broadcast(event):
            self.sent.append(event)
        self.link.broadcast = broadcast

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_data_source_reply_becomes_a_notification(self):
        async def go():
            self.link._pending[5] = {"category": "social", "uid": 5}
            packet = attrs_packet(5, "net.whatsapp.WhatsApp", "Ravi", "On my way")
            await self.link._on_value(phone_link.ANCS_DATA_SOURCE, packet[:12])
            await self.link._on_value(phone_link.ANCS_DATA_SOURCE, packet[12:])
        self.run_async(go())
        self.assertEqual(self.sent[-1]["type"], "PHONE_NOTIFICATION")
        note = self.sent[-1]["notification"]
        self.assertEqual((note["id"], note["app"], note["title"], note["message"]), ("5", "WhatsApp", "Ravi", "On my way"))

    def test_actions_go_to_the_phone(self):
        written = []

        class ControlPoint:
            async def call_write_value(self, value, options):
                written.append(bytes(value))

        async def go():
            self.link._pending[7] = {"category": "incoming call", "uid": 7, "positive": True, "negative": True}
            await self.link._on_value(phone_link.ANCS_DATA_SOURCE, attrs_packet(7, "com.apple.mobilephone", "Amma", "Incoming call"))
            note = self.sent[-1]["notification"]
            self.assertEqual((note["color"], note["actions"]), ("#34C759", {"positive": True, "negative": True}))
            self.assertFalse(await self.link.perform_action("7", True))       # no link yet
            self.link._chars[phone_link.ANCS_CONTROL_POINT] = ControlPoint()
            self.assertTrue(await self.link.perform_action("7", False))
            self.assertFalse(await self.link.perform_action("99", True))      # not one of the phone's
            await self.link.add_notification({"title": "Test", "uid": "local-1"})
            self.assertFalse(await self.link.perform_action("local-1", False))
        self.run_async(go())
        self.assertEqual(written, [bytes([2, 7, 0, 0, 0, 1])])

    def test_keeps_newest_twenty_and_removes(self):
        async def go():
            for i in range(25):
                await self.link.add_notification({"uid": i + 1, "title": f"n{i}"})
            await self.link.remove_notification("25")
        self.run_async(go())
        shown = self.link.snapshot()["notifications"]
        self.assertEqual(len(shown), 19)
        self.assertEqual(shown[0]["title"], "n23")
        self.assertEqual(self.sent[-1], {"type": "PHONE_NOTIFICATION_REMOVED", "id": "25"})

    def test_an_old_one_only_the_clock_wants_is_not_kept(self):
        with mock.patch.object(self.link, "_save_to_log") as save:
            entry = self.run_async(self.link.add_notification({"uid": 5, "title": "Priya", "preExisting": True}, keep=False))
        save.assert_not_called()
        self.assertEqual(entry["title"], "Priya")
        self.assertEqual((self.sent, self.link.snapshot()["notifications"]), ([], []))

    def test_allowlist(self):
        with mock.patch.object(phone_link, "ALLOWED_APPS", {"com.apple.MobileSMS"}):
            self.run_async(self.link.add_notification({"uid": 1, "appId": "com.foo.game", "title": "Play!"}))
        self.assertEqual(self.sent, [])

    def test_presence_waits_before_away(self):
        async def go():
          with mock.patch.object(phone_link, "away_after", lambda: phone_link.AWAY_AFTER):
              with mock.patch.object(phone_link.time, "time", return_value=1000):
                  await self.link.set_presence(True, "iPhone")
              with mock.patch.object(phone_link.time, "time", return_value=1100):
                  await self.link.set_presence(False)
              self.assertTrue(self.link.home)
              with mock.patch.object(phone_link.time, "time", return_value=1000 + phone_link.AWAY_AFTER + 1):
                  await self.link.set_presence(False)
        self.run_async(go())
        self.assertFalse(self.link.home)
        self.assertEqual(self.sent[-1]["type"], "PHONE_STATUS")
        self.assertFalse(self.sent[-1]["home"])

    def test_instant_away_when_grace_is_zero(self):
        async def go():
            with mock.patch.object(phone_link, "away_after", lambda: 0):
                with mock.patch.object(phone_link.time, "time", return_value=1000):
                    await self.link.set_presence(True, "iPhone")
                with mock.patch.object(phone_link.time, "time", return_value=1001):
                    await self.link.set_presence(False)
        self.run_async(go())
        self.assertFalse(self.link.home)

    def test_media_updates(self):
        async def go():
            await self.link._on_value(phone_link.AMS_ENTITY_UPDATE, bytes([2, 2, 0]) + b"Yellow")
            await self.link._on_value(phone_link.AMS_ENTITY_UPDATE, bytes([2, 0, 0]) + b"Coldplay")
            await self.link._on_value(phone_link.AMS_ENTITY_UPDATE, bytes([0, 1, 0]) + b"1,1.0,12.5")
        self.run_async(go())
        media = self.sent[-1]["media"]
        self.assertEqual((media["title"], media["artist"], media["playing"]), ("Yellow", "Coldplay", True))
        self.assertEqual((media["elapsed"], media["rate"]), (12.5, 1.0))  # where the song is, for the lyrics


if __name__ == "__main__":
    unittest.main()


class V:
    def __init__(self, value):
        self.value = value


class FakeChar:
    def __init__(self, fail_notify=None, fail_write=None, values=None):
        self.fail_notify, self.fail_write = fail_notify, fail_write
        self.notified, self.stopped, self.writes = 0, 0, []
        self.values = values or {}  # AMS Entity Attribute: (entity, attr) -> value

    async def call_read_value(self, options):
        return self.values.get(tuple(self.writes[-1]), b"")

    async def call_stop_notify(self):
        self.stopped += 1

    async def call_start_notify(self):
        self.notified += 1
        if self.fail_notify:
            raise Exception(self.fail_notify)

    async def call_write_value(self, value, options):
        self.writes.append(value)
        if self.fail_write:
            raise Exception(self.fail_write)


class FakeProps:
    def __init__(self):
        self.handlers = []

    def on_properties_changed(self, handler):
        self.handlers.append(handler)

    def off_properties_changed(self, handler):
        self.handlers.remove(handler)


class FakeObj:
    def __init__(self, char, props):
        self.char, self.props = char, props

    def get_interface(self, name):
        return self.char if name.endswith("GattCharacteristic1") else self.props


class Subscribing(unittest.TestCase):
    """After Sage restarts, BlueZ can still be starting the last run's notify
    ("In Progress") and the phone can refuse a step (ATT 0x0e). Neither may stop
    the rest, or the clock stops getting songs."""

    def test_refused_steps_dont_stop_now_playing(self):
        dev = "/org/bluez/hci0/dev_X"
        chars = {
            phone_link.ANCS_DATA_SOURCE: FakeChar(fail_notify="Operation failed with ATT error: 0x0e"),
            phone_link.ANCS_NOTIFICATION_SOURCE: FakeChar(fail_notify="In Progress"),
            phone_link.AMS_ENTITY_UPDATE: FakeChar(),
        }
        objects, props = {}, {}
        for i, uuid in enumerate(chars):
            path = f"{dev}/service1/char{i}"
            objects[path] = {"org.bluez.GattCharacteristic1": {"UUID": V(uuid), "Notifying": V(False)}}
            props[path] = FakeProps()
        link = phone_link.PhoneLink()

        async def char(path):
            uuid = objects[path]["org.bluez.GattCharacteristic1"]["UUID"].value
            return FakeObj(chars[uuid], props[path])
        link._char = char

        asyncio.run(link._subscribe(objects, dev))
        self.assertEqual(len(chars[phone_link.AMS_ENTITY_UPDATE].writes), 2)  # player and track asked for
        asyncio.run(link._subscribe(objects, dev))  # a retry adds no second watcher
        self.assertTrue(all(len(p.handlers) == 1 for p in props.values()))
        link._unwatch()
        self.assertTrue(all(not p.handlers for p in props.values()))

        # The phone wasn't ready for the now-playing request: ask again next tick.
        ams = chars[phone_link.AMS_ENTITY_UPDATE]
        ams.fail_write = "Not connected"
        asyncio.run(link._subscribe(objects, dev))
        self.assertEqual(link._chars, {})
        ams.fail_write = None
        asyncio.run(link._subscribe(objects, dev))
        self.assertIn(phone_link.AMS_ENTITY_UPDATE, link._chars)

    def test_invalid_state_restarts_the_songs_notify(self):
        """BlueZ said Notifying=yes but the phone answered AMS 0xA0 (not
        listening): stop and start the notify so BlueZ tells the phone again."""
        dev = "/org/bluez/hci0/dev_X"
        path = f"{dev}/service1/char0"
        ams = FakeChar(fail_write="Operation failed with ATT error: 0xa0")
        objects = {path: {"org.bluez.GattCharacteristic1": {"UUID": V(phone_link.AMS_ENTITY_UPDATE), "Notifying": V(True)}}}
        link = phone_link.PhoneLink()
        props = FakeProps()

        async def char(_path):
            return FakeObj(ams, props)
        link._char = char
        with mock.patch.object(phone_link, "AMS_SETTLE", 0):
            asyncio.run(link._subscribe(objects, dev))
            self.assertEqual((ams.stopped, ams.notified), (0, 0))  # BlueZ said it was on
            self.assertTrue(link._ams_not_listening)
            ams.fail_write = None
            asyncio.run(link._subscribe(objects, dev))
        self.assertEqual((ams.stopped, ams.notified), (1, 1))
        self.assertFalse(link._ams_not_listening)
        self.assertEqual(link.link["nowPlaying"], "asked")


class Resubscribing(unittest.TestCase):
    """The phone's BLE link can drop and come back between two ticks. BlueZ
    then stops notifying and the phone forgets the song request, so the Pi
    has to subscribe again or now playing freezes while the phone looks
    connected."""

    def test_quiet_entity_update_means_subscribe_again(self):
        dev = "/org/bluez/hci0/dev_X"
        path = f"{dev}/service1/char0"
        link = phone_link.PhoneLink()
        link._chars = {phone_link.AMS_ENTITY_UPDATE: FakeChar()}

        def objects(notifying):
            return {path: {"org.bluez.GattCharacteristic1": {"UUID": V(phone_link.AMS_ENTITY_UPDATE), "Notifying": V(notifying)}}}

        with mock.patch.object(phone_link.time, "time", return_value=1000):
            link._subscribed_at = 990  # just subscribed: BlueZ may not have set the flag yet
            self.assertEqual(link._stale_reason(objects(False), dev), "")
            link._subscribed_at = 900
            self.assertEqual(link._stale_reason(objects(True), dev), "")
            self.assertIn("no longer notifying", link._stale_reason(objects(False), dev))
            self.assertIn("gone", link._stale_reason({}, dev))


class MissingTitle(unittest.TestCase):
    """The Pi subscribed mid-song (a restart, a BLE drop): the phone sent the
    player ("playing", the app) but not the track, and the clock said
    "Nothing playing". The Pi reads the song itself."""

    def setUp(self):
        self.link = phone_link.PhoneLink()
        self.sent = []

        async def broadcast(event):
            self.sent.append(event)
        self.link.broadcast = broadcast
        self.ams = FakeChar()
        self.attr = FakeChar(values={(2, 2): b"Clocks", (2, 0): b"Coldplay", (2, 1): b"A Rush of Blood", (2, 3): b"307.5"})
        self.link._chars = {phone_link.AMS_ENTITY_UPDATE: self.ams, phone_link.AMS_ENTITY_ATTRIBUTE: self.attr}

    def check_at(self, t):
        with mock.patch.object(phone_link.time, "time", return_value=t):
            asyncio.run(self.link._check_title())

    def test_reads_the_song_when_playing_with_no_title(self):
        asyncio.run(self.link._on_value(phone_link.AMS_ENTITY_UPDATE, bytes([0, 0, 0]) + b"YouTube Music"))
        asyncio.run(self.link._on_value(phone_link.AMS_ENTITY_UPDATE, bytes([0, 1, 0]) + b"1,1.0,40"))
        self.check_at(1000)
        self.assertEqual(self.attr.writes, [])  # gives the phone a moment first
        self.check_at(1004)
        media = self.sent[-1]["media"]
        self.assertEqual((media["title"], media["artist"], media["duration"]), ("Clocks", "Coldplay", 307.5))
        self.assertEqual(self.link.link["nowPlaying"], "asked")
        self.check_at(1010)  # has a title now: nothing more to ask
        self.assertEqual(len(self.attr.writes), 4)

    def test_no_title_back_asks_again_later(self):
        self.attr.values = {}
        self.link.media["playing"] = True
        self.check_at(1000)
        self.check_at(1004)
        self.assertEqual(self.ams.writes, [bytes([2, 0, 1, 2, 3])])  # asked for the track again
        self.check_at(1010)
        self.assertEqual(len(self.ams.writes), 1)  # waits before the next try
        self.check_at(1020)
        self.assertEqual(len(self.ams.writes), 2)
        self.link.media["playing"] = False
        self.check_at(1100)
        self.assertEqual(self.link._title_tries, 0)


class Logging(unittest.TestCase):
    def test_lines_say_what_failed_and_repeat_once_a_minute(self):
        link = phone_link.PhoneLink()
        self.assertIn("BLE", phone_link.hint_for("Not connected"))
        with self.assertLogs("phone_link", "WARNING") as logs, mock.patch.object(phone_link.time, "time", return_value=1000):
            for _ in range(5):
                link.say("x", "same thing")
        self.assertEqual(len(logs.output), 1)
        with self.assertLogs("phone_link", "WARNING") as logs, mock.patch.object(phone_link.time, "time", return_value=1061):
            link.say("x", "same thing")
        self.assertIn("repeated 5 times", logs.output[0])


class OpeningBle(unittest.TestCase):
    def test_asks_bluez_for_le_and_waits_between_tries(self):
        calls = []

        class Dev:
            async def set_preferred_bearer(self, value):
                calls.append(("bearer", value))

            async def call_connect(self):
                calls.append("connect")

        link = phone_link.PhoneLink()

        class Obj:
            def get_interface(self, name):
                return Dev()

        async def char(path):
            return Obj()
        link._char = char
        with self.assertLogs("phone_link", "WARNING") as logs:
            asyncio.run(link._open_ble("/dev", "VK's spot", "60:0F"))
            asyncio.run(link._open_ble("/dev", "VK's spot", "60:0F"))  # within 30 s: not again
        self.assertEqual(calls, [("bearer", "le"), "connect"])
        self.assertIn("over BLE (PreferredBearer=le)", logs.output[0])


class Advertising(unittest.TestCase):
    def test_advertisement_fits_in_31_bytes(self):
        fields = phone_link.PhoneLink.advert_fields("Sage Companion")
        size = 3 + (2 + 16 * len(fields["SolicitUUIDs"])) + (2 + len(fields["LocalName"]))
        self.assertLessEqual(size, 31)
        self.assertEqual(fields["LocalName"], "Sage")
        self.assertEqual(phone_link.PhoneLink.advert_fields("Lumo")["LocalName"], "Lumo")


class AncsWriteBurst(unittest.TestCase):
    """A burst of notifications must never overlap Control Point writes (BlueZ
    answers "In Progress"), must go calls, then people, then the rest, and a
    failed write must not raise."""

    def _link(self, write, reply=True):
        link = phone_link.PhoneLink.__new__(phone_link.PhoneLink)
        link._detail_queue = None
        link._detail_worker = None
        link._detail_seq = 0
        link._detail_waiting = {}
        link._pending = {}
        link.say = lambda *a, **k: None
        link._chars = {phone_link.ANCS_CONTROL_POINT: mock.Mock(call_write_value=write)}

        async def answered(req, opts):
            await write(req, opts)
            if reply:
                link._detail_waiting[struct.unpack("<I", req[1:5])[0]].set()
        link._chars[phone_link.ANCS_CONTROL_POINT].call_write_value = answered
        return link

    def _burst(self, link, notes):
        async def run():
            for n in notes:
                link._pending[n["uid"]] = n
                link._queue_details(n)
            await link._detail_worker
        with mock.patch.object(phone_link, "DETAIL_GAP", 0), mock.patch.object(phone_link, "DETAIL_WAIT", 0.05):
            asyncio.run(run())

    def test_one_at_a_time_in_priority_order(self):
        busy = {"now": 0, "max": 0}
        order = []

        async def write(req, _opts):
            busy["now"] += 1
            busy["max"] = max(busy["max"], busy["now"])
            order.append(struct.unpack("<I", req[1:5])[0])
            await asyncio.sleep(0.001)
            busy["now"] -= 1

        notes = [{"uid": i, "category": "other"} for i in range(1, 51)]
        notes += [{"uid": 100 + i, "category": "social"} for i in range(5)]
        notes += [{"uid": 200, "category": "incoming call"}, {"uid": 201, "category": "other", "preExisting": True}]
        self._burst(self._link(write), notes)
        self.assertEqual(busy["max"], 1)
        self.assertEqual(len(order), 57)
        self.assertEqual(order[0], 200)
        self.assertEqual(order[1:6], [100, 101, 102, 103, 104])
        self.assertEqual(order[-1], 201)   # old ones come after the live ones of their tier

    def test_in_progress_is_retried_once_then_dropped(self):
        calls = []

        async def write(_req, _opts):
            calls.append(1)
            raise Exception("In Progress")

        link = self._link(write)
        self._burst(link, [{"uid": 5, "category": "social"}])
        self.assertEqual(len(calls), 2)
        self.assertNotIn(5, link._pending)

    def test_phone_that_never_answers_does_not_stall_the_rest(self):
        order = []

        async def write(req, _opts):
            order.append(struct.unpack("<I", req[1:5])[0])

        self._burst(self._link(write, reply=False), [{"uid": i, "category": "other"} for i in range(1, 4)])
        self.assertEqual(order, [1, 2, 3])
