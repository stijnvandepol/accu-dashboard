"""Calendar days in local time: summer time days have 92 and 100 quarters."""

import unittest
from datetime import datetime

import fixture_adapter  # noqa: F401  (puts app/ on the path)
from planner.tijd import KW_MS, day_str, get_tz, iso_min, local_hour, parse_min


def kwartieren(dag, tz):
    begin = int(datetime.strptime(dag, '%Y-%m-%d').replace(tzinfo=tz).timestamp() * 1000)
    uit, t = [], begin - 4 * 3600000
    while t < begin + 30 * 3600000:
        if day_str(t, tz) == dag:
            uit.append(t)
        t += KW_MS
    return uit


class Zomertijd(unittest.TestCase):
    def test_aantal_kwartieren(self):
        tz = get_tz('Europe/Amsterdam')
        self.assertEqual(len(kwartieren('2027-03-28', tz)), 92)
        self.assertEqual(len(kwartieren('2026-10-25', tz)), 100)
        self.assertEqual(len(kwartieren('2026-12-09', tz)), 96)

    def test_lokale_uren(self):
        tz = get_tz('Europe/Amsterdam')
        # 2026-10-25: 01:00 UTC is 02:00 local winter time; 00:30 UTC is 02:30 summer time
        self.assertEqual(local_hour(parse_min('2026-10-25T00:30'), tz), 2)
        self.assertEqual(local_hour(parse_min('2026-10-25T01:30'), tz), 2)
        self.assertEqual(iso_min(parse_min('2026-10-25T01:30')), '2026-10-25T01:30')

    def test_terugval_zonder_tzdata(self):
        from planner.tijd import _Amsterdam
        tz = _Amsterdam()
        self.assertEqual(len(kwartieren('2027-03-28', tz)), 92)
        self.assertEqual(len(kwartieren('2026-10-25', tz)), 100)


if __name__ == '__main__':
    unittest.main()
