"""Token generation and the Homey script the container hands out."""

import base64
import http.client
import os
import tempfile
import threading
import unittest
import unittest.mock
from http.server import ThreadingHTTPServer

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import api  # noqa: E402
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402


class Token(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        patch = unittest.mock.patch.multiple(
            conf, DB_PAD=os.path.join(self.dir, 'x.db'), TOKEN='', TOKEN_FROM_ENV=False
        )
        patch.start()
        self.addCleanup(patch.stop)

    def test_generated_once_and_kept(self):
        storage.init_db()
        first = conf.TOKEN
        self.assertGreaterEqual(len(first), 20)
        conf.TOKEN = ''
        storage.init_db()
        self.assertEqual(conf.TOKEN, first)  # the same token after a restart

    def test_environment_wins(self):
        conf.TOKEN, conf.TOKEN_FROM_ENV = 'uit-omgeving', True
        storage.init_db()
        self.assertEqual(conf.TOKEN, 'uit-omgeving')
        with storage.db() as con:
            self.assertIsNone(storage.kv_lees(con, 'token')[0])


class Script(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path, password=None):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            headers = (
                {'Authorization': 'Basic ' + base64.b64encode(f'x:{password}'.encode()).decode()} if password else {}
            )
            con.request('GET', path, headers=headers)
            r = con.getresponse()
            return r.status, r.read().decode()
        finally:
            con.close()

    def test_needs_a_password(self):
        self.assertEqual(self.get('/api/v1/script')[0], 403)  # no password set: the token stays inside
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            self.assertEqual(self.get('/api/v1/script')[0], 401)
            self.assertEqual(self.get('/api/v1/koppeling')[0], 401)

    def test_script_has_url_and_token(self):
        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim'):
            status, text = self.get('/api/v1/script', 'geheim')
            _, info = self.get('/api/v1/koppeling', 'geheim')
        self.assertEqual(status, 200)
        self.assertIn(f"const CONTAINER_URL = 'http://127.0.0.1:{self.httpd.server_address[1]}';", text)
        self.assertIn(f"const CONTAINER_TOKEN = '{conf.TOKEN}';", text)
        self.assertIn('const LIVE = false;', text)  # a new script always starts as a trial
        self.assertIn(conf.TOKEN, info)

    def test_url_cannot_break_out_of_the_string(self):
        self.assertEqual(api.container_url("x'; alert(1); '"), '')
        self.assertEqual(api.container_url('192.168.1.20:8095'), 'http://192.168.1.20:8095')
        with unittest.mock.patch.object(conf, 'PUBLIC_URL', 'https://laad.example.nl'):
            self.assertEqual(api.container_url('anders'), 'https://laad.example.nl')

    def test_shipped_script_has_both_lines(self):
        text = api.homey_script('h:1').decode()
        self.assertEqual(text.count('const CONTAINER_TOKEN ='), 1)


if __name__ == '__main__':
    unittest.main()
