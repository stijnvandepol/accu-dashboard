"""Preheat advice: the rule of the reference script Klimaat-Regelaar.js, as part of the answer."""

import os
import tempfile
import unittest
from dataclasses import replace
from unittest import mock

import fixture_adapter as fa

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import ingest  # noqa: E402
import storage  # noqa: E402
from planner import advice, control, settings, sources  # noqa: E402
from planner.timeutil import QUARTER_MS, format_minute, parse_minute  # noqa: E402
from test_control import ServerCase, offline, step_request  # noqa: E402

START = parse_minute('2026-12-09T09:30')


def rows(prices: list[float], action: str = 'AUTO') -> list[list]:
    return [[format_minute(START + i * QUARTER_MS), action, 0, 50, p, 400, 0] for i, p in enumerate(prices)]


class Preheat(unittest.TestCase):
    def degrees(self, prices: list[float], action: str = 'AUTO') -> float | None:
        found = advice.preheat(rows(prices, action), START)
        return found[0]['graden'] if found else None

    def test_cheap_now_and_more_expensive_soon(self):
        cheap_then_peak = [0.20] * 4 + [0.26] * 12 + [0.30] * 32
        self.assertEqual(self.degrees(cheap_then_peak), 1.0)  # +30% within 3 hours
        self.assertEqual(self.degrees([0.20] * 4 + [0.31] * 44), 1.5)  # +55%: stronger
        found = advice.preheat(rows(cheap_then_peak), START)[0]
        self.assertEqual((found['soort'], found['tot']), ('voorverwarmen', '2026-12-09T09:45:00Z'))
        self.assertIn('30% duurder', found['reden'])

    def test_no_advice(self):
        self.assertIsNone(self.degrees([0.20] * 4 + [0.24] * 44))  # +20% is not worth it
        self.assertIsNone(self.degrees([0.20] * 16 + [0.40] * 32))  # the peak is more than 3 hours away
        self.assertIsNone(self.degrees([0.30] * 4 + [0.40] * 8 + [0.10] * 36))  # now is not a cheap quarter
        self.assertIsNone(self.degrees([0.20] * 4 + [0.31] * 44, 'ONTLADEN'))  # the batteries feed the house
        self.assertIsNone(self.degrees([0.20, 0.40, 0.40]))  # too little plan to judge
        self.assertEqual(advice.preheat(rows([0.20] * 4 + [0.31] * 44), START - QUARTER_MS), [])  # not this plan

    def test_free_power(self):
        self.assertEqual(self.degrees([-0.01] + [0.0] * 47), 1.5)


class InTheAnswer(ServerCase):
    def answer(self, fixture: dict, on: bool) -> dict:
        self.prepare(fixture)
        now = fa.parse_iso(fixture['invoer']['nu'])
        with storage.db() as con:
            profile = replace(settings.read_profile(con, storage.kv_lees), heating_advice=on)
            storage.kv_zet(con, settings.PROFILE_KEY, settings.to_dict(profile))
        with (
            offline(),
            mock.patch.object(control, '_now_ms', return_value=now),
            mock.patch.object(sources.log, 'warning'),
        ):
            return ingest.api_stap(step_request(fixture))

    def test_off_by_default_and_never_touches_the_commands(self):
        fixture = fa.load('winter_avondpiek_middag')
        preheat = {'soort': 'voorverwarmen', 'graden': 1.0}
        with mock.patch.object(advice, 'preheat', return_value=[preheat]) as rule:
            off, on = self.answer(fixture, False), self.answer(fixture, True)
        self.assertEqual((off['adviezen'], on['adviezen']), ([], [preheat]))
        self.assertEqual((on['opdrachten'], on['plan']), (off['opdrachten'], off['plan']))
        plan, quarter = rule.call_args[0]
        self.assertEqual((plan, quarter), (on['plan'], parse_minute(on['plan'][0][0])))  # judged on this plan, from now


if __name__ == '__main__':
    unittest.main()
