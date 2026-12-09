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


if __name__ == '__main__':
    unittest.main()
