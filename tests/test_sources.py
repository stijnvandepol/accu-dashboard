"""Sources wait after a failure instead of asking again every quarter, and report their state."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from planner import sources
from planner.config import PlannerConfig
from planner.core import PlanInput, build_slots
from planner.timeutil import HOUR_MS, format_minute, parse_iso

FIXTURES = Path(__file__).parent / 'fixtures' / 'sources'

MINUTE = 60_000


class MemoryCache(dict):
    def set(self, key, value):
        self[key] = value


class Backoff(unittest.TestCase):
    def setUp(self):
        self.cache = MemoryCache()
        self.calls = 0

    def failing(self):
        self.calls += 1
        raise OSError('offline')

    def attempt(self, now_ms, request=None):
        with mock.patch.object(sources.log, 'warning'):
            try:
                return sources._fetch('test', now_ms, self.cache, request or self.failing)
            except sources.SourceUnavailable:
                return None

    def test_waits_longer_after_each_failure(self):
        now = 0
        for expected_wait in (5, 10, 20, 40, 60, 60):
            self.attempt(now)
            state = self.cache[sources.STATUS_KEY]['test']
            self.assertEqual((state['retry_at'] - now) // MINUTE, expected_wait)
            calls = self.calls
            self.attempt(state['retry_at'] - 1)  # still waiting: no request
            self.assertEqual(self.calls, calls)
            now = state['retry_at']
        self.assertEqual(state['failures'], 6)
        self.assertIn('OSError: offline', state['error'])

    def test_success_resets(self):
        self.attempt(0)
        self.assertEqual(self.attempt(HOUR_MS, lambda: 42), 42)
        self.assertEqual(self.cache[sources.STATUS_KEY]['test'], {'ok_at': HOUR_MS, 'failures': 0})

    def test_irradiance_falls_back_to_cache(self):
        cfg = mock.Mock(latitude=52, longitude=5, roof_tilt=30, roof_azimuth=0)
        self.cache['source_irradiance'] = {'t': 0, 'd': {'3600000': 100}}
        with (
            mock.patch.object(sources, '_get_json', side_effect=OSError('offline')),
            mock.patch.object(sources.log, 'warning'),
        ):
            self.assertEqual(sources.irradiance(4 * HOUR_MS, cfg, self.cache), {3600000: 100})
            sources.irradiance(4 * HOUR_MS + MINUTE, cfg, self.cache)
        self.assertEqual(self.cache[sources.STATUS_KEY]['open-meteo']['failures'], 1)  # second call waited


if __name__ == '__main__':
    unittest.main()


class PriceSources(unittest.TestCase):
    """Every source gives the same thing: quarter prices with buy and sell known."""

    NOW = parse_iso('2026-12-09T09:10:00Z')  # 10:10 local time, before tomorrow's prices are published

    def setUp(self):
        self.cache = MemoryCache()
        self.answer = json.loads((FIXTURES / 'energyzero_2026-12-09.json').read_text(encoding='utf-8'))

    def energyzero(self, cfg, now=None, answer=None):
        with mock.patch.object(sources, '_get_json', return_value=answer or self.answer) as get:
            return sources.prices(now or self.NOW, cfg, self.cache), get

    def test_energyzero_hours_become_quarters_with_the_profile_on_top(self):
        cfg = replace(PlannerConfig(), price_source='energyzero', price_markup=0.02, price_energy_tax=0.11)
        prices, get = self.energyzero(cfg)
        self.assertEqual(len(prices), 96)
        self.assertEqual(get.call_count, 1)  # tomorrow is not asked before 13:00
        self.assertIn('fromDate=2026-12-08T23%3A00%3A00Z&tillDate=2026-12-09T22%3A59%3A00Z', get.call_args[0][0])
        first, second_hour = prices[0], prices[4]
        self.assertEqual((first.start_ms, first.market), (parse_iso('2026-12-08T23:00:00Z'), 0.19612))
        self.assertEqual([p.market for p in prices[:4]], [0.19612] * 4)
        self.assertEqual(second_hour.start_ms - first.start_ms, HOUR_MS)
        self.assertAlmostEqual(first.buy, 0.19612 * 1.21 + 0.02 + 0.11)
        self.assertIsNone(first.feed_in)

    def test_energyzero_is_cached_apart_and_follows_a_changed_markup(self):
        cfg = replace(PlannerConfig(), price_source='energyzero')
        self.energyzero(cfg)
        self.assertNotIn('source_prices', self.cache)  # Frank's cache is not touched
        with mock.patch.object(sources, '_get_json', side_effect=AssertionError('asked again')):
            again = sources.prices(self.NOW + HOUR_MS, replace(cfg, price_markup=0.05), self.cache)
        self.assertAlmostEqual(again[0].markup, 0.05)  # the stored market price, the markup of now
        self.assertEqual(sources.prices(self.NOW, PlannerConfig(), self.cache, fetch=False), [])  # Frank: nothing

    def test_energyzero_unreachable_gives_no_prices_and_waits(self):
        cfg = replace(PlannerConfig(), price_source='energyzero')
        with (
            mock.patch.object(sources, '_get_json', side_effect=OSError('offline')),
            mock.patch.object(sources.log, 'warning'),
        ):
            self.assertEqual(sources.prices(self.NOW, cfg, self.cache), [])
        self.assertEqual(self.cache[sources.STATUS_KEY]['energyzero']['failures'], 1)

    def test_days_with_a_clock_change(self):
        """23 and 25 hours: the asked period follows local midnight and a short day still counts as complete."""
        cfg = replace(PlannerConfig(), price_source='energyzero')
        for day, start, hours in (
            ('2027-03-28', '2027-03-27T23:00:00Z', 23),
            ('2027-10-31', '2027-10-30T22:00:00Z', 25),
        ):
            with self.subTest(day):
                self.cache.clear()
                begin = parse_iso(start)
                answer = {
                    'Prices': [
                        {'readingDate': format_minute(begin + h * HOUR_MS) + ':00Z', 'price': 0.1} for h in range(hours)
                    ]
                }
                prices, get = self.energyzero(cfg, begin + 2 * HOUR_MS, answer)
                self.assertEqual(len(prices), hours * 4)
                self.assertIn('fromDate=' + start.replace(':', '%3A'), get.call_args[0][0])
                with mock.patch.object(sources, '_get_json', side_effect=AssertionError('asked again')):
                    sources.prices(begin + 3 * HOUR_MS, cfg, self.cache)  # complete: not fetched again
                fixed = sources.price_records(begin + 2 * HOUR_MS, replace(cfg, price_source='vast'), self.cache)
                self.assertEqual(len(fixed[day]), hours * 4)

    def test_fixed_tariff_needs_no_source_and_no_forecast(self):
        cfg = replace(PlannerConfig(), price_source='vast', fixed_price=0.30, fixed_feed_in=0.06)
        with mock.patch.object(sources, '_get_json', side_effect=AssertionError('asked')):
            prices = sources.prices(self.NOW, cfg, self.cache)
            self.assertIsNone(sources.forecast(self.NOW, cfg, self.cache))
        self.assertEqual({(p.buy, p.feed_in) for p in prices}, {(0.30, 0.06)})
        last = self.NOW // (15 * MINUTE) * (15 * MINUTE) + cfg.horizon_hours * HOUR_MS - 15 * MINUTE
        self.assertEqual(prices[-1].start_ms, last)  # exactly the planning horizon, not further
        self.assertEqual(prices[1].start_ms - prices[0].start_ms, 15 * MINUTE)

    def test_day_night_tariff(self):
        cfg = replace(PlannerConfig(), price_source='vast', fixed_price=0.30, fixed_price_night=0.22)
        wednesday = parse_iso('2026-12-09T00:00:00Z')  # local time is one hour ahead of UTC in winter
        by_hour = {}
        for p in sources.prices(wednesday, cfg, self.cache):
            local = (p.start_ms - wednesday) // HOUR_MS + 1
            by_hour.setdefault(local, p.buy)
        self.assertEqual((by_hour[6], by_hour[7], by_hour[22], by_hour[23]), (0.22, 0.30, 0.30, 0.22))
        saturday = parse_iso('2026-12-12T10:00:00Z')
        self.assertEqual({p.buy for p in sources.prices(saturday, cfg, self.cache)[:8]}, {0.22})  # weekend: night
        flat = replace(cfg, fixed_price_night=0)
        self.assertEqual({p.buy for p in sources.prices(wednesday, flat, self.cache)}, {0.30})

    def test_fixed_tariff_in_the_plan(self):
        """Buy is the fixed price; export is worth the buy price under net metering and the feed-in price after."""
        for until, sell in (('2030-01-01T00:00:00+01:00', 0.30), ('2026-01-01T00:00:00+01:00', 0.06 - 0.01)):
            cfg = replace(
                PlannerConfig(), price_source='vast', fixed_price=0.30, fixed_feed_in=0.06, feed_in_cost=0.01,
                net_metering_until=until,
            )  # fmt: skip
            inp = PlanInput(self.NOW, cfg, sources.prices(self.NOW, cfg, self.cache), None, {}, [], [], [], None, [], 0)
            slots, known = build_slots(inp, self.NOW // (15 * MINUTE) * (15 * MINUTE))
            self.assertEqual((known, len(slots)), (cfg.horizon_hours * 4, cfg.horizon_hours * 4))
            self.assertEqual({(s.buy, round(s.sell, 6)) for s in slots}, {(0.30, round(sell, 6))})

    def test_frank_is_unchanged(self):
        quarter = {'from': '2026-12-08T23:00:00.000Z', 'marketPrice': 0.2, 'marketPriceTax': 0.042,
                   'sourcingMarkupPrice': 0.018, 'energyTaxPrice': 0.11}  # fmt: skip
        with mock.patch.object(
            sources, '_post_json', return_value={'data': {'marketPrices': {'electricityPrices': [quarter] * 96}}}
        ):
            prices = sources.prices(self.NOW, PlannerConfig(), self.cache)
        self.assertEqual(
            (len(prices), prices[0].markup, prices[0].energy_tax, prices[0].market_vat), (96, 0.018, 0.11, 0.042)
        )
        self.assertEqual(len(self.cache['source_prices']['2026-12-09']), 96)
