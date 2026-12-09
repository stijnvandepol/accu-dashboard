"""Calendar days in local time: summer time days have 92 and 100 quarters."""

import unittest
from datetime import datetime

import fixture_adapter  # noqa: F401  (puts app/ on the path)
from planner.timeutil import QUARTER_MS, AmsterdamFallback, format_minute, get_tz, local_day, local_hour, parse_minute


def quarters(day, tz):
    begin = int(datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=tz).timestamp() * 1000)
    found, t = [], begin - 4 * 3_600_000
    while t < begin + 30 * 3_600_000:
        if local_day(t, tz) == day:
            found.append(t)
        t += QUARTER_MS
    return found


class SummerTime(unittest.TestCase):
    def test_aantal_quarters(self):
        tz = get_tz('Europe/Amsterdam')
        self.assertEqual(len(quarters('2027-03-28', tz)), 92)
        self.assertEqual(len(quarters('2026-10-25', tz)), 100)
        self.assertEqual(len(quarters('2026-12-09', tz)), 96)

    def test_local_hours(self):
        tz = get_tz('Europe/Amsterdam')
        # 2026-10-25: 01:00 UTC is 02:00 local winter time; 00:30 UTC is 02:30 summer time
        self.assertEqual(local_hour(parse_minute('2026-10-25T00:30'), tz), 2)
        self.assertEqual(local_hour(parse_minute('2026-10-25T01:30'), tz), 2)
        self.assertEqual(format_minute(parse_minute('2026-10-25T01:30')), '2026-10-25T01:30')

    def test_fallback_without_tz_database(self):
        tz = AmsterdamFallback()
        self.assertEqual(len(quarters('2027-03-28', tz)), 92)
        self.assertEqual(len(quarters('2026-10-25', tz)), 100)


if __name__ == '__main__':
    unittest.main()
