"""The database schema: versioning, migrations and the copy made before one runs."""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
import conf  # noqa: E402
import storage  # noqa: E402

RELEASE_070 = """
    CREATE TABLE kwartier (
        t TEXT PRIMARY KEY, prijs REAL, net_w REAL, pv_w REAL, soc1 REAL, soc2 REAL, w1 REAL, w2 REAL,
        afn REAL, ter REAL, in1 REAL, uit1 REAL, in2 REAL, uit2 REAL, actie TEXT, temp REAL
    );
    CREATE TABLE voorspelling (
        dag TEXT, t TEXT, actie TEXT, accu_w REAL, soc REAL, prijs REAL, verbruik_w REAL, pv_w REAL, vsp INTEGER,
        PRIMARY KEY (dag, t)
    );
    CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT, t TEXT);
    INSERT INTO kwartier (t, prijs, soc1, soc2) VALUES ('2026-12-08T10:00', 0.25, 40, 62);
    INSERT INTO kv VALUES ('planner_config', '{"batteries": []}', '2026-12-08T10:00:00+00:00');
"""


class Schema(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'accu.db')
        patch = mock.patch.object(conf, 'DB_PAD', self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def version(self):
        con = sqlite3.connect(self.path)
        try:
            return con.execute('PRAGMA user_version').fetchone()[0]
        finally:
            con.close()

    def test_a_new_database_gets_the_current_version_without_a_backup(self):
        storage.init_db()
        self.assertEqual(self.version(), storage.schema_version())
        self.assertFalse([f for f in os.listdir(self.dir) if '.bak' in f])

    def test_an_old_database_keeps_its_data_and_is_stamped(self):
        con = sqlite3.connect(self.path)
        con.executescript(RELEASE_070)
        con.close()
        storage.init_db()
        storage.init_db()  # starting again changes nothing
        con = sqlite3.connect(self.path)
        try:
            self.assertEqual(con.execute('SELECT soc1, soc2 FROM kwartier').fetchall(), [(40, 62)])
            self.assertEqual(con.execute('SELECT COUNT(*) FROM kv').fetchone()[0], 1)
        finally:
            con.close()
        self.assertEqual(self.version(), storage.schema_version())

    def test_a_migration_runs_once_after_a_backup(self):
        def add_column(con):
            con.execute('ALTER TABLE kwartier ADD COLUMN extra REAL')

        con = sqlite3.connect(self.path)
        con.executescript(RELEASE_070)
        con.close()
        with mock.patch.object(storage, 'MIGRATIONS', [(2, add_column)]):
            storage.init_db()
            self.assertEqual(self.version(), 2)
            backup = sqlite3.connect(f'{self.path}.bak-v0')
            try:
                columns = [r[1] for r in backup.execute('PRAGMA table_info(kwartier)')]
            finally:
                backup.close()
            self.assertNotIn('extra', columns)  # the copy is of the database as it was
            storage.init_db()  # not again: it would fail on the duplicate column
            self.assertEqual(self.version(), 2)

    def test_a_failed_migration_changes_nothing(self):
        def broken(con):
            con.execute('ALTER TABLE kwartier ADD COLUMN extra REAL')
            raise RuntimeError('stuk')

        con = sqlite3.connect(self.path)
        con.executescript(RELEASE_070)
        con.close()
        with mock.patch.object(storage, 'MIGRATIONS', [(2, broken)]), self.assertRaises(RuntimeError):
            storage.init_db()
        self.assertEqual(self.version(), 1)
        con = sqlite3.connect(self.path)
        try:
            self.assertNotIn('extra', [r[1] for r in con.execute('PRAGMA table_info(kwartier)')])
        finally:
            con.close()

    def test_a_database_from_a_newer_version_is_refused(self):
        con = sqlite3.connect(self.path)
        con.executescript(RELEASE_070)
        con.execute('PRAGMA user_version = 99')
        con.close()
        with self.assertRaises(RuntimeError):
            storage.init_db()


if __name__ == '__main__':
    unittest.main()
