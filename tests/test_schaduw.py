"""Shadow mode end to end: ingest payload -> own plan -> comparison, without network (sources are cached)."""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest import mock

import fixture_adapter as fa

_TMP = tempfile.mkdtemp()
os.environ['DASHBOARD_DB'] = os.path.join(_TMP, 'test.db')
os.environ['DASHBOARD_TOKEN'] = 'test'
import server  # noqa: E402
from planner import bronnen, schaduw  # noqa: E402


def payload(fx, nu_iso, slots):
    inv = fx['invoer']
    dev, glob = inv['apparaten'], inv['globals']
    p1 = dev[fa.P1]

    def accu(naam, id_, min_, opdracht):
        c = dev[id_]
        return {'naam': naam, 'min': min_, 'soc': c['measure_battery'], 'w': c['measure_power_ongrid'],
                'noodstroom_w': c['measure_power_offgrid'], 'temp': c['measure_temperature'],
                'opdracht': opdracht, 'stil_s': c['last_message_received']}
    vorige = glob['laadplan_actie']
    return {
        'v': 1,
        'plan': {'gemaakt': nu_iso, 'slots': slots},
        'status': {'t': nu_iso, 'net_w': p1['measure_power'], 'pv_w': 0,
                   'accus': [accu('Venus2', fa.IDS['accu-2'], 12, vorige.get(fa.IDS['accu-2'])),
                             accu('Venus1', fa.IDS['accu-1'], 30, vorige.get(fa.IDS['accu-1']))],
                   'fasen_a': [p1['measure_current.' + f] for f in ('l1', 'l2', 'l3')]},
        'config': glob.get('lp_config'),
        'historie': {'accu_log': glob['accu_log'], 'lp_log': []},
    }


def offline():
    """No network in tests: every price and weather source fails, so only the cache counts."""
    stapel = ExitStack()
    stapel.enter_context(mock.patch.object(bronnen, '_post_json', side_effect=OSError('offline')))
    stapel.enter_context(mock.patch.object(bronnen, '_get_json', side_effect=OSError('offline')))
    return stapel


class Schaduw(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.init_db()

    def setUp(self):
        with server.db() as con:
            con.execute("DELETE FROM kv WHERE k LIKE 'bron_%'")
            con.execute('DELETE FROM schaduw')

    def seed_bronnen(self, fx):
        api = fx['invoer']['api']
        nu = fa.ms(fx['invoer']['nu'])
        with server.db() as con:
            server.kv_zet(con, 'bron_prijzen', {k[6:]: v['data']['marketPrices']['electricityPrices']
                                                  for k, v in api.items() if k.startswith('frank:')})
            epex = api['epexpredictor']
            server.kv_zet(con, 'bron_voorspel', {'t': nu, 'p': [[fa.ms(x['startsAt']), x['total']] for x in epex['prices']]}
                          if isinstance(epex, dict) else {'t': 0, 'p': []})
            h = api['open-meteo']['hourly']
            server.kv_zet(con, 'bron_gti', {'t': nu, 'd': {str(fa.ms(t + ':00Z') - 3600000): (g or 0)
                                                           for t, g in zip(h['time'], h['global_tilted_irradiance'])}})

    def test_zelfde_besluit_als_homey(self):
        """The packet Laadplanner.js really posts (tests/fixtures/js_ingest) -> the container decides the same."""
        for naam in fa.namen():
            with self.subTest(naam):
                with server.db() as con:
                    con.execute('DELETE FROM kwartier')
                    con.execute('DELETE FROM schaduw')
                    con.execute("DELETE FROM kv WHERE k LIKE 'bron_%'")
                fx = fa.laad(naam)
                with open(os.path.join(fa.FIXTURES, '..', 'js_ingest', naam + '.json'), encoding='utf-8') as f:
                    p = json.load(f)
                if not p.get('historie'):     # history is only sent in the first quarter of an hour
                    p['historie'] = {'accu_log': fx['invoer']['globals']['accu_log'], 'lp_log': []}
                server.verwerk(p)
                self.seed_bronnen(fx)
                with offline():
                    schaduw.draai(p, server.db, server.kv_lees, server.kv_zet, server.LAT, server.LON)
                with server.db() as con:
                    rij = con.execute('SELECT * FROM schaduw').fetchone()
                self.assertIsNone(rij['fout'])
                self.assertEqual(rij['gelijk'], 1)
                self.assertEqual(rij['eerste4u_gelijk'], 1)
                self.assertEqual(rij['overeen_pct'], 100)
                self.assertEqual(rij['py_actie'], fx['uitvoer']['plan']['actie'])

    def test_verschil_wordt_zichtbaar(self):
        r = schaduw.vergelijk([['t1', 'LADEN'], ['t2', 'AUTO']], [['t1', 'AUTO', 0], ['t2', 'AUTO', 0]])
        self.assertEqual(r['gelijk'], 0)
        self.assertEqual(r['verschillen'], [['t1', 'LADEN', 'AUTO']])
        self.assertEqual(r['overeen_pct'], 50)

    def test_geen_prijzen_geeft_fout_geen_crash(self):
        fx = fa.laad('winter_vlak_ochtend')
        p = payload(fx, '2031-01-01T10:00:00Z', [['2031-01-01T10:00', 'AUTO', 0, 50, 0.3, 0, 0, 0]])
        with offline():
            schaduw.draai(p, server.db, server.kv_lees, server.kv_zet, server.LAT, server.LON)
        with server.db() as con:
            rij = con.execute("SELECT * FROM schaduw WHERE t = '2031-01-01T10:00'").fetchone()
        self.assertIsNotNone(rij['fout'])


if __name__ == '__main__':
    unittest.main()
