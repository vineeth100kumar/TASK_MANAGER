"""Uploaded post pictures and the posted cleanup of source pictures.

Sorts after test_safety on purpose (see test_scheduled_content.py).

    cd raspberry_pi && python -m unittest tests.test_zz_post_pictures
"""

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp()
os.environ["SAGE_DB_PATH"] = str(Path(TMP) / "pp.db")
os.environ["SAGE_BACKUP_DIR"] = str(Path(TMP) / "backups")
os.environ["SAGE_GAS_URL"] = "http://127.0.0.1:9/none"
os.environ.pop("API_SECRET", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db_server  # noqa: E402,F401
import posted_cleanup as pc  # noqa: E402
import posts  # noqa: E402


def png() -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(b, "PNG")
    return b.getvalue()


SCRIPT = "# Title\n\nimage: Bottle.png\nimage: milk-cup\nimage: https://x.com/a.jpg\nphoto: a/b.jpg\n"


class Names(unittest.TestCase):
    def test_names_skip_links_and_paths(self):
        self.assertEqual(posts.picture_names(SCRIPT), ["Bottle.png", "milk-cup"])

    def test_match_case_and_extension(self):
        self.assertEqual(posts._match_picture("bottle.PNG", ["Bottle.png"]), "Bottle.png")
        self.assertEqual(posts._match_picture("milk-cup", ["MILK-CUP.jpg"]), "MILK-CUP.jpg")
        self.assertIsNone(posts._match_picture("x", ["y.png"]))


class Save(unittest.TestCase):
    def setUp(self):
        posts.PICTURES_DIR = Path(tempfile.mkdtemp())

    def test_saved_under_script_spelling(self):
        got = posts.save_pictures("p1", SCRIPT, [("bottle.png", png()), ("MILK-CUP.jpg", png())])
        self.assertEqual(got, ["Bottle.png", "milk-cup.jpg"])
        self.assertEqual(posts.uploaded_names("p1"), ["Bottle.png", "milk-cup.jpg"])

    def test_rejects_bad(self):
        with self.assertRaises(ValueError):
            posts.save_pictures("p1", SCRIPT, [("a.gif", png())])
        with self.assertRaises(ValueError):
            posts.save_pictures("p1", SCRIPT, [("a.png", b"not a picture")])
        with self.assertRaises(ValueError):
            posts.save_pictures("p1", SCRIPT, [("a.png", png())] * 21)

    def test_only_as_many_as_the_script_names(self):
        with self.assertRaises(ValueError):          # a picture the script doesn't name
            posts.save_pictures("p2", SCRIPT, [("other.png", png())])
        with self.assertRaises(ValueError):          # a script with no picture lines takes none
            posts.save_pictures("p2", "# T\n", [("a.png", png())])
        posts.save_pictures("p2", SCRIPT, [("bottle.png", png())])
        posts.save_pictures("p2", SCRIPT, [("Bottle.PNG", png())])   # same picture again: replaces, not a third
        self.assertEqual(posts.uploaded_names("p2"), ["Bottle.png"])
        posts.save_pictures("p2", SCRIPT, [("milk-cup.png", png())])
        self.assertEqual(len(posts.uploaded_names("p2")), 2)

    def test_remove_one_then_replace_it(self):
        posts.save_pictures("p3", SCRIPT, [("bottle.png", png()), ("milk-cup.jpg", png())])
        self.assertTrue(posts.remove_picture("p3", "Bottle.png"))
        self.assertFalse(posts.remove_picture("p3", "Bottle.png"))
        self.assertFalse(posts.remove_picture("p3", "../../etc/passwd"))
        self.assertEqual(posts.uploaded_names("p3"), ["milk-cup.jpg"])
        posts.save_pictures("p3", SCRIPT, [("bottle.png", png())])
        self.assertEqual(posts.uploaded_names("p3"), ["Bottle.png", "milk-cup.jpg"])
        posts.save_pictures("p3", SCRIPT, [("milk-cup.png", png())])   # another extension replaces the old file
        self.assertEqual(posts.uploaded_names("p3"), ["Bottle.png", "milk-cup.png"])

    def test_shop_item_pictures_are_named(self):
        shop = "## collection\nitem: a.jpg | Frock | 100\nitem: b.png | Set | 200\nimage: c.jpg\n"
        self.assertEqual(posts.picture_names(shop), ["a.jpg", "b.png", "c.jpg"])

    def test_check_missing_and_unused(self):
        r = posts.check(SCRIPT, ["Bottle.png", "extra.png"])
        codes = {i["code"] for i in r["issues"]}
        self.assertIn("PICTURE_UNUSED", codes)
        self.assertIn("PICTURE_MISSING", codes)      # milk-cup not uploaded
        self.assertFalse(r["ok"])
        r = posts.check(SCRIPT, ["Bottle.png", "milk-cup.jpg"])
        self.assertNotIn("PICTURE_MISSING", {i["code"] for i in r["issues"]})


class PostedCleanup(unittest.TestCase):
    def test_post_loses_sources_keeps_output(self):
        root = Path(tempfile.mkdtemp())
        folder = root / "p1"
        (folder / "out").mkdir(parents=True)
        (folder / "out" / "slide_01.png").write_bytes(b"s")
        (folder / "script.md").write_text("x")
        (folder / "images").mkdir()
        (folder / "images" / "A.png").write_bytes(b"a")
        up = root / "up"
        up.mkdir()
        (up / "A.png").write_bytes(b"a")
        shared = root / "shared"
        shared.mkdir()
        for n in ("a.jpg", "b.jpg"):
            (shared / n).write_bytes(b"x")
        (shared / "_picks.json").write_text(json.dumps({"q a": "a.jpg", "q b": "b.jpg"}))
        (shared / "_credits.json").write_text(json.dumps({"a.jpg": {}, "b.jpg": {}}))
        post = {"id": "p1", "posted": True, "pictures": ["a.jpg", "b.jpg"]}
        other = {"id": "p2", "posted": False, "pictures": ["b.jpg"]}
        pc.clean_post(post, folder, [other], shared, up)
        self.assertTrue((folder / "out" / "slide_01.png").exists())
        self.assertTrue((folder / "script.md").exists())
        self.assertFalse((folder / "images").exists())
        self.assertFalse(up.exists())
        self.assertFalse((shared / "a.jpg").exists())
        self.assertTrue((shared / "b.jpg").exists())       # still wanted by an unposted post
        self.assertEqual(json.loads((shared / "_picks.json").read_text()), {"q b": "b.jpg"})

    def test_picture_named_by_undrawn_post_is_kept(self):
        root = Path(tempfile.mkdtemp())
        shared = root / "shared"
        shared.mkdir()
        (shared / "a.jpg").write_bytes(b"x")
        other = {"id": "p2", "posted": False, "pictures": [], "script": "## image\nimage: a.jpg\n"}
        pc._prune_pictures({"pictures": ["a.jpg"]}, [other], shared)
        self.assertTrue((shared / "a.jpg").exists())

    def test_reel_prunes_pictures(self):
        root = Path(tempfile.mkdtemp())
        folder = root / "r1"
        (folder / "out").mkdir(parents=True)
        (folder / "out" / "reel.mp4").write_bytes(b"v")
        shared = root / "shared"
        shared.mkdir()
        (shared / "a.jpg").write_bytes(b"x")
        pc.clean_reel({"id": "r1", "posted": True, "pictures": ["a.jpg"]}, folder, [], root / "videos", shared)
        self.assertFalse((shared / "a.jpg").exists())
        self.assertTrue((folder / "out" / "reel.mp4").exists())


if __name__ == "__main__":
    unittest.main()
