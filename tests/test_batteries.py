"""One to many batteries: the readings table, the migration of the old columns, the planner with 1 and 3 batteries."""

import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from unittest import mock

import fixture_adapter as fa

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import conf  # noqa: E402
import ingest  # noqa: E402
import storage  # noqa: E402
from planner import core  # noqa: E402
from planner.config import BatteryConfig  # noqa: E402
from planner.core import BatteryState, make_plan  # noqa: E402
from planner.timeutil import QUARTER_MS, format_minute, parse_iso  # noqa: E402

OLD_DATABASE = """
    CREATE TABLE kwartier (
        t TEXT PRIMARY KEY, prijs REAL, net_w REAL, pv_w REAL, soc1 REAL, soc2 REAL, w1 REAL, w2 REAL,
        afn REAL, ter REAL, in1 REAL, uit1 REAL, in2 REAL, uit2 REAL, actie TEXT, temp REAL
    );
    CREATE TABLE voorspelling (
        dag TEXT, t TEXT, actie TEXT, accu_w REAL, soc REAL, prijs REAL, verbruik_w REAL, pv_w REAL, vsp INTEGER,
        PRIMARY KEY (dag, t)
    );
    CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT, t TEXT);
    INSERT INTO kwartier (t, soc1, w1, in1, uit1, soc2, w2, in2, uit2)
        VALUES ('2026-12-08T10:00', 40, 0, 12.5, 9.5, 62, -300, 8.5, 6);
    INSERT INTO kwartier (t, soc1) VALUES ('2026-12-08T10:15', 41);
    INSERT INTO kwartier (t, prijs) VALUES ('2026-12-08T10:30', 0.2);
"""


class Migration(unittest.TestCase):
    def test_old_columns_become_rows_per_battery(self):
        path = os.path.join(tempfile.mkdtemp(), 'accu.db')
        con = sqlite3.connect(path)
        con.executescript(OLD_DATABASE)
        con.execute('INSERT INTO kv VALUES (\'planner_config\', \'{"log_batteries": ["thuis", "garage"]}\', \'\')')
        con.commit()
        con.close()
        with mock.patch.object(conf, 'DB_PAD', path):
            storage.init_db()
        con = sqlite3.connect(path)
        try:
            rows = con.execute(
                'SELECT t, name, soc, w, kwh_in, kwh_out FROM battery_reading ORDER BY t, name'
            ).fetchall()
            self.assertEqual(
                rows,
                [
                    ('2026-12-08T10:00', 'garage', 62, -300, 8.5, 6),
                    ('2026-12-08T10:00', 'thuis', 40, 0, 12.5, 9.5),
                    ('2026-12-08T10:15', 'thuis', 41, None, None, None),
                ],
            )
            self.assertEqual(con.execute('SELECT soc1 FROM kwartier WHERE t = "2026-12-08T10:00"').fetchone()[0], 40)
        finally:
            con.close()


class Planner(unittest.TestCase):
    def three_batteries(self):
        inp = fa.plan_input(fa.load('winter_avondpiek_middag'))
        config = replace(
            inp.config,
            batteries=(*inp.config.batteries, BatteryConfig('accu-3', 20)),
            log_batteries=('accu-1', 'accu-2', 'accu-3'),
        )
        history = [[*row[:13], 50, 0, 0, 0] for row in inp.history]  # a third battery that has not been used yet
        batteries = [*inp.batteries, BatteryState('accu-3', 55, 0, 0, 12, 10)]
        return replace(inp, config=config, history=history, batteries=batteries)

    def test_three_batteries_each_get_a_command(self):
        result = make_plan(self.three_batteries())
        self.assertEqual(sorted(c.battery for c in result.commands), ['accu-1', 'accu-2', 'accu-3'])

    def test_one_battery_learns_its_consumption_from_the_history(self):
        start = parse_iso('2026-12-08T10:00:00Z')
        rows = [
            [format_minute(start + i * QUARTER_MS), 0.2, 0, 100 + 0.1 * i, 50, 50.0, 0, 10 + 0.3 * i, 5]
            for i in range(8)
        ]  # one battery: five columns for the grid, then four for the battery
        profile = core.ConsumptionProfile.learn(
            rows, core._Irradiance({}), 6.75, core.get_tz('UTC'), default_w=400, batteries=1
        )
        self.assertNotEqual(profile.kw(10, False), 0.4)  # measured, not the default


class Readings(unittest.TestCase):
    def setUp(self):
        storage.init_db()
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k = 'planner_config'")
            con.execute('DELETE FROM battery_reading')
            con.execute('DELETE FROM kwartier')

    def test_the_old_script_fills_the_first_and_second_battery_by_alias(self):
        ingest.verwerk({'meting': {'t': '2026-12-08T10:00', 'soc1': 40, 'soc2': 62, 'in1': 3, 'uit2': 4}})
        with storage.db() as con:
            rows = {r['name']: dict(r) for r in con.execute('SELECT * FROM battery_reading')}
        self.assertEqual((rows['accu-1']['soc'], rows['accu-2']['soc']), (40, 62))  # Venus1 is accu-1, Venus2 is accu-2
        self.assertEqual((rows['accu-1']['kwh_in'], rows['accu-2']['kwh_out']), (3, 4))

    def test_readings_per_battery_name_from_the_link(self):
        ingest.verwerk({'meting': {'t': '2026-12-08T10:00', 'accus': {'accu-1': {'soc': 41}, 'onbekend': {'soc': 1}}}})
        with storage.db() as con:
            self.assertEqual([r['name'] for r in con.execute('SELECT name FROM battery_reading')], ['accu-1'])

    def test_consumption_counts_every_battery_of_the_house(self):
        def row(i, imported, counters):
            return {
                't': format_minute(parse_iso('2026-12-08T10:00:00Z') + i * QUARTER_MS),
                'afn': imported,
                'ter': 0,
                'pv_w': 0,
                'accus': {n: {'kwh_in': c[0], 'kwh_out': c[1]} for n, c in counters.items()},
            }

        names = ['accu-1', 'accu-2', 'accu-3']
        rows = [
            row(0, 10.0, {n: (1.0, 1.0) for n in names}),
            # 0.2 kWh from the grid and 0.1 kWh out of each of three batteries: 0.5 kWh = 2000 W
            row(1, 10.2, {n: (1.0, 1.1) for n in names}),
            row(2, 10.4, {n: (1.0, 1.2) for n in names}),
        ]
        self.assertEqual(api.met_verbruik(rows, names)[0]['verbruik_w'], 2000)
        rows[1]['accus'].pop('accu-3')  # one battery without counters: no figure rather than a wrong one
        self.assertIsNone(api.met_verbruik(rows, names)[0]['verbruik_w'])


if __name__ == '__main__':
    unittest.main()
