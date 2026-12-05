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
        self.old_db = os.environ.get("SAGE_DB_PATH")
        os.environ["SAGE_DB_PATH"] = str(Path(self.dir.name) / "t.db")

    def tearDown(self):
        if self.old_db is None:
            os.environ.pop("SAGE_DB_PATH", None)
        else:
            os.environ["SAGE_DB_PATH"] = self.old_db
        self.dir.cleanup()

    def test_add_notification_saves_a_row_with_everything(self):
        link = phone_link.PhoneLink.__new__(phone_link.PhoneLink)
        link.notifications = phone_link.deque(maxlen=20)
        link.say = lambda *a, **k: None
        link._log_buffer = []
        link._log_flushing = False

        async def emit(_e):
            pass
        link._emit = emit

        async def go():
            await link.add_notification({"uid": 7, "appId": "net.whatsapp.WhatsApp", "title": "Ravi",
                                         "message": "On my way", "category": "social", "important": True,
                                         "positive": True})
            await asyncio.sleep(0.3)   # the batch is written in the background
        asyncio.run(go())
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

    def test_a_burst_of_200_is_saved_in_few_batches_without_blocking(self):
        link = phone_link.PhoneLink.__new__(phone_link.PhoneLink)
        link.notifications = phone_link.deque(maxlen=20)
        link.say = lambda *a, **k: None
        link._log_buffer = []
        link._log_flushing = False
        batches = []
        real = notification_log.record_many
        notification_log.record_many = lambda items: (batches.append(len(items)), real(items))

        async def emit(_e):
            pass
        link._emit = emit

        async def go():
            await asyncio.gather(*(link.add_notification({"uid": i, "title": str(i)}) for i in range(200)))
            await asyncio.sleep(0.5)
        try:
            asyncio.run(go())
        finally:
            notification_log.record_many = real
        self.assertEqual(len(notification_log.recent(500)), 200)
        self.assertLessEqual(len(batches), 3)

    def test_connector_reads_only_the_log_and_filters(self):
        notification_log.record_many([
            {"id": "1", "app": "WhatsApp", "appId": "net.whatsapp.WhatsApp", "title": "Ravi", "message": "hi", "category": "social", "at": 1000, "important": True},
            {"id": "2", "app": "Gmail", "appId": "com.google.Gmail", "title": "Bank", "message": "otp", "category": "email", "at": 2000},
            {"id": "3", "app": "Gmail", "appId": "com.google.Gmail", "title": "News", "message": "sale", "category": "email", "at": 3000},
        ])
        got = notification_log.read()
        self.assertEqual((got["total"], [e["id"] for e in got["entries"]] if False else got["returned"]), (3, 3))
        self.assertEqual(got["byApp"][0], {"app_id": "com.google.Gmail", "n": 2})
        self.assertNotIn("raw", got["entries"][0])
        self.assertIn("raw", notification_log.read(raw=True)["entries"][0])
        self.assertEqual(notification_log.read(app="whatsapp")["total"], 1)
        self.assertEqual(notification_log.read(q="otp")["entries"][0]["title"], "Bank")
        self.assertEqual(notification_log.read(since_ms=2500)["total"], 1)
