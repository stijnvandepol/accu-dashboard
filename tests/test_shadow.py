"""Shadow mode end to end: the packet Laadplanner.js posts -> own plan -> comparison. Offline: the price and
weather sources are seeded in the cache and the network is switched off."""

import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from unittest import mock

import fixture_adapter as fa

os.environ['DASHBOARD_DB'] = os.path.join(tempfile.mkdtemp(), 'test.db')
os.environ['DASHBOARD_TOKEN'] = 'test'
os.environ['DASHBOARD_SCHADUW'] = '0'  # tests call shadow.run themselves
import conf  # noqa: E402
import ingest  # noqa: E402
import storage  # noqa: E402
from planner import shadow, sources  # noqa: E402


def offline() -> ExitStack:
    stack = ExitStack()
    stack.enter_context(mock.patch.object(sources, '_post_json', side_effect=OSError('offline')))
    stack.enter_context(mock.patch.object(sources, '_get_json', side_effect=OSError('offline')))
    return stack


def run_shadow(packet):
    with offline():
        shadow.run(packet, storage.db, storage.kv_lees, storage.kv_zet, conf.LAT, conf.LON)


class Shadow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        with storage.db() as con:
            con.execute('DELETE FROM kwartier')
            con.execute('DELETE FROM shadow')
            con.execute("DELETE FROM kv WHERE k LIKE 'source_%'")

    def seed_sources(self, fixture):
        api, now = fixture['invoer']['api'], fa.parse_iso(fixture['invoer']['nu'])
        forecast = fa.price_forecast(api)
        with storage.db() as con:
            storage.kv_zet(
                con,
                'source_prices',
                {
                    k[len('frank:') :]: v['data']['marketPrices']['electricityPrices']
                    for k, v in api.items()
                    if k.startswith('frank:')
                },
            )
            storage.kv_zet(con, 'source_forecast', {'t': now if forecast else 0, 'p': forecast or []})
            storage.kv_zet(
                con, 'source_irradiance', {'t': now, 'd': {str(k): v for k, v in fa.irradiance(api).items()}}
            )

    def shadow_row(self):
        with storage.db() as con:
            return con.execute('SELECT * FROM shadow').fetchone()

    def test_same_decision_as_homey(self):
        for name in fa.names():
            with self.subTest(name):
                self.setUp()
                fixture, packet = fa.load(name), fa.load_ingest(name)
                if not packet.get('historie'):  # history is only sent in the first quarter of an hour
                    packet['historie'] = {'accu_log': fixture['invoer']['globals']['accu_log'], 'lp_log': []}
                ingest.verwerk(packet)
                self.seed_sources(fixture)
                run_shadow(packet)
                row = self.shadow_row()
                self.assertIsNone(row['error'])
                self.assertEqual(row['same_action'], 1)
                self.assertEqual(row['first_hours_same'], 1)
                self.assertEqual(row['plan_match_pct'], 100)
                self.assertEqual(row['planner_action'], fixture['uitvoer']['plan']['actie'])

    def test_no_prices_stores_error(self):
        packet = fa.load_ingest('winter_vlak_ochtend')
        packet['plan']['slots'] = [['2031-01-01T10:00', 'AUTO', 0, 50, 0.3, 0, 0, 0]]
        packet['status']['t'] = '2031-01-01T10:00:00Z'
        run_shadow(packet)
        row = self.shadow_row()
        self.assertEqual(row['error'], 'geen prijzen beschikbaar')
        self.assertIsNone(row['planner_action'])

    def test_summary(self):
        with storage.db() as con:
            summary = shadow.summary(con)
        self.assertEqual(summary['totals']['24h']['quarters'], 0)
        self.assertEqual(summary['differences'], [])


class Compare(unittest.TestCase):
    def test_difference_is_reported(self):
        result = shadow.compare([['t1', 'LADEN'], ['t2', 'AUTO']], [['t1', 'AUTO'], ['t2', 'AUTO']])
        self.assertEqual(result['same_action'], 0)
        self.assertEqual(result['differences'], [['t1', 'LADEN', 'AUTO']])
        self.assertEqual(result['plan_match_pct'], 50)

    def test_no_overlap(self):
        self.assertIsNone(shadow.compare([['t1', 'AUTO']], [['t2', 'AUTO']]))


class Worker(unittest.TestCase):
    def test_runs_newest_packet_and_skips_stale_ones(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        seen = []

        def job(packet):
            seen.append(packet)
            if packet == 1:
                started.set()
                release.wait(5)
            if packet == 3:
                done.set()

        worker = shadow.ShadowWorker(job)
        worker.submit(1)
        self.assertTrue(started.wait(5))
        worker.submit(2)
        worker.submit(3)  # replaces 2 while 1 is still running
        release.set()
        self.assertTrue(done.wait(5))
        self.assertEqual(seen, [1, 3])


if __name__ == '__main__':
    unittest.main()
