"""Birthday touches for Herald (speaker.py)."""

import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import speaker  # noqa: E402


class BirthdayTests(unittest.TestCase):
    def test_is_birthday(self):
        on, off = datetime.datetime(2026, 12, 9, 8), datetime.datetime(2026, 12, 10, 8)
        self.assertTrue(speaker.is_birthday({"birthday": "12-09"}, on))
        self.assertFalse(speaker.is_birthday({"birthday": "12-09"}, off))
        self.assertFalse(speaker.is_birthday({"birthday": ""}, on))

    def test_default_and_validation(self):
        self.assertEqual(speaker.DEFAULTS["birthday"], "12-09")
        with self.assertRaises(ValueError):
            speaker.clean_settings({"birthday": "13-45"})

    def test_prompt_rule_sits_before_facts(self):
        p = speaker.with_birthday(speaker.DAILY_PROMPTS["welcome"])
        self.assertLess(p.index("birthday"), p.index("Facts (JSON):"))

    def test_fallbacks(self):
        line = speaker.fresh_fallback("welcome", "Vineeth", [], pick=lambda l: l[0], birthday=True)
        self.assertIn("birthday", line.lower())
        self.assertNotIn("birthday", speaker.fresh_fallback("welcome", "", [], pick=lambda l: l[0]).lower())
        f = {"partOfDay": "evening", "time": "7:00 pm", "weekday": "Wednesday", "name": "", "dueCount": 0, "birthday": True}
        self.assertTrue(speaker.template_greeting(f).startswith("Happy birthday"))


if __name__ == "__main__":
    unittest.main()
