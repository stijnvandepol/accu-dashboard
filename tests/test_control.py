"""Control end to end: a v1 `stap` request over a real socket must give the commands the Homey script gave,
and must leave the dashboard storage filled. Offline: prices and weather come from the seeded cache."""

import http.client
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import fixture_adapter as fa

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import server  # noqa: E402
from planner import control, core, sources  # noqa: E402
from planner.timeutil import QUARTER_MS, format_minute  # noqa: E402


def step_request(fixture: dict) -> dict:
    """What the Homey link would send for this test case."""
    inv = fixture['invoer']
    devices, previous = inv['apparaten'], inv['globals'].get('laadplan_actie', {})
    meter = devices[fa.METER]
    now = fa.parse_iso(inv['nu'])
    return {
        'v': 1,
        't': inv['nu'],
        'kwartier': format_minute(now // QUARTER_MS * QUARTER_MS),
        'koppeling': 'test 1.0',
        'meting': {
            'meter': {
                'net_w': meter.get('measure_power'),
                'afname_kwh': meter.get('meter_power.consumed'),
                'teruglevering_kwh': meter.get('meter_power.returned'),
                'fasen_a': [meter.get(f'measure_current.{phase}') for phase in ('l1', 'l2', 'l3')],
            },
            'zon': [
                {'naam': 'zon-garage', 'w': devices[fa.SOLAR_GARAGE].get('measure_power')},
                {'naam': 'zon-huis', 'w': devices[fa.SOLAR_HOUSE].get(fa.SOLAR_HOUSE_CAPABILITY)},
            ],
            'accus': [
                {
                    'naam': name,
                    'soc': caps.get('measure_battery'),
                    'w': caps.get('measure_power_ongrid'),
                    'noodstroom_w': caps.get('measure_power_offgrid'),
                    'temp': caps.get('measure_temperature'),
                    'stil_s': caps.get('last_message_received'),
                    'geladen_kwh': caps.get('meter_power.imported'),
                    'ontladen_kwh': caps.get('meter_power.exported'),
                    'laatste_opdracht': previous.get(device_id),
                }
                for name, device_id in fa.DEVICE_IDS.items()
                for caps in [devices[device_id]]
            ],
        },
        'historie': None,
    }


def offline():
    return mock.patch.multiple(
        sources,
        _post_json=mock.Mock(side_effect=OSError('offline')),
        _get_json=mock.Mock(side_effect=OSError('offline')),
    )


class Step(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def prepare(self, fixture: dict) -> None:
        """The database as it is after phase 1: history from Homey, cached sources, tuned settings."""
        store = fixture['invoer']['globals']
        with server.db() as con:
            for table in ('kwartier', 'voorspelling', 'shadow'):
                con.execute(f'DELETE FROM {table}')
            con.execute("DELETE FROM kv WHERE k LIKE 'source_%' OR k IN ('plan', 'status', 'config', 'strategy')")
        server.verwerk(
            {
                'historie': {'accu_log': store.get('accu_log') or [], 'lp_log': store.get('lp_log') or []},
                'config': store.get('lp_config'),
            }
        )
        api, now = fixture['invoer']['api'], fa.parse_iso(fixture['invoer']['nu'])
        forecast = fa.price_forecast(api)
        prices = {
            k[len('frank:') :]: v['data']['marketPrices']['electricityPrices']
            for k, v in api.items()
            if k.startswith('frank:')
        }
        with server.db() as con:
            server.kv_zet(con, 'source_prices', prices)
            server.kv_zet(con, 'source_forecast', {'t': now if forecast else 0, 'p': forecast or []})
            server.kv_zet(con, 'source_irradiance', {'t': now, 'd': {str(k): v for k, v in fa.irradiance(api).items()}})

    def post(self, request: dict, now_ms: int) -> tuple[int, dict]:
        body = json.dumps(request).encode()
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        try:
            with (
                offline(),
                mock.patch.object(control, '_now_ms', return_value=now_ms),
                mock.patch.object(sources.log, 'warning'),
            ):
                con.request(
                    'POST', '/api/v1/stap', body, {'Authorization': 'Bearer test', 'Content-Type': 'application/json'}
                )
                answer = con.getresponse()
                return answer.status, json.loads(answer.read())
        finally:
            con.close()

    def run_fixture(self, name: str) -> tuple[dict, int, dict]:
        fixture = fa.load(name)
        self.prepare(fixture)
        status, answer = self.post(step_request(fixture), fa.parse_iso(fixture['invoer']['nu']))
        return fixture, status, answer

    def test_same_commands_as_the_homey_script(self):
        for name in fa.names():
            with self.subTest(name):
                fixture, status, answer = self.run_fixture(name)
                self.assertEqual(status, 200, answer)
                commands = [
                    core.Command(o['naam'], o['actie'], o['vermogen_w'], o['reden']) for o in answer['opdrachten']
                ]
                self.assertEqual(fa.as_cards(commands), fa.js_cards(fixture))
                js_rows = fixture['uitvoer']['plan']['regels']
                self.assertEqual(
                    [r[1] for r in answer['plan'][: fa.FIRST_HOURS]], [r[1] for r in js_rows[: fa.FIRST_HOURS]]
                )

    @unittest.skipUnless(shutil.which('node'), 'node is needed to run the Homey link')
    def test_link_and_container_together_act_like_the_homey_script(self):
        """The takeover itself: the real Homey link measures, asks this server and executes. The flow cards
        must be the ones the old Laadplanner script ran."""
        url = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        script = Path(__file__).parent / 'homey' / 'run_fixture.js'
        for name in fa.names():
            with self.subTest(name):
                fixture = fa.load(name)
                self.prepare(fixture)
                now = fa.parse_iso(fixture['invoer']['nu'])
                with (
                    offline(),
                    mock.patch.object(control, '_now_ms', return_value=now),
                    mock.patch.object(sources.log, 'warning'),
                ):
                    out = subprocess.run(
                        ['node', str(script), url, str(fa.PLANNER_FIXTURES / f'{name}.json')],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=True,
                    )
                result = json.loads(out.stdout)
                self.assertIn('| container |', result['summary'])
                # the batteries are commanded in parallel, so the order of the cards says nothing
                by_device = lambda cards: sorted(cards, key=lambda card: card['id'])  # noqa: E731
                self.assertEqual(by_device(result['cards']), by_device(fa.js_cards(fixture)))

    def test_answer_follows_the_protocol(self):
        _, _, answer = self.run_fixture('winter_avondpiek_middag')
        self.assertEqual((answer['v'], answer['strategie'], answer['adviezen']), (1, 'maximale_besparing', []))
        for command in answer['opdrachten']:
            self.assertIn(command['actie'], control.ACTIONS)
            self.assertRegex(command['geldig_tot'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:00Z$')
        first = answer['plan'][0]
        self.assertEqual(first[7], {o['naam']: o['actie'] for o in answer['opdrachten']})
        self.assertEqual(len(answer['plan'][1]), 7)

    def test_dashboard_storage_is_filled(self):
        fixture, _, answer = self.run_fixture('winter_avondpiek_middag')
        quarter = step_request(fixture)['kwartier']
        with server.db() as con:
            row = con.execute('SELECT * FROM kwartier WHERE t = ?', (quarter,)).fetchone()
            plan, _ = server.kv_lees(con, 'plan')
            status, _ = server.kv_lees(con, 'status')
        self.assertEqual(row['actie'], answer['plan'][0][1])
        self.assertIsNotNone(row['soc1'])
        self.assertIsNotNone(row['in2'])
        self.assertEqual(len(plan['slots']), len(answer['plan']))
        self.assertEqual(len(plan['slots'][0]), 8)
        self.assertEqual([a['naam'] for a in status['accus']], ['accu-1', 'accu-2'])
        self.assertEqual(server.api_nu()['plan']['slots'][0][0], quarter)

    def test_zero_on_the_meter_strategy(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        with server.db() as con:
            server.kv_zet(con, 'strategy', control.STRATEGY_ZERO)
        _, answer = self.post(step_request(fixture), fa.parse_iso(fixture['invoer']['nu']))
        self.assertEqual({o['actie'] for o in answer['opdrachten']}, {'AUTO'})
        self.assertEqual(answer['strategie'], 'nul_op_de_meter')

    def test_no_prices_gives_an_error_code(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        with server.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'source_prices'")
        status, answer = self.post(step_request(fixture), fa.parse_iso(fixture['invoer']['nu']))
        self.assertEqual(status, 503)
        self.assertIn('geen plan', answer['fout'])

    def test_bad_requests(self):
        fixture = fa.load('winter_avondpiek_middag')
        self.prepare(fixture)
        now = fa.parse_iso(fixture['invoer']['nu'])
        good = step_request(fixture)
        for change, text in (
            ({'v': 2}, 'versie'),
            ({'t': 'gisteren'}, 'geen tijd'),
            ({'kwartier': '2020-01-01T00:00'}, 'kwartier'),
            ({'meting': {}}, 'meting.accus'),
        ):
            with self.subTest(change):
                status, answer = self.post(good | change, now)
                self.assertEqual(status, 400)
                self.assertIn(text, answer['fout'])
        status, answer = self.post(good, now + 10 * 60_000)
        self.assertEqual((status, 'klok' in answer['fout']), (400, True))

    def test_wrong_token(self):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.request('POST', '/api/v1/stap', b'{}', {'Authorization': 'Bearer fout'})
            self.assertEqual(con.getresponse().status, 401)
        finally:
            con.close()


class Refresher(unittest.TestCase):
    def test_a_slow_source_does_not_hold_up_the_step(self):
        release, runs = threading.Event(), []

        def slow(now_ms, cfg):
            runs.append(now_ms)
            release.wait(5)

        refresher = control.SourceRefresher(slow)
        started = time.monotonic()
        refresher.refresh(1, None, wait_s=0.05)
        refresher.refresh(2, None, wait_s=0.05)  # still running: no second run
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(runs, [1])
        release.set()
        time.sleep(0.05)
        refresher.refresh(3, None, wait_s=1)
        self.assertEqual(runs, [1, 3])


if __name__ == '__main__':
    unittest.main()
