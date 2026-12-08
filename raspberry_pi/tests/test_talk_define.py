import unittest

import talk_ask


class Define(unittest.TestCase):
    def test_general_with_app_words(self):
        for t in ("What is the meaning of a task manager?", "what is a reminder", "define an alarm",
                  "what's the definition of a calendar", "explain a habit"):
            self.assertTrue(talk_ask.is_definition(t), t)

    def test_own_data_stays(self):
        for t in ("what are my tasks", "what is due today", "what's next", "what is the task for tomorrow",
                  "what is on my calendar", "what tasks are left"):
            self.assertFalse(talk_ask.is_definition(t), t)


class Route(unittest.TestCase):
    def test_reaches_ask(self):
        import talk_api
        r = talk_api.understand("What is the meaning of a task manager?")
        self.assertEqual((r.get("command") or {}).get("intent"), "ask", r)


if __name__ == "__main__":
    unittest.main()
