"""Solar learning: per hour, sun above the horizon only, nonsense dropped, a weighted median, 3 days before it starts."""

import unittest
from dataclasses import replace

from planner.config import BatteryConfig, PlannerConfig, battery_name
from planner.core import _Irradiance, calibrate_solar_robust
from planner.timeutil import HOUR_MS, QUARTER_MS, format_minute, parse_minute, sun_elevation

CFG = PlannerConfig(pv_kwp=4, pv_factor_start=6.75)  # start factor 3.2
DAY0 = parse_minute('2026-06-01T00:00')


def log_and_irradiance(days: int, factor: float = 5.0, spoil=None):
    """A clear summer day per day: 600 W/m2 from 6:00 to 18:00 UTC, solar = factor x irradiance."""
    rows, by_hour = [], {}
    for d in range(days):
        for q in range(96):
            ms = DAY0 + d * 24 * HOUR_MS + q * QUARTER_MS
            hour = ms // HOUR_MS * HOUR_MS
            g = 600 if 6 <= (ms - DAY0) // HOUR_MS % 24 < 18 else 0
            by_hour[hour] = g
            pv = g * factor
            if spoil:
                pv = spoil(ms, pv)
            rows.append([format_minute(ms), 0, pv, 50])
    return rows, _Irradiance(by_hour)


class SunHeight(unittest.TestCase):
    def test_day_and_night(self):
        self.assertGreater(sun_elevation(DAY0 + 11 * HOUR_MS, 52.1, 5.2), 50)
        self.assertLess(sun_elevation(DAY0 + 0 * HOUR_MS, 52.1, 5.2), 0)


class Calibration(unittest.TestCase):
    def test_nothing_is_learned_before_three_days(self):
        rows, g = log_and_irradiance(2)
        self.assertEqual(calibrate_solar_robust(rows, g, CFG)[0], 3.2)

    def test_learns_the_factor_after_three_days(self):
        rows, g = log_and_irradiance(3)
        factor, points = calibrate_solar_robust(rows, g, CFG)
        self.assertAlmostEqual(factor, 5.0, places=2)
        self.assertGreaterEqual(points, 12)

    def test_odd_hours_and_night_nonsense_do_not_move_it(self):
        def spoil(ms, pv):
            hour = (ms - DAY0) // HOUR_MS % 24
            if hour in (1, 2):  # the inverter reports rubbish at night
                return 3000
            if hour == 12:  # one wild hour each day, over 1.2 x 4 kWp
                return 9000
            if hour == 13:  # and one hour of half the output
                return pv / 2
            return pv

        rows, g = log_and_irradiance(5, spoil=spoil)
        self.assertAlmostEqual(calibrate_solar_robust(rows, g, CFG)[0], 5.0, places=2)

    def test_the_median_is_weighted_by_yield(self):
        def spoil(ms, pv):  # two hours a day at a tenth of the output must not pull it down
            return pv / 10 if (ms - DAY0) // HOUR_MS % 24 in (8, 9) else pv

        rows, g = log_and_irradiance(4, spoil=spoil)
        self.assertAlmostEqual(calibrate_solar_robust(rows, g, CFG)[0], 5.0, places=2)

    def test_only_the_last_14_days_count(self):
        old, _ = log_and_irradiance(5, factor=9.0)  # the first 5 days read 9, the next 15 read 4
        rows, g = log_and_irradiance(20, factor=4.0)
        rows[: len(old)] = old
        self.assertAlmostEqual(calibrate_solar_robust(rows, g, CFG)[0], 4.0, places=2)

    def test_the_factor_stays_within_its_limits(self):
        rows, g = log_and_irradiance(4, factor=40.0)
        self.assertEqual(calibrate_solar_robust(rows, g, replace(CFG, pv_kwp=0))[0], 12)


class BatteryNames(unittest.TestCase):
    def test_case_does_not_matter_and_aliases_apply(self):
        cfg = replace(
            PlannerConfig(), batteries=(BatteryConfig('venus1', 12),), battery_aliases={'thuisaccu': 'venus1'}
        )
        for sent in ('venus1', 'Venus1', ' VENUS1 ', 'Thuisaccu'):
            self.assertEqual(battery_name(cfg, sent), 'venus1', sent)
        self.assertIsNone(battery_name(cfg, 'venus2'))
        self.assertIsNone(battery_name(cfg, None))


if __name__ == '__main__':
    unittest.main()
