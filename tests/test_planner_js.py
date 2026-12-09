"""The Python planner must decide like the JavaScript planner (fixtures in tests/fixtures/js_planner)."""

import unittest

import fixture_adapter as fa
from planner.kern import make_plan


class PlannerKomtOvereenMetJavaScript(unittest.TestCase):
    pass


def _maak(naam):
    def test(self):
        fx = fa.laad(naam)
        res = make_plan(fa.plan_input(fx))
        js, py = fx['uitvoer']['plan']['regels'], res.regels
        self.assertEqual(len(js), len(py), 'aantal kwartieren in het plan')
        # same action in every quarter of the first 4 hours
        for a, b in zip(js[:16], py[:16]):
            self.assertEqual(a[1], b[1], f'actie om {a[0]}')
        # at least 97% the same action over the whole plan
        gelijk = sum(1 for a, b in zip(js, py) if a[1] == b[1]) / len(js)
        self.assertGreaterEqual(gelijk, 0.97)
        # prices within 0.5%, accu percentages within 0.5 point
        for a, b in zip(js, py):
            self.assertLessEqual(abs(a[4] - b[4]), abs(a[4]) * 0.005 + 1e-12, f'prijs om {a[0]}')
            self.assertLessEqual(abs(a[3] - b[3]), 0.5, f'accu % om {a[0]}')
        self.assertEqual(fx['uitvoer']['plan']['actie'], res.actie)
        self.assertAlmostEqual(fx['uitvoer']['plan']['eta'], round(res.eta, 3), places=3)
        self.assertAlmostEqual(fx['uitvoer']['plan']['pvFactor'], round(res.pv_factor, 2), places=2)
        # exactly the same commands
        self.assertEqual(fa.js_kaarten(fx), fa.als_kaarten(res.opdrachten))
    return test


for _naam in fa.namen():
    setattr(PlannerKomtOvereenMetJavaScript, 'test_' + _naam, _maak(_naam))

if __name__ == '__main__':
    unittest.main()
