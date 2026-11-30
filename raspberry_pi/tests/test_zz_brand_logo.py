"""Brand logos: stored exactly as uploaded, versioned, and never touched by cleanup or posts.

Sorts after test_safety on purpose (see test_scheduled_content.py).
"""

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp()
os.environ["SAGE_DB_PATH"] = str(Path(TMP) / "bl.db")
os.environ["SAGE_BACKUP_DIR"] = str(Path(TMP) / "backups")
os.environ["SAGE_GAS_URL"] = "http://127.0.0.1:9/none"
os.environ.pop("API_SECRET", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db_server  # noqa: E402,F401
import brand_logo  # noqa: E402
import posted_cleanup as pc  # noqa: E402
import posts  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "studio"


class Logo(unittest.TestCase):
    def setUp(self):
        brand_logo.LOGOS_DIR = Path(tempfile.mkdtemp())
        posts.BRAND_LOGOS_DIR = brand_logo.LOGOS_DIR

    def test_stored_exactly_and_versioned(self):
        data = (FIX / "logo-wide.png").read_bytes()
        a = brand_logo.save_logo("p1", "Logo.PNG", data)
        self.assertEqual((a["v"], a["w"], a["h"]), (1, 300, 100))
        self.assertEqual((brand_logo.LOGOS_DIR / "p1" / a["file"]).read_bytes(), data)
        b = brand_logo.save_logo("p1", "new.png", (FIX / "logo-square.png").read_bytes())
        self.assertEqual(b["v"], 2)
        self.assertEqual([p.name for p in (brand_logo.LOGOS_DIR / "p1").iterdir()], [b["file"]])

    def test_rejects(self):
        for name, data in (("a.gif", b"GIF89a"), ("a.png", b"junk"), ("a.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>"),
                           ("a.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='x()'/>"),
                           ("a.svg", b"<svg xmlns='http://www.w3.org/2000/svg' xmlns:xlink='http://www.w3.org/1999/xlink'><image xlink:href='http://x/y.png'/></svg>")):
            with self.assertRaises(ValueError, msg=name):
                brand_logo.save_logo("p1", name, data)
        with self.assertRaises(ValueError):
            brand_logo.save_logo("p1", "a.png", b"x" * (5 * 1024 * 1024 + 1))

    def test_good_svg(self):
        info = brand_logo.save_logo("p1", "a.svg", b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 30 10'><rect width='30' height='10'/></svg>")
        self.assertEqual((info["w"], info["h"]), (30, 10))

    def test_cleanup_and_kit_never_touch_logo(self):
        info = brand_logo.save_logo("p1", "a.png", (FIX / "logo-wide.png").read_bytes())
        path = brand_logo.LOGOS_DIR / "p1" / info["file"]
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        root = Path(tempfile.mkdtemp())
        folder = root / "p"
        (folder / "out").mkdir(parents=True)
        (folder / "out" / "slide_01.png").write_bytes(b"s")
        pc.clean_post({"id": "x", "posted": True, "pictures": []}, folder, [], root / "img", root / "up")
        (folder / "out" / "reel.mp4").write_bytes(b"v")
        pc.clean_reel({"id": "x", "posted": True}, folder, [], root / "videos", root / "img")
        kit = posts.brand_kit({"id": "p1", "name": "Shop", "brand": {"bg": "#ffffff", "logo": info}})
        self.assertEqual(kit["logo"], str(path))
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_kit_without_brand_is_none(self):
        self.assertIsNone(posts.brand_kit({"id": "p1"}))


if __name__ == "__main__":
    unittest.main()
