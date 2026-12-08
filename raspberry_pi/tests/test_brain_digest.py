"""The brain's nightly digest (gather, check, apply, fallback, schedule) and the memory files in backups.

    cd raspberry_pi && python -m unittest tests.test_brain_digest
"""

import datetime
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

import backup  # noqa: E402
import brain  # noqa: E402
import brain_digest  # noqa: E402
import memory  # noqa: E402
import notifier  # noqa: E402

DAY = datetime.date(2026, 12, 7)
NOW = datetime.datetime(2026, 12, 8, 3, 5)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.db = str(self.dir / "t.db")
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE entities (table_name TEXT, entity_id TEXT, revision INTEGER, payload TEXT, "
                     "deleted INTEGER DEFAULT 0, PRIMARY KEY (table_name, entity_id))")
        conn.commit()
        conn.close()
        for p in (mock.patch.object(notifier, "DB_PATH", self.db), mock.patch.dict(os.environ, {"SAGE_DB_PATH": self.db}),
                  mock.patch.object(notifier, "get_prefs", return_value={"timezone": "UTC"})):
            p.start()
            self.addCleanup(p.stop)
        self.n = 0

    def add(self, table, **p):
        self.n += 1
        p.setdefault("id", f"x{self.n}")
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO entities VALUES (?,?,1,?,0)", (table, p["id"], json.dumps(p)))
        conn.commit()
        conn.close()

    def item(self, title, **p):
        self.add("workItems", title=title, status=p.pop("status", "todo"), **p)


class Gather(Base):
    def test_counts_and_titles_and_hidden_excluded(self):
        self.item("Write report", status="done", completedAt="2026-12-07T09:00:00Z")
        self.item("Secret done", status="done", completedAt="2026-12-07T09:00:00Z", isHidden=True)
        self.item("Old done", status="done", completedAt="2026-12-05T09:00:00Z")
        self.item("Pay rent", dueDate="2026-12-01")
        self.item("Secret overdue", dueDate="2026-12-01", isHidden=True)
        self.item("Future", dueDate="2026-12-20")
        self.add("habits", name="Gym", history=[], targetCount=7)
        self.add("habits", name="Read", history=["2026-12-07"])
        self.add("habits", name="Hidden habit", history=[], isHidden=True)
        g = brain_digest.gather(DAY)
        self.assertEqual((g["done"], g["overdue"], g["habitsDone"], g["habitsMissed"]), (1, 1, 1, 1))
        self.assertEqual(g["overdueTitles"], ["Pay rent"])
        self.assertEqual(g["missedHabits"], ["Gym"])
        self.assertNotIn("Secret", json.dumps(g))
        self.assertNotIn("Hidden habit", json.dumps(g))

    def test_titles_capped_at_five(self):
        for i in range(7):
            self.item(f"Late {i}", dueDate="2026-12-01")
        g = brain_digest.gather("2026-12-07")
        self.assertEqual((g["overdue"], len(g["overdueTitles"])), (7, 5))


FACTS = {"done": 4, "overdue": 2, "habitsDone": 1, "habitsMissed": 1, "overdueTitles": ["Pay rent"], "missedHabits": ["Gym"]}


class Check(unittest.TestCase):
    def ok(self, *facts):
        return brain_digest.check(FACTS, {"facts": list(facts)})[0]

    def test_accepts_grounded(self):
        self.assertTrue(self.ok("Completed 4 tasks", "pay rent is overdue", "Missed Gym"))
        self.assertTrue(self.ok("On Monday the user completed 4 tasks. Gym was missed"))

    def test_rejects_invented(self):
        self.assertFalse(self.ok("Completed 9 tasks"))
        self.assertFalse(self.ok("The day was busy"))
        self.assertFalse(self.ok("Met Priya for lunch, 4 tasks done"))
        self.assertFalse(self.ok("Pay rent was due 2025"))
        self.assertFalse(self.ok("x" * 101 + " 4"))
        self.assertFalse(self.ok("a", "b", "c", "d"))
        self.assertFalse(brain_digest.check(FACTS, {"facts": []})[0])


class Apply(Base):
    def test_apply_remembers_and_fallback(self):
        with mock.patch.object(memory, "remember") as rem:
            brain_digest.apply(FACTS, {"facts": ["Completed 4 tasks", "Missed Gym"]})
            self.assertEqual([c.args[0] for c in rem.call_args_list], ["Completed 4 tasks", "Missed Gym"])
        with mock.patch.object(memory, "remember") as rem:
            brain_digest.fallback(FACTS)
            rem.assert_called_once_with("Done 4 tasks, 2 overdue, 1 habit done, missed habit: Gym")

    def test_nothing_without_activity(self):
        quiet = dict(FACTS, done=0, overdue=0, habitsDone=0, habitsMissed=0, overdueTitles=[], missedHabits=[])
        with mock.patch.object(memory, "remember") as rem:
            brain_digest.fallback(quiet)
            rem.assert_not_called()

    def test_real_memory_file(self):
        brain_digest.fallback(FACTS)
        self.assertIn("Done 4 tasks", memory.all()[0]["text"])


class Schedule(Base):
    def test_runs_once_a_day(self):
        self.item("Pay rent", dueDate="2026-12-01")
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": "1"}), mock.patch.object(brain, "submit") as sub:
            self.assertFalse(brain_digest.tick(NOW.replace(hour=2, minute=59)))
            self.assertTrue(brain_digest.tick(NOW))
            self.assertFalse(brain_digest.tick(NOW + datetime.timedelta(hours=5)))
            self.assertEqual(sub.call_count, 1)
            self.assertIs(sub.call_args.args[0], brain.JOBS["digest"])
            self.assertEqual(sub.call_args.args[1]["date"], "2026-12-07")
            self.assertTrue(brain_digest.tick(NOW + datetime.timedelta(days=1)))

    def test_not_when_brain_off(self):
        self.item("Pay rent", dueDate="2026-12-01")
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": ""}), mock.patch.object(brain, "submit") as sub:
            self.assertFalse(brain_digest.tick(NOW))
            sub.assert_not_called()
        self.assertIsNone(brain_digest._last())

    def test_no_activity_marks_day_without_submit(self):
        with mock.patch.dict(os.environ, {"SAGE_BRAIN": "1"}), mock.patch.object(brain, "submit") as sub:
            self.assertFalse(brain_digest.tick(NOW))
            sub.assert_not_called()
        self.assertEqual(brain_digest._last(), "2026-12-08")


class BackupMemory(unittest.TestCase):
    def test_memory_files_copied_and_pruned(self):
        d = Path(tempfile.mkdtemp())
        db = d / "t.db"
        sqlite3.connect(db).close()
        (d / "brain-memory").mkdir()
        (d / "brain-memory" / "MEMORY.md").write_text("2026-12-07 Done 4 tasks\n")
        (d / "brain-memory" / "USER.md").write_text("Call the user Sir.")
        with mock.patch.object(backup, "DB_PATH", str(db)), mock.patch.object(backup, "BACKUP_DIR", d / "bk"), \
                mock.patch.object(backup, "KEEP", 1):
            first = backup.make_backup(now=datetime.datetime(2026, 12, 7, tzinfo=datetime.timezone.utc))
            copy = first.with_name(first.stem + ".brain-memory")
            self.assertEqual((copy / "MEMORY.md").read_text(), "2026-12-07 Done 4 tasks\n")
            self.assertTrue((copy / "USER.md").exists())
            backup.make_backup(now=datetime.datetime(2026, 12, 8, tzinfo=datetime.timezone.utc))
            self.assertFalse(first.exists() or copy.exists())
            self.assertEqual(len(backup.list_backups()), 1)

    def test_no_memory_folder_is_fine(self):
        d = Path(tempfile.mkdtemp())
        sqlite3.connect(d / "t.db").close()
        with mock.patch.object(backup, "DB_PATH", str(d / "t.db")), mock.patch.object(backup, "BACKUP_DIR", d / "bk"):
            self.assertTrue(backup.make_backup().exists())


if __name__ == "__main__":
    unittest.main()
