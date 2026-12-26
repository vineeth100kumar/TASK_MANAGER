"""Replay tests: the phone repeats its uncleared notifications on every reconnect; only new ones count.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import notification_seen  # noqa: E402
import phone_link  # noqa: E402

def attrs_packet(uid, app, title, message):
    out = bytes([0]) + struct.pack("<I", uid)
    for attr, text in ((0, app), (1, title), (3, message)):
        raw = text.encode()
        out += bytes([attr]) + struct.pack("<H", len(raw)) + raw
    return out


WA = "net.whatsapp.WhatsApp"


class Replay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"SAGE_DB_PATH": str(Path(tmp.name) / "sage.db")})
        patch.start()
        self.addCleanup(patch.stop)
        self.t = 1000.0

    def link(self):
        link = phone_link.PhoneLink()
        self.sent, self.heard = [], []

        async def broadcast(event):
            self.sent.append(event)
        link.broadcast = broadcast
        link._subscribed_at = self.t     # the phone link was just set up
        return link

    def deliver(self, link, uid, who, text, app=WA, pre=False, category="social"):
        async def go():
            link._pending[uid] = {"uid": uid, "category": category, "preExisting": pre}
            with mock.patch.object(phone_link, "on_phone_notification", lambda e: self.heard.append(e)):
                await link._on_value(phone_link.ANCS_DATA_SOURCE, attrs_packet(uid, app, who, text))
        asyncio.run(go())

    def cards(self):
        return [e["notification"]["title"] for e in self.sent if e["type"] == "PHONE_NOTIFICATION"]

    def reconnect(self, link, gap=600):
        self.t += gap
        link._subscribed_at = self.t
        self.sent.clear()
        self.heard.clear()

    def test_unflagged_resend_after_reconnect_is_old(self):
        link = self.link()
        with mock.patch("time.time", lambda: self.t):
            self.deliver(link, 1, "Ravi", "On my way")
            self.assertEqual(self.cards(), ["Ravi"])
            self.reconnect(link)
            self.t += 5
            self.deliver(link, 7, "Ravi", "On my way")      # new uid, no pre-existing flag
        self.assertEqual(self.cards(), [])
        self.assertTrue(self.heard[-1]["preExisting"])

    def test_flagged_resend_makes_no_card_but_is_kept(self):
        link = self.link()
        with mock.patch("time.time", lambda: self.t), mock.patch.object(phone_link, "keep_existing", lambda: True):
            self.deliver(link, 3, "Asha", "Dinner?", pre=True)
        self.assertEqual(self.cards(), [])
        self.assertEqual([n["title"] for n in link.notifications], ["Asha"])

    def test_new_message_after_reconnect_is_new(self):
        link = self.link()
        with mock.patch("time.time", lambda: self.t):
            self.deliver(link, 1, "Ravi", "On my way")
            self.reconnect(link)
            self.t += 5
            self.deliver(link, 7, "Ravi", "On my way")
            self.deliver(link, 8, "Ravi", "Where are you?")
        self.assertEqual(self.cards(), ["Ravi"])
        self.assertFalse(self.heard[-1]["preExisting"])

    def test_same_words_within_one_link_are_new(self):
        link = self.link()
        with mock.patch("time.time", lambda: self.t):
            self.deliver(link, 1, "Ravi", "ok")
            self.t += 30
            self.deliver(link, 2, "Ravi", "ok")
        self.assertEqual(self.cards(), ["Ravi", "Ravi"])

    def test_same_words_long_after_reconnect_are_new(self):
        link = self.link()
        with mock.patch("time.time", lambda: self.t):
            self.deliver(link, 1, "Ravi", "ok")
            self.reconnect(link)
            self.t += notification_seen.RESEND_WINDOW_S + 60
            self.deliver(link, 2, "Ravi", "ok")
        self.assertEqual(self.cards(), ["Ravi"])

    def test_remembered_across_a_restart(self):
        with mock.patch("time.time", lambda: self.t):
            self.deliver(self.link(), 1, "Ravi", "On my way")
            self.t += 900
            fresh = self.link()          # Sage restarted: a new object, same file
            self.t += 5
            self.deliver(fresh, 4, "Ravi", "On my way")
        self.assertEqual(self.cards(), [])    # self.sent was reset by the second link()
        self.assertTrue(self.heard[-1]["preExisting"])

    def test_a_ringing_call_is_never_a_resend(self):
        link = self.link()
        with mock.patch("time.time", lambda: self.t):
            self.deliver(link, 1, "Amma", "Incoming call", app="com.apple.mobilephone", category="incoming call")
            self.reconnect(link)
            self.t += 5
            self.deliver(link, 2, "Amma", "Incoming call", app="com.apple.mobilephone", category="incoming call")
        self.assertEqual(self.cards(), ["Amma"])

    def test_old_fingerprints_expire(self):
        seen = notification_seen.Seen()
        item = {"appId": WA, "title": "Ravi", "message": "hi"}
        seen.is_resend(item, 0, now=1000.0)
        later = 1000.0 + notification_seen.KEEP_S + 10
        seen.is_resend({"appId": WA, "title": "Other", "message": "x"}, 0, now=later)
        self.assertFalse(seen.is_resend(item, later - 1, now=later))


if __name__ == "__main__":
    unittest.main()
