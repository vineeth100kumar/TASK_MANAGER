import datetime
import os
import tempfile
import unittest
from unittest import mock

import plan_watch

TODAY = datetime.date(2026, 12, 6)    # a Sunday


class PlanWatchTests(unittest.TestCase):
    def test_what_looks_like_a_plan(self):
        for text in ("come at 5pm", "Do you want to come out today?", "lunch tomorrow?", "meet at 17:30", "free this weekend, let's go"):
            self.assertTrue(plan_watch.looks_like_plan(text), text)
        for text in ("how are you", "haha nice", "", "Sent a GIF"):
            self.assertFalse(plan_watch.looks_like_plan(text), text)

    def test_identifiers_are_blanked_but_times_are_kept(self):
        blanked, mapping = plan_watch.blank("Yash Bhai", "come at 5pm, send Rs.500 to 9876543210 or a@b.com, ref 12345678, see https://x.io/a")
        for secret in ("500", "9876543210", "a@b.com", "12345678", "https://x.io/a"):
            self.assertNotIn(secret, blanked)
        self.assertIn("5pm", blanked)
        self.assertEqual(mapping["{person}"], "Yash Bhai")
        for token in ("{amount}", "{number}", "{email}", "{account}", "{link}"):
            self.assertIn(token, blanked)

    def test_other_known_names_are_blanked_and_leftover_digits_skip_the_ai(self):
        blanked, mapping = plan_watch.blank("Yash", "meet Rahul and yash at 5pm", ["Rahul", "Yash"])
        self.assertEqual(blanked, "meet {person2} and {person} at 5pm")
        self.assertEqual(mapping["{person2}"], "Rahul")
        blanked, _ = plan_watch.blank("Yash", "mail yash@gmail.com at 5pm", ["Yash"])
        self.assertEqual(blanked, "mail {email} at 5pm")
        asked = []
        draft = plan_watch.make_draft("Yash", "come at 5pm, code 4821", TODAY, lambda s, u: asked.append(u) or "")
        self.assertEqual(asked, [])
        self.assertEqual(draft["title"], "Plan with Yash")

    def test_a_second_amount_gets_its_own_blank(self):
        blanked, mapping = plan_watch.blank("A", "pay Rs.100 and Rs.200")
        self.assertIn("{amount}", blanked)
        self.assertIn("{amount2}", blanked)
        self.assertEqual((mapping["{amount}"], mapping["{amount2}"]), ("Rs.100", "Rs.200"))

    def test_the_ai_never_sees_the_real_values(self):
        seen = []

        def ask(system, user):
            seen.append(user)
            return "PLAN: yes\nTITLE: Meet {person}\nDATE: today\nTIME: 17:00\nSAY: {person} asked you to come at 5 PM today. Want a reminder?"

        draft = plan_watch.make_draft("Yash Bhai", "come at 5pm, bring Rs.500", TODAY, ask)
        self.assertNotIn("Yash", seen[0])
        self.assertNotIn("500", seen[0])
        self.assertIn("{person} says: come at 5pm, bring {amount}", seen[0])
        self.assertEqual(draft, {"title": "Meet Yash Bhai", "date": "2026-12-06", "time": "17:00",
                                 "say": "Yash Bhai asked you to come at 5 PM today. Want a reminder?"})

    def test_off_format_or_invented_blanks_fall_back_to_the_local_draft(self):
        for reply in ("sure! sounds fun", "PLAN: yes\nTITLE: Meet {phone}\nDATE: today\nTIME: 17:00\nSAY: ok {phone}"):
            draft = plan_watch.make_draft("Asha", "come at 5pm", TODAY, lambda s, u: reply)
            self.assertEqual(draft["title"], "Plan with Asha")
            self.assertEqual(draft["time"], "17:00")

    def test_the_ai_can_say_it_is_no_plan(self):
        self.assertIsNone(plan_watch.make_draft("Asha", "come at 5pm", TODAY, lambda s, u: "PLAN: no\nTITLE:\nDATE:\nTIME:\nSAY:"))

    def test_an_ai_failure_or_no_ai_still_gives_a_local_draft(self):
        def boom(s, u):
            raise RuntimeError("Groq down")
        self.assertEqual(plan_watch.make_draft("Asha", "dinner tomorrow at 8pm?", TODAY, boom)["date"], "2026-12-07")
        self.assertEqual(plan_watch.make_draft("Asha", "dinner tomorrow at 8pm?", TODAY, None)["time"], "20:00")
        self.assertIsNone(plan_watch.make_draft("Asha", "how are you", TODAY, boom))

    def test_dates_and_times(self):
        self.assertEqual(plan_watch.resolve_date("tomorrow", TODAY), "2026-12-07")
        self.assertEqual(plan_watch.resolve_date("friday", TODAY), "2026-12-11")
        self.assertEqual(plan_watch.resolve_date("2026-12-25", TODAY), "2026-12-25")
        self.assertEqual(plan_watch.resolve_date("whenever", TODAY), "")
        self.assertEqual(plan_watch.local_time("at 5:30 pm"), "17:30")
        self.assertEqual(plan_watch.local_time("12am sharp"), "00:00")
        self.assertEqual(plan_watch.local_time("at 17:45"), "17:45")

    def test_drafts_dedupe_expire_and_change_status(self):
        draft = {"title": "t", "date": "", "time": "", "say": "s"}
        drafts, new = plan_watch.add([], "A", "come at 5pm", draft, 1000.0)
        self.assertEqual(new["status"], "new")
        drafts, again = plan_watch.add(drafts, "A", "come at 5pm", draft, 1010.0)
        self.assertIsNone(again)
        self.assertEqual(len(plan_watch.waiting(drafts, 1020.0)), 1)
        self.assertEqual(plan_watch.waiting(drafts, 1000.0 + plan_watch.KEEP_S + 1), [])
        self.assertTrue(plan_watch.set_status(drafts, new["id"], "dismissed"))
        self.assertIsNone(plan_watch.set_status(drafts, new["id"], "added"))
        self.assertEqual(plan_watch.waiting(drafts, 1020.0), [])

    def test_the_todo_made_from_a_draft(self):
        item = plan_watch.item_payload({"title": "Meet Yash", "date": "", "time": "17:00"}, "2026-12-06", "2026-12-06T10:00:00")
        self.assertEqual((item["title"], item["dueDate"], item["dueTime"], item["isInbox"]), ("Meet Yash", "2026-12-06", "17:00", False))

    def test_drafts_survive_a_save_and_load(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"SAGE_DB_PATH": os.path.join(d, "t.db")}):
            self.assertEqual(plan_watch.load(), [])
            plan_watch.save([{"id": "x", "status": "new", "at": 1.0}])
            self.assertEqual(plan_watch.load()[0]["id"], "x")


if __name__ == "__main__":
    unittest.main()
