"""Pure helpers of tools/brain_bench.py (percentile, JSON-valid scoring, summary, prompts). No model runs.

    cd raspberry_pi && python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import brain_bench as b  # noqa: E402


class BrainBenchHelpers(unittest.TestCase):
    def test_percentile(self):
        v = list(range(1, 11))
        self.assertEqual(b.percentile(v, 90), 9)
        self.assertEqual(b.percentile(v, 50), 5)
        self.assertEqual(b.percentile(v, 100), 10)
        self.assertEqual(b.percentile([7], 90), 7)
        self.assertIsNone(b.percentile([], 90))
        self.assertEqual(b.percentile([3, 1, 2], 90), 3)

    def test_json_valid(self):
        self.assertTrue(b.json_valid('{"line": "Priya messaged you"}', "notify"))
        self.assertTrue(b.json_valid('{"title": "Buy milk"}', "tidy"))
        self.assertTrue(b.json_valid('{"say": "yes"}', "decide"))
        self.assertFalse(b.json_valid('{"say": "maybe"}', "decide"))
        self.assertFalse(b.json_valid('{"line": ""}', "notify"))
        self.assertFalse(b.json_valid('{"line": 3}', "notify"))
        self.assertFalse(b.json_valid('{"title": "x"}', "notify"))
        self.assertFalse(b.json_valid('{"line": "a", "x": 1}', "notify"))
        self.assertFalse(b.json_valid('{"line": "cut off', "notify"))
        self.assertFalse(b.json_valid(None, "notify"))
        self.assertFalse(b.json_valid('["line"]', "notify"))

    def test_summarize(self):
        s = b.summarize([(100, True), (200, True), (300, False), (400, True)])
        self.assertEqual(s["median_ms"], 250)
        self.assertEqual(s["p90_ms"], 400)
        self.assertEqual(s["valid_pct"], 75.0)
        self.assertIsNone(b.summarize([])["median_ms"])

    def test_prompts_are_30_fixed(self):
        p = b.prompts()
        self.assertEqual(len(p), 30)
        for job in b.JOBS:
            self.assertEqual(sum(1 for j, _ in p if j == job), 10)
        self.assertEqual(p, b.prompts())

    def test_table_and_hermes_missing_venv(self):
        t = b.format_table([("m.gguf", "notify", b.summarize([(10, True)]), None)])
        self.assertIn("m.gguf", t)
        ok, rss, _ = b.hermes_check("/nonexistent/venv")
        self.assertFalse(ok)
        self.assertIsNone(rss)


if __name__ == "__main__":
    unittest.main()
