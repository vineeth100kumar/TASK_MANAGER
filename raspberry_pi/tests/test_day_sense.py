"""Tests for day_sense.py: the state Herald will one day obey, replayed over scripted days.

    cd raspberry_pi && python -m unittest discover -s tests -p 'test_day_sense*'
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from day_sense import DaySense  # noqa: E402

H = 3600.0
DAY = 1_000_000_000.0   # an arbitrary midnight; only differences matter


def at(h, m=0):
    return DAY + h * H + m * 60


def minute(h, m=0):
    return h * 60 + m


class Replay(unittest.TestCase):
    def sense(self, home_h=18):   # a negative hour is the evening before
        d = DaySense()
        d.arrived(at(home_h))
        return d

    def state(self, d, h, m=0, **kw):
        return d.evaluate(minute(h, m), at(h, m), **kw)["state"]

    def test_away_is_out(self):
        self.assertEqual(self.state(DaySense(), 12), "out")

    def test_first_minutes_home_are_settling_then_active(self):
        d = self.sense(18)
        self.assertEqual(self.state(d, 18, 1), "settling")
        self.assertEqual(self.state(d, 18, 10), "active")

    def test_three_am_sleeper_falls_asleep_without_good_night(self):
        d = self.sense(-6)
        d.battery(60, at(1, 0))
        d.activity(at(1, 0))
        d.battery(62, at(1, 5))                       # on the charger
        self.assertEqual(self.state(d, 1, 10), "winding")    # late, settled, charging
        self.assertEqual(self.state(d, 1, 40), "winding")    # 40 min idle: 65 points on the cautious default window
        self.assertEqual(self.state(d, 2, 10), "asleep")     # an hour idle: 75
        learned = (minute(1, 0), minute(9, 0))
        self.assertEqual(d.evaluate(minute(1, 40), at(1, 40), window=learned)["state"], "asleep")

    def test_a_3_am_night_is_caught_before_anything_is_learned(self):
        d = self.sense(-6)
        d.activity(at(3, 0))
        d.battery(60, at(3, 0))
        d.battery(61, at(3, 5))
        self.assertEqual(self.state(d, 4, 5), "asleep")     # an hour idle, charging, inside the wide default window

    def test_reading_at_four_pm_never_counts_as_sleep(self):
        d = self.sense(14)
        d.activity(at(14))
        d.battery(50, at(15))
        d.battery(55, at(15, 30))
        self.assertIn(self.state(d, 16, 30), ("active", "winding"))
        self.assertNotEqual(self.state(d, 16, 30), "asleep")

    def test_asleep_stays_asleep_until_you_do_something_then_wakes_then_active(self):
        d = self.sense(-6)
        w = (minute(1, 0), minute(9, 0))
        d.activity(at(0, 30))
        d.battery(60, at(1, 0))
        d.battery(61, at(1, 10))
        self.assertEqual(d.evaluate(minute(2), at(2), window=w)["state"], "asleep")
        self.assertEqual(d.evaluate(minute(4), at(4), window=w)["state"], "asleep")
        d.activity(at(7, 30))
        self.assertEqual(d.evaluate(minute(7, 31), at(7, 31), window=w)["state"], "waking")
        self.assertEqual(d.evaluate(minute(7, 40), at(7, 40), window=w)["state"], "waking")
        self.assertIn(d.evaluate(minute(8, 5), at(8, 5), window=w)["state"], ("active", "winding"))   # never straight back to asleep

    def test_good_night_is_asleep_at_once(self):
        d = self.sense(18)
        d.activity(at(22, 55))
        self.assertEqual(self.state(d, 23, asked_sleep=True), "asleep")

    def test_call_overrides_and_ends(self):
        d = self.sense(18)
        self.assertEqual(self.state(d, 19), "active")
        d.call(at(19, 10))
        self.assertEqual(self.state(d, 19, 5), "call")
        d.call(0.0)
        self.assertNotEqual(self.state(d, 19, 6), "call")

    def test_leaving_is_out_and_back_is_settling_again(self):
        d = self.sense(18)
        self.assertEqual(self.state(d, 19), "active")
        d.left()
        self.assertEqual(self.state(d, 19, 30), "out")
        d.arrived(at(21))
        self.assertEqual(self.state(d, 21, 1), "settling")

    def test_battery_falling_ends_charging(self):
        d = DaySense()
        d.battery(50, at(1))
        d.battery(55, at(1, 5))
        self.assertTrue(at(1, 6) < d._charging_until)
        d.battery(54, at(1, 10))
        self.assertEqual(d._charging_until, 0.0)

    def test_changes_are_recorded_with_reasons(self):
        d = self.sense(18)
        self.state(d, 18, 1)
        self.state(d, 18, 10)
        changes = d.view()["changes"]
        self.assertEqual([c["to"] for c in changes], ["settling", "active"])
        self.assertTrue(changes[-1]["why"])


if __name__ == "__main__":
    unittest.main()
