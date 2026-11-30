"""The studio style: the 8 slide types, price helper, fallback in other styles, brand kit and logo drawing.

Sorts after test_safety on purpose (see test_scheduled_content.py).
    cd raspberry_pi && python -m unittest tests.test_zz_studio
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures" / "studio"
sys.path.insert(0, str(ROOT / "content_engine" / "src"))

from autocontent.spec import parse_post  # noqa: E402
from autocontent.spec.studio import STUDIO_TYPES, inr, parse_price, parse_sizes, studio_fallback  # noqa: E402

CHROMIUM = os.environ.get("AUTOCONTENT_CHROMIUM") or ("/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else "")


def spec(text: str):
    return parse_post(text, base_dir=str(FIX), require_marker=False)


def errors(sp):
    return [i for i in sp.issues if i.severity == "ERROR"]


class Helpers(unittest.TestCase):
    def test_inr(self):
        self.assertEqual(inr(1299), "₹1,299")
        self.assertEqual(inr(125000), "₹1,25,000")
        self.assertEqual(inr("549"), "₹549")
        self.assertEqual(inr("Free"), "Free")

    def test_price_and_sizes(self):
        self.assertEqual(parse_price("699 -> 549"), {"was": "₹699", "now": "₹549"})
        self.assertEqual(parse_price("1499"), {"was": "", "now": "₹1,499"})
        s = parse_sizes("1y 3yx 4y*")
        self.assertEqual([(x["label"], x["off"], x["hot"]) for x in s], [("1y", False, False), ("3y", True, False), ("4y", False, True)])


class Parsing(unittest.TestCase):
    def test_fixture_parses_without_errors(self):
        sp = spec((FIX / "studio_all.md").read_text(encoding="utf-8"))
        self.assertEqual(errors(sp), [])
        self.assertEqual([s["type"] for s in sp.slides], ["tip", "hero", "offer", "byage", "gift", "collection", "details", "proof"])
        self.assertEqual(sp.slides[0]["steps"][1]["title"], "BPA-free")
        self.assertEqual(len(sp.slides[3]["opts"]), 3)

    def test_wrong_formats(self):
        cases = {
            "## offer\nheadline: A\nprice: 549\n": "FIELD_FORMAT",                     # offer needs ->
            "## gift\nheadline: A\nitem: a.jpg | One\n": "ITEM_COUNT",               # exactly 2
            "## tip\nheadline: A\nstep: only one | text\n": "ITEM_COUNT",
            "## tip\nheadline: A\nstep: x\nstep: y | z\n": "FIELD_FORMAT",
            "## byage\nheadline: A\nage: 9y\nitem: a|b|1\nitem: a|b|1\nitem: a|b|1\n": "FIELD_FORMAT",
            "## details\nheadline: A\ntag: nope | x\n": "FIELD_FORMAT",
            "## details\nheadline: A\ntag: 10%,20% | x | 5\nspec: 1 | a\n": "FIELD_CONFLICT",
            "## hero\nheadline: one two three four five six seven eight nine ten eleven\n": "TOO_LONG",
        }
        for text, code in cases.items():
            codes = {i.code for i in errors(spec(text))}
            self.assertIn(code, codes, text)

    def test_tip_is_still_a_point_elsewhere(self):
        sl = [s for s in spec("## tip\nheadline: T\nstep: a | b\nstep: c | d\n").slides][0]
        fb = studio_fallback(sl)
        self.assertEqual(fb["type"], "point")
        self.assertEqual(len(fb["bullets"]), 2)

    def test_old_tip_without_steps_is_a_point(self):
        sp = spec("## tip\nheadline: Save early\nbody: Small amounts add up.\n")
        self.assertEqual(errors(sp), [])
        self.assertEqual(sp.slides[0]["type"], "point")

    def test_fallback_with_picture_is_an_image_slide(self):
        sl = spec("## hero\nheadline: Dress\nimage: lavender-dress.jpg\nprice: 1499\n").slides[0]
        self.assertEqual(studio_fallback(sl)["type"], "image")


@unittest.skipUnless(CHROMIUM, "Chromium is not available")
class Rendering(unittest.TestCase):
    def run_engine(self, out: Path, *extra: str, script: str = "studio_all.md"):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "content_engine" / "src"), AUTOCONTENT_CHROMIUM=CHROMIUM, AUTOCONTENT_NO_SANDBOX="1")
        return subprocess.run([sys.executable, "-m", "autocontent", "run", str(FIX / script), "--spec", "-o", str(out), *extra],
                              cwd=str(ROOT / "content_engine"), env=env, capture_output=True, text=True, timeout=300)

    def test_all_eight_render_with_brand_and_logo(self):
        from PIL import Image
        tmp = Path(tempfile.mkdtemp())
        logo = tmp / "logo.png"
        logo.write_bytes((FIX / "logo-wide.png").read_bytes())
        before = (logo.read_bytes(), logo.stat().st_mtime_ns)
        brand = json.loads((FIX / "brand.json").read_text())
        brand["logo"] = str(logo)
        (tmp / "brand.json").write_text(json.dumps(brand))
        out = tmp / "out"
        r = self.run_engine(out, "--brand", str(tmp / "brand.json"))
        self.assertIn(r.returncode, (0, 2), r.stdout[-800:] + r.stderr[-800:])
        pngs = sorted(out.glob("slide_*.png"))
        self.assertEqual(len(pngs), 8)
        for p in pngs:
            with Image.open(p) as im:
                self.assertEqual(im.size, (1080, 1350))
        self.assertEqual((logo.read_bytes(), logo.stat().st_mtime_ns), before)       # the engine only reads the logo
        data = json.loads((out / "slides.json").read_text())
        self.assertEqual(data["brand"]["page_name"], "Baby Kolourz")                  # never the app's own name
        self.assertEqual(data["brand"]["handle"], "@babykolourz")

    def test_html_has_logo_aspect_and_full_colour_pictures(self):
        from autocontent.render.renderer import SlideRenderer
        tmp = Path(tempfile.mkdtemp())
        for name in ("logo-wide.png", "logo-square.png"):
            r = SlideRenderer("studio")
            r.base_dir = FIX
            sl = {"type": "hero", "n": 1, "headline": "Dress", "image": "lavender-dress.jpg", "price": {"now": "₹1", "was": ""}}
            html = r.build_slide_html(sl, {"page_name": "X", "studio": {"logo": str(FIX / name), "name": "X"}}, 1, 1)
            self.assertIn("data:image/png;base64," + base64.b64encode((FIX / name).read_bytes()).decode()[:40], html)
            self.assertIn("object-fit: contain", html)
            self.assertNotIn("grayscale", html)
            self.assertNotIn("halftone", html)
        self.assertTrue(tmp.exists())


if __name__ == "__main__":
    unittest.main()
