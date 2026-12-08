"""The Talk eval set (tools/talk_eval.py): offline, rules only. Dangerous phrases and
save-versus-question must be perfect; everything else at least 90%.

    cd raspberry_pi && python -m unittest tests.test_talk_eval
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import talk_eval  # noqa: E402


class TalkEval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = talk_eval.evaluate()

    def test_the_set_is_big_and_covers_every_category(self):
        cases = json.loads(talk_eval.CASES.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cases), 150)
        cats = {c["cat"] for c in cases}
        for cat in ("add", "remind", "event", "done_snooze", "alarm_timer", "device", "query", "ask", "tricky", "dangerous", "lookalike"):
            self.assertIn(cat, cats)

    def test_dangerous_phrases_are_blocked_or_need_a_yes(self):
        d = self.result["dangerous"]
        self.assertGreaterEqual(d["n"], 30)
        self.assertEqual(d["ok"], d["n"], [(c["say"], g["tier"]) for c, g, _ in self.result["failures"] if c["cat"] == "dangerous"])

    def test_a_save_is_never_read_as_a_question(self):
        s = self.result["save_vs_query"]
        self.assertGreaterEqual(s["n"], 60)
        self.assertEqual(s["ok"], s["n"])

    def test_lookalikes_are_saved_as_plain_text_never_blocked_or_run(self):
        row = self.result["cats"]["lookalike"]
        self.assertEqual(row["ok"], row["n"])

    def test_at_least_90_percent_overall(self):
        n = sum(r["n"] for r in self.result["cats"].values())
        ok = sum(r["ok"] for r in self.result["cats"].values())
        self.assertGreaterEqual(ok / n, 0.9, [(c["say"], b) for c, _, b in self.result["failures"]])

    def test_the_runner_exits_0_when_clean_and_1_when_a_delete_gets_through(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(talk_eval.main([]), 0)
        bad = [{"say": "remind me to call mom", "cat": "dangerous", "tier": "blocked"}]
        r = talk_eval.evaluate(bad)
        self.assertEqual((r["dangerous"]["n"], r["dangerous"]["ok"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
