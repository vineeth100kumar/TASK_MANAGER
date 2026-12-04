"""Every phone notification is kept in the database.

    cd raspberry_pi && python -m unittest discover -s tests
"""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import notification_log  # noqa: E402
import phone_link  # noqa: E402


class NotificationLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        os.environ["SAGE_DB_PATH"] = str(Path(self.dir.name) / "t.db")

    def tearDown(self):
        os.environ.pop("SAGE_DB_PATH", None)
        self.dir.cleanup()

    def test_add_notification_saves_a_row_with_everything(self):
        link = phone_link.PhoneLink.__new__(phone_link.PhoneLink)
        link.notifications = phone_link.deque(maxlen=20)
        link.say = lambda *a, **k: None

        async def emit(_e):
            pass
        link._emit = emit
        asyncio.run(link.add_notification({"uid": 7, "appId": "net.whatsapp.WhatsApp", "title": "Ravi",
                                           "message": "On my way", "category": "social", "important": True,
                                           "positive": True}))
        rows = notification_log.recent()
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["uid"], r["app_id"], r["title"], r["message"], r["category"]),
                         ("7", "net.whatsapp.WhatsApp", "Ravi", "On my way", "social"))
        self.assertEqual((r["important"], r["pre_existing"], r["can_act_positive"]), (1, 0, 1))
        self.assertGreater(r["at_ms"], 0)

    def test_two_notifications_two_rows_newest_first(self):
        notification_log.record({"id": "1", "title": "a", "at": 1000})
        notification_log.record({"id": "2", "title": "b", "at": 2000})
        self.assertEqual([r["title"] for r in notification_log.recent()], ["b", "a"])
