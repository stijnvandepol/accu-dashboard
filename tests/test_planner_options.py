"""Options that are not in the reference script: off by default, and they do what they say when turned on."""

import dataclasses
import unittest

import fixture_adapter as fa
from planner import core


def plan(name, **options):
    inp = fa.plan_input(fa.load(name))
    return core.make_plan(dataclasses.replace(inp, config=dataclasses.replace(inp.config, **options)))


def spread(values):
    return max(values) - min(values)


class ForecastTrust(unittest.TestCase):
    def test_pulls_towards_the_mean(self):
        trusted = core._trusted_forecast({0: 0.1, 1: 0.3}, 0.5)
        self.assertAlmostEqual(trusted[0], 0.15)
        self.assertAlmostEqual(trusted[1], 0.25)
        self.assertEqual(core._trusted_forecast({0: 0.1, 1: 0.3}, 1), {0: 0.1, 1: 0.3})

    def test_only_predicted_prices_change(self):
        name = next(n for n in fa.names() if plan(n).known_quarters < len(plan(n).rows))
        full, half = plan(name), plan(name, forecast_trust=0.5)
        known = full.known_quarters
        price = 4  # column of the buy price in a plan row
        self.assertEqual([r[price] for r in full.rows[:known]], [r[price] for r in half.rows[:known]])
        self.assertLess(spread([r[price] for r in half.rows[known:]]), spread([r[price] for r in full.rows[known:]]))


class FeedInCost(unittest.TestCase):
    """After net metering ends, exporting earns the market price minus what the supplier charges."""

    def slots(self, name, **options):
        inp = fa.plan_input(fa.load(name))
        cfg = dataclasses.replace(inp.config, **options)
        inp = dataclasses.replace(inp, config=cfg)
        return core.build_slots(inp, inp.now_ms // core.QUARTER_MS * core.QUARTER_MS)[0]

    def test_lowers_the_sell_price_after_net_metering(self):
        name = fa.names()[0]
        ended = {'net_metering_until': '2020-01-01T00:00:00+01:00'}
        without, with_cost = self.slots(name, **ended), self.slots(name, **ended, feed_in_cost=0.10)
        for a, b in zip(without, with_cost, strict=True):
            self.assertAlmostEqual(a.sell - b.sell, 0.10)
            self.assertEqual(a.buy, b.buy)

    def test_no_effect_while_net_metering_applies(self):
        name = fa.names()[0]
        still = {'net_metering_until': '2099-01-01T00:00:00+01:00'}
        self.assertEqual(
            [s.sell for s in self.slots(name, **still)], [s.sell for s in self.slots(name, **still, feed_in_cost=0.10)]
        )


class Caution(unittest.TestCase):
    def test_less_sun_and_more_consumption_except_now(self):
        name = fa.names()[0]
        normal, careful = plan(name), plan(name, caution=0.5)
        self.assertEqual(normal.consumption_w[0], careful.consumption_w[0])  # the running quarter is measured
        self.assertEqual(normal.solar_forecast_w[0], careful.solar_forecast_w[0])
        self.assertAlmostEqual(sum(careful.consumption_w[1:]) / sum(normal.consumption_w[1:]), 1.05, places=2)
        if sum(normal.solar_forecast_w[1:]):
            self.assertAlmostEqual(sum(careful.solar_forecast_w[1:]) / sum(normal.solar_forecast_w[1:]), 0.85, places=2)
        self.assertGreaterEqual(careful.costs['plan'], normal.costs['plan'])


class ChargeTaper(unittest.TestCase):
    def optimizer(self, **options):
        inp = fa.plan_input(fa.load(fa.names()[0]))
        cfg = dataclasses.replace(inp.config, **options)
        slots = [core._Slot(0, 0.2, 0.2, False)]
        return core._Optimizer(slots, core._fleet(inp), cfg, 0.9)

    def test_off_by_default(self):
        o = self.optimizer()
        self.assertEqual(o.max_charge_kwh(o.e_max - 0.01), o.max_kwh)

    def test_power_drops_to_a_quarter_when_full(self):
        o = self.optimizer(charge_taper_from_pct=90)
        self.assertEqual(o.max_charge_kwh(o.taper_from), o.max_kwh)
        halfway = (o.taper_from + o.e_max) / 2
        self.assertAlmostEqual(o.max_charge_kwh(halfway), o.max_kwh * 0.625)
        self.assertAlmostEqual(o.max_charge_kwh(o.e_max), o.max_kwh * 0.25)


class SolarPerQuarter(unittest.TestCase):
    HOUR = 3_600_000
    BY_HOUR = {0: 0, 3_600_000: 400, 7_200_000: 800}

    def at(self, minutes, interpolate=True):
        return core._Irradiance(self.BY_HOUR, interpolate).at(minutes * 60_000)

    def test_off_by_default_one_value_per_hour(self):
        self.assertEqual([self.at(m, False) for m in (60, 75, 90, 105)], [400, 400, 400, 400])

    def test_quarters_follow_the_slope(self):
        quarters = [self.at(m) for m in (60, 75, 90, 105)]
        self.assertEqual(quarters, [250, 350, 450, 550])
        self.assertEqual(sum(quarters) / 4, 400)  # the hour keeps its average on a straight slope

    def test_edge_of_the_data_keeps_the_hour_value(self):
        self.assertEqual(self.at(0), 0)  # no hour before: nothing to interpolate with
        self.assertEqual(self.at(165), 800)  # no hour after
        self.assertEqual(self.at(600), 0)  # unknown hour

    def test_changes_the_forecast_but_not_the_total_much(self):
        name = next(n for n in fa.names() if sum(plan(n).solar_forecast_w) > 0)
        hourly, smooth = plan(name).solar_forecast_w, plan(name, solar_per_quarter=True).solar_forecast_w
        self.assertNotEqual(hourly[1:], smooth[1:])
        self.assertAlmostEqual(sum(smooth) / sum(hourly), 1, delta=0.1)


if __name__ == '__main__':
    unittest.main()
