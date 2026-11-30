"""Weekly zip of posted outputs (content_archive.py): rolling windows, naming, verification, cleanup, email.

Sorts after test_safety on purpose (see test_scheduled_content.py).
"""

import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

TMP = tempfile.mkdtemp()
os.environ["SAGE_DB_PATH"] = str(Path(TMP) / "ca.db")
os.environ["SAGE_BACKUP_DIR"] = str(Path(TMP) / "backups")
os.environ["SAGE_GAS_URL"] = "http://127.0.0.1:9/none"
os.environ.pop("API_SECRET", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db_server  # noqa: E402,F401
import content_archive as ca  # noqa: E402
import notifier  # noqa: E402

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 11, 30, 5, 10, tzinfo=UTC)
IST = ZoneInfo("Asia/Kolkata")


class Archive(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.posts_dir, self.reels_dir = self.root / "posts", self.root / "reels"
        self.db = str(self.root / "t.db")
        conn = sqlite3.connect(self.db)
        for t in ("posts", "reels", "projects"):
            conn.execute(f"CREATE TABLE {t} (id TEXT PRIMARY KEY, created_at TEXT, status TEXT, payload TEXT)")
        conn.execute("INSERT INTO projects VALUES ('pr1','','', ?)", (json.dumps({"id": "pr1", "name": "Mind Deeds"}),))
        conn.commit()
        conn.close()
        self.now = T0
        self.mails, self.saved = [], []
        import posts, reels
        from unittest import mock
        for target, name, value in (
            (ca, "_now", lambda: self.now), (ca, "_disk_free", lambda p: 10 ** 12),
            (ca, "STATE_FILE", self.root / "state.json"), (ca, "ARCHIVES_DIR", self.root / "archives"),
            (notifier, "get_prefs", lambda: {"timezone": "Asia/Kolkata", "email": {}}),
            (notifier, "email_ready", lambda prefs: True),
            (notifier, "send_email", lambda prefs, subj, text, html, images=None: self.mails.append((subj, text, html))),
            (posts, "save", lambda item: self.saved.append(("post", dict(item)))),
            (reels, "save", lambda item: self.saved.append(("reel", dict(item)))),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def add(self, kind, iid, posted="2026-12-01T10:00:00+00:00", title="Where did Jio money go?", project="pr1", **extra):
        item = {"id": iid, "title": title, "projectId": project, "posted": True, "postedAt": posted,
                "finishedAt": "2026-11-28T08:00:00+00:00", "createdAt": "2026-11-28T07:00:00+00:00", **extra}
        conn = sqlite3.connect(self.db)
        conn.execute(f"INSERT INTO {kind}s VALUES (?,?,?,?)", (iid, "", "done", json.dumps(item)))
        conn.commit()
        conn.close()
        base = self.posts_dir if kind == "post" else self.reels_dir
        out = base / iid / "out"
        out.mkdir(parents=True)
        (base / iid / "script.md").write_text("script")
        if kind == "post":
            for n in (1, 2):
                (out / f"slide_0{n}.png").write_bytes(b"p" * 1000)
            (out / "share").mkdir()
            (out / "share" / "slide_01.jpg").write_bytes(b"s" * 100)
            (out / "thumb").mkdir()
            (out / "thumb" / "slide_01.jpg").write_bytes(b"t")
            (out / "post.zip").write_bytes(b"z" * 100)
        else:
            (out / "reel.mp4").write_bytes(b"v" * 5000)
            (out / "poster.jpg").write_bytes(b"j")
        return item

    def run_due(self):
        return ca.run_due(self.db, self.posts_dir, self.reels_dir)

    def test_first_run_makes_state_no_zip(self):
        self.assertEqual(self.run_due(), [])
        self.assertEqual(ca.load_state()["windowStart"], T0.isoformat())
        self.assertFalse(ca.ARCHIVES_DIR.exists())

    def test_zip_after_seven_days_names_and_cleanup(self):
        self.run_due()
        self.add("post", "p1", title="Out of the oven at 7", project=None)
        self.add("reel", "r1")
        self.now = T0 + dt.timedelta(days=7, minutes=1)
        runs = self.run_due()
        self.assertEqual(len(runs), 1)
        z = ca.ARCHIVES_DIR / "sage-content_2026-11-30_to_2026-12-06.zip"
        self.assertTrue(z.is_file())
        names = sorted(zipfile.ZipFile(z).namelist())
        self.assertEqual(names, ["posts/2026-11-28_out-of-the-oven-at-7_No-project/slide_01.png",
                                 "posts/2026-11-28_out-of-the-oven-at-7_No-project/slide_02.png",
                                 "reels/2026-11-28_where-did-jio-money-go_Mind-Deeds.mp4"])
        self.assertEqual(ca.load_state()["windowStart"], (T0 + ca.WINDOW).isoformat())
        # originals gone, thumbs / poster / script kept
        self.assertFalse((self.posts_dir / "p1/out/slide_01.png").exists())
        self.assertFalse((self.posts_dir / "p1/out/share").exists())
        self.assertFalse((self.posts_dir / "p1/out/post.zip").exists())
        self.assertTrue((self.posts_dir / "p1/out/thumb/slide_01.jpg").exists())
        self.assertFalse((self.reels_dir / "r1/out/reel.mp4").exists())
        self.assertTrue((self.reels_dir / "r1/out/poster.jpg").exists())
        self.assertTrue((self.reels_dir / "r1/script.md").exists())
        self.assertTrue((self.posts_dir / "p1/script.md").exists())
        self.assertEqual({k for _, i in self.saved for k in ("archivedIn",) if i.get("archivedIn") == z.name}, {"archivedIn"})
        self.assertEqual(len(self.mails), 1)
        self.assertNotIn("http", self.mails[0][1])
        self.assertIn("compressed", self.mails[0][0])

    def test_restart_does_not_repeat(self):
        self.run_due()
        self.add("reel", "r1")
        self.now = T0 + dt.timedelta(days=7, minutes=1)
        self.run_due()
        self.assertEqual(self.run_due(), [])
        self.assertEqual(len(list(ca.ARCHIVES_DIR.glob("*.zip"))), 1)

    def test_two_weeks_late_two_windows(self):
        self.run_due()
        self.add("reel", "r1", posted="2026-12-02T10:00:00+00:00")
        self.add("reel", "r2", posted="2026-12-09T10:00:00+00:00", title="Second")
        self.now = T0 + dt.timedelta(days=15)
        runs = self.run_due()
        self.assertEqual(len(runs), 2)
        self.assertEqual(len(self.mails), 2)
        self.assertEqual(ca.load_state()["windowStart"], (T0 + 2 * ca.WINDOW).isoformat())

    def test_empty_window_advances_quietly(self):
        self.run_due()
        self.now = T0 + dt.timedelta(days=7, minutes=1)
        self.assertEqual(self.run_due(), [])
        self.assertEqual(self.mails, [])
        self.assertEqual(ca.load_state()["windowStart"], (T0 + ca.WINDOW).isoformat())

    def test_low_disk_does_not_advance(self):
        self.run_due()
        self.add("reel", "r1")
        self.addCleanup(setattr, ca, "_disk_free", ca._disk_free)
        ca._disk_free = lambda p: 1
        self.now = T0 + dt.timedelta(days=7, minutes=1)
        self.assertEqual(self.run_due(), [])
        self.assertEqual(ca.load_state()["windowStart"], T0.isoformat())
        self.assertTrue((self.reels_dir / "r1/out/reel.mp4").exists())
        self.assertEqual(self.mails, [])

    def test_failed_check_keeps_originals(self):
        self.run_due()
        self.add("reel", "r1")
        orig = zipfile.ZipFile.testzip
        zipfile.ZipFile.testzip = lambda self: "bad.bin"
        try:
            self.now = T0 + dt.timedelta(days=7, minutes=1)
            self.assertEqual(self.run_due(), [])
        finally:
            zipfile.ZipFile.testzip = orig
        self.assertTrue((self.reels_dir / "r1/out/reel.mp4").exists())
        self.assertEqual(ca.load_state()["windowStart"], T0.isoformat())
        self.assertEqual(list(ca.ARCHIVES_DIR.glob("*.part")), [])
        self.assertEqual(self.saved, [])

    def test_already_archived_skipped(self):
        self.run_due()
        self.add("reel", "r1", archivedIn="old.zip")
        self.now = T0 + dt.timedelta(days=7, minutes=1)
        self.assertEqual(self.run_due(), [])


class Names(unittest.TestCase):
    def test_archive_name(self):
        item = {"id": "abc", "title": "Where did Jio money go?", "finishedAt": "2026-11-28T08:00:00+00:00"}
        self.assertEqual(ca.archive_name(item, "Mind Deeds", IST), "2026-11-28_where-did-jio-money-go_Mind-Deeds")
        self.assertEqual(ca.archive_name(item, "Crumb & Co 🥐", IST), "2026-11-28_where-did-jio-money-go_Crumb-and-Co")
        self.assertEqual(ca.archive_name({**item, "title": "जियो का पैसा"}, None, IST), "2026-11-28_abc_No-project")


if __name__ == "__main__":
    unittest.main()
