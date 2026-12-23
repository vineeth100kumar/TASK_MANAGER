"""Tests for day_rhythm.py (learned sleep window) and the trip-aware welcome helpers.

    cd raspberry_pi && python -m unittest discover -s tests -p 'test_day_rhythm*'
"""

import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SAGE_DB_PATH", str(Path(tempfile.mkdtemp()) / "test.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import day_rhythm as dr  # noqa: E402
import speaker  # noqa: E402


def dt(day, h, m=0):
    return datetime.datetime(2026, 12, day, h, m)


class Learning(unittest.TestCase):
    def nights(self, count, sleep_h=1, wake_h=9, start_day=1):
        n = []
        for i in range(count):
            n = dr.record_sleep(n, dt(start_day + i, 0 if sleep_h >= 24 else sleep_h, 0) + datetime.timedelta(days=1 if sleep_h < 12 else 0))
            n = dr.record_wake(n, dt(start_day + i + 1, wake_h))
        return n

    def test_no_window_before_5_nights(self):
        self.assertIsNone(dr.window(self.nights(4), dt(20, 22)))
        self.assertEqual(dr.label(self.nights(4), dt(20, 22)), "")

    def test_a_3_am_sleeper_gets_a_3_am_window(self):
        n = self.nights(7, sleep_h=3, wake_h=11)
        start, end = dr.window(n, dt(20, 22))
        self.assertEqual((start, end), (3 * 60, 11 * 60))
        self.assertEqual(dr.label(n, dt(20, 22)), "03:00 to 11:00")

    def test_a_run_of_later_nights_moves_the_window(self):
        n = self.nights(10, sleep_h=1)
        n += [x for x in self.nights(10, sleep_h=4, start_day=11)]
        n = n[-dr.KEEP:]
        early = dr.window(self.nights(10, sleep_h=1), dt(25, 22))[0]
        later = dr.window(n[-6:], dt(25, 22))[0]
        self.assertEqual(early, 60)
        self.assertEqual(later, 240)

    def test_first_sleep_and_last_wake_of_a_night_count(self):
        n = dr.record_sleep([], dt(5, 23, 30))
        n = dr.record_sleep(n, dt(6, 2, 0))               # same night: ignored
        n = dr.record_wake(n, dt(6, 6, 0))
        n = dr.record_wake(n, dt(6, 8, 30))
        self.assertEqual(n, [{"night": "2026-12-05", "sleep": 23 * 60 + 30, "wake": 1440 + 8 * 60 + 30}])

    def test_a_wake_in_the_afternoon_is_not_a_night_wake(self):
        n = dr.record_sleep([], dt(5, 23))
        self.assertEqual(dr.record_wake(n, dt(6, 15)), n)

    def test_storage_round_trip(self):
        n = self.nights(2)
        dr.save(n)
        self.assertEqual(dr.load(), n)


class Welcome(unittest.TestCase):
    def test_trip_buckets(self):
        self.assertEqual(speaker.trip_bucket(20 * 60), "quick")
        self.assertEqual(speaker.trip_bucket(2 * 3600), "")
        self.assertEqual(speaker.trip_bucket(7 * 3600), "long")
        self.assertEqual(speaker.trip_bucket(2 * 3600, trips_today=3), "again")


class FixedQuietHours(unittest.TestCase):
    def quiet(self, learned):
        sp = speaker.Speaker()
        sp.now = lambda: datetime.datetime(2026, 12, 23, 23, 30)      # inside 22:30 to 07:00
        with mock.patch.object(speaker.day_rhythm, "learned", return_value=learned), \
                mock.patch.object(sp, "day_view", return_value={"state": "active"}):
            return sp._quiet({**speaker.DEFAULTS}, kind="notice")

    def test_fixed_hours_hold_until_your_nights_are_learned(self):
        self.assertTrue(self.quiet(False))

    def test_fixed_hours_let_go_once_learned(self):
        self.assertFalse(self.quiet(True))


if __name__ == "__main__":
    unittest.main()


class ThatsWrong(unittest.TestCase):
    def test_a_wrongly_guessed_night_is_forgotten_and_you_are_awake(self):
        sp = speaker.Speaker()
        now = datetime.datetime(2026, 12, 23, 1, 30)
        sp.now = lambda: now
        dr.save(dr.record_sleep([], datetime.datetime(2026, 12, 22, 23, 30)))
        with mock.patch.object(speaker.day_sense, "view", return_value={"state": "asleep"}), \
                mock.patch.object(sp, "day_view", return_value={"state": "active"}), \
                mock.patch.object(speaker.day_sense, "activity") as activity:
            self.assertEqual(sp.day_wrong(), {"state": "active"})
        self.assertEqual(dr.load(), [])
        activity.assert_called_once()
