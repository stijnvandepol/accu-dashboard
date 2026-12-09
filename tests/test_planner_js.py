"""The Python planner must decide like the JavaScript planner on every fixture in tests/fixtures/js_planner.

Requirements (docs/OPDRACHT.md, phase 1): the same action in every quarter of the first 4 hours, at least 97%
the same over the whole plan, prices and battery percentages within 0.5%, exactly the same commands."""

import unittest

import fixture_adapter as fa
from planner.core import make_plan

MIN_SAME = 0.97
PRICE_TOLERANCE = 0.005  # relative
SOC_TOLERANCE = 0.5  # percentage points


class PlannerMatchesJavaScript(unittest.TestCase):
    def test_fixtures(self):
        for name in fa.names():
            with self.subTest(name):
                fixture = fa.load(name)
                result = make_plan(fa.plan_input(fixture))
                self.assert_matches(fixture, result)

    def assert_matches(self, fixture, result):
        expected = fixture['uitvoer']['plan']
        js, py = expected['regels'], result.rows
        self.assertEqual(len(js), len(py), 'number of quarters')
        for a, b in zip(js[: fa.FIRST_HOURS], py[: fa.FIRST_HOURS], strict=True):
            self.assertEqual(a[1], b[1], f'action at {a[0]}')
        same = sum(a[1] == b[1] for a, b in zip(js, py, strict=True)) / len(js)
        self.assertGreaterEqual(same, MIN_SAME)
        for a, b in zip(js, py, strict=True):
            self.assertLessEqual(abs(a[4] - b[4]), abs(a[4]) * PRICE_TOLERANCE + 1e-12, f'price at {a[0]}')
            self.assertLessEqual(abs(a[3] - b[3]), SOC_TOLERANCE, f'battery % at {a[0]}')
        self.assertEqual(expected['actie'], result.action)
        self.assertAlmostEqual(expected['eta'], result.efficiency, places=3)
        self.assertAlmostEqual(expected['pvFactor'], result.pv_factor, places=2)
        self.assertEqual(fa.js_cards(fixture), fa.as_cards(result.commands))


if __name__ == '__main__':
    unittest.main()
