"""brain_tidy.py: the rushed-title rule, its guard, apply, the save hooks and untidy.

    cd raspberry_pi && python -m unittest tests.test_brain_tidy
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))

import brain  # noqa: E402
import brain_guard  # noqa: E402
import brain_tidy  # noqa: E402
import item_actions  # noqa: E402


class Rule(unittest.TestCase):
    def test_rushed(self):
        for t in ("call mom", "buy milk", "mtng w sam", "Grcy run", "Call Sam tmrw", "Pay rent pls", "msg Priya"):
            self.assertTrue(brain_tidy.looks_rushed(t), t)

    def test_not_rushed(self):
        for t in ("Call the dentist", "", "   ", "buy milk eggs bread and butter now", "1234", "Plan Q3 budget review meeting today", "Gym", "Try Yoga", "Why Fly"):
            self.assertFalse(brain_tidy.looks_rushed(t), t)


class Guard(unittest.TestCase):
    def ok(self, old, new):
        return brain_guard.check(brain.JOBS["tidy"], {"title": old}, json.dumps({"title": new}))[0]

    def test_good(self):
        self.assertTrue(self.ok("mtng w Sam 3pm", "Meeting with Sam 3pm"))

    def test_rejects(self):
        self.assertFalse(self.ok("mtng w Sam 3pm", "Meeting with 3pm"))      # dropped name
        self.assertFalse(self.ok("mtng w Sam 3pm", "Meeting with Sam"))      # dropped number
        self.assertFalse(self.ok("mtng w Sam 3pm", "Meeting with Sam 3pm 5"))  # invented digits
        self.assertFalse(self.ok("buy milk", "buy milk"))                    # unchanged
        self.assertFalse(self.ok("buy milk", "x" * 81))
        self.assertFalse(self.ok("buy milk", "Zzz qqq www"))                 # unrelated


class Db(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.db = str(d / "t.db")
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE entities (table_name TEXT, entity_id TEXT, revision INT, payload TEXT, deleted INT, server_revision INT)")
        c.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
        c.execute("INSERT INTO metadata VALUES ('serverRevision','1')")
        c.execute("CREATE TABLE sync_operations (operation_id TEXT, client_id TEXT, entity_type TEXT, entity_id TEXT, operation TEXT)")
        c.commit()
        c.close()
        for p in (mock.patch.object(item_actions, "DB_PATH", self.db), mock.patch.dict(os.environ, {"SAGE_BRAIN": "1"})):
            p.start()
            self.addCleanup(p.stop)

    def put(self, item):
        c = sqlite3.connect(self.db)
        c.execute("INSERT INTO entities VALUES ('workItems', ?, 1, ?, 0, 1)", (item["id"], json.dumps(item)))
        c.commit()
        c.close()

    def get(self, i="a"):
        c = sqlite3.connect(self.db)
        try:
            return json.loads(c.execute("SELECT payload FROM entities WHERE entity_id=?", (i,)).fetchone()[0])
        finally:
            c.close()

    def test_apply_then_untidy(self):
        self.put({"id": "a", "title": "mtng w Sam", "priority": "high", "dueDate": "2026-01-02", "version": 1})
        brain_tidy.apply({"id": "a", "title": "mtng w Sam"}, {"title": "Meeting with Sam"})
        it = self.get()
        self.assertEqual((it["title"], it["titleOriginal"]), ("Meeting with Sam", "mtng w Sam"))
        self.assertEqual((it["priority"], it["dueDate"], it["version"]), ("high", "2026-01-02", 2))
        item_actions.update_item("a", brain_tidy.untidy, "web", "untidy")
        it = self.get()
        self.assertEqual(it["title"], "mtng w Sam")
        self.assertNotIn("titleOriginal", it)

    def test_apply_skips_when_edited(self):
        self.put({"id": "a", "title": "Call Sam today", "version": 1})
        brain_tidy.apply({"id": "a", "title": "mtng w Sam"}, {"title": "Meeting with Sam"})
        it = self.get()
        self.assertEqual(it["title"], "Call Sam today")
        self.assertNotIn("titleOriginal", it)
        self.assertEqual(it["version"], 1)

    def test_apply_skips_hidden(self):
        self.put({"id": "a", "title": "mtng w Sam", "isHidden": True})
        brain_tidy.apply({"id": "a", "title": "mtng w Sam"}, {"title": "Meeting with Sam"})
        self.assertEqual(self.get()["title"], "mtng w Sam")

    def test_hooks(self):
        item = {"id": "a", "title": "mtng w sam"}
        with mock.patch.object(brain, "submit") as sub:
            self.assertTrue(brain_tidy.maybe_submit(item))
            sub.assert_called_once_with(brain.JOBS["tidy"], {"id": "a", "title": "mtng w sam"})
            sub.reset_mock()
            for bad in ({**item, "isHidden": True}, {**item, "entityType": "milestone"},
                        {**item, "source": "claude"}, {"id": "a", "title": "Call the dentist"}):
                self.assertFalse(brain_tidy.maybe_submit(bad))
            item_actions.create_item({"id": "n", "title": "buy milk"}, "web", "t")
            self.assertEqual(sub.call_count, 1)

    def test_brain_off(self):
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": ""}), mock.patch.object(brain, "submit") as sub:
            self.assertFalse(brain_tidy.maybe_submit({"id": "a", "title": "buy milk"}))
            item_actions.create_item({"id": "n", "title": "buy milk"}, "web", "t")
            sub.assert_not_called()


if __name__ == "__main__":
    unittest.main()
