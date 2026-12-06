import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import voice_stt  # noqa: E402


class TextTests(unittest.TestCase):
    def test_silence_hallucinations_are_noise(self):
        for t in ("Thank you.", " you ", "", "Thanks for watching!"):
            self.assertTrue(voice_stt.is_noise(t), t)
        self.assertFalse(voice_stt.is_noise("Sage, set a timer for 5 minutes."))

    def test_its_own_old_hint_is_noise(self):
        self.assertTrue(voice_stt.is_noise("Sage, set an alarm for 7:30 AM."))
        self.assertTrue(voice_stt.is_noise("Sage, set a timer for 10 minutes."))


if __name__ == "__main__":
    unittest.main()
