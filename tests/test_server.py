"""HTTP behaviour of the server: input checks on /api/ingest, short error messages and /health."""

import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer

os.environ.setdefault('DASHBOARD_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
os.environ.setdefault('DASHBOARD_TOKEN', 'test')
os.environ.setdefault('DASHBOARD_SCHADUW', '0')
import conf  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from planner import sources  # noqa: E402


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()
        cls.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        with storage.db() as con:
            con.execute("DELETE FROM kv WHERE k IN ('laatste_ontvangst', ?)", (sources.STATUS_KEY,))

    def request(self, method, path, body=b'', headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
        try:
            con.putrequest(method, path)
            for k, v in {'Authorization': f'Bearer {conf.TOKEN}', **(headers or {})}.items():
                con.putheader(k, v)
            con.endheaders(body)
            r = con.getresponse()
            return r.status, json.loads(r.read() or b'null')
        finally:
            con.close()

    def post(self, body, **headers):
        return self.request('POST', '/api/ingest', body, {'Content-Length': str(len(body)), **headers})

    def test_wrong_token(self):
        status, _ = self.post(b'{}', Authorization='Bearer fout')
        self.assertEqual(status, 401)

    def test_content_length_not_a_number(self):
        status, answer = self.request('POST', '/api/ingest', b'', {'Content-Length': 'abc'})
        self.assertEqual((status, answer['fout']), (400, 'Content-Length is geen getal'))

    def test_empty_and_too_large(self):
        self.assertEqual(self.request('POST', '/api/ingest', b'', {'Content-Length': '0'})[0], 400)
        self.assertEqual(self.request('POST', '/api/ingest', b'', {'Content-Length': str(conf.MAX_BODY + 1)})[0], 413)

    def test_invalid_json(self):
        self.assertEqual(self.post(b'{niet json'), (400, {'fout': 'geen geldige JSON'}))
        self.assertEqual(self.post(b'[1, 2]'), (400, {'fout': 'geen JSON-object'}))

    def test_bad_packet_gives_short_message(self):
        status, answer = self.post(json.dumps({'status': 'kapot', 'plan': 5}).encode())
        self.assertIn(status, (200, 400))
        if status == 400:
            self.assertTrue(answer['fout'].startswith('pakket klopt niet'))

    def test_internal_error_hides_details(self):
        failing = unittest.mock.patch.object(server, 'api_week', side_effect=RuntimeError('geheim pad /data/x'))
        with failing, self.assertLogs('laadplanner', 'ERROR'):
            status, answer = self.request('GET', '/api/week')
        self.assertEqual(status, 500)
        self.assertNotIn('geheim', answer['fout'])

    def test_password_protects_the_dashboard(self):
        def basic(password):
            return {'Authorization': 'Basic ' + base64.b64encode(f'ik:{password}'.encode()).decode()}

        def get(path, headers=None):
            con = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=5)
            try:
                con.request('GET', path, headers=headers or {})
                answer = con.getresponse()
                answer.read()
                return answer.status, answer.getheader('WWW-Authenticate')
            finally:
                con.close()

        with unittest.mock.patch.object(conf, 'WACHTWOORD', 'geheim é'):
            for path in ('/', '/api/nu', '/app.js'):
                status, challenge = get(path)
                self.assertEqual(status, 401, path)
                self.assertIn('Basic', challenge)
            self.assertEqual(get('/api/nu', basic('fout'))[0], 401)
            self.assertEqual(get('/api/nu', {'Authorization': 'Basic @@geen-base64'})[0], 401)
            self.assertEqual(get('/api/nu', {'Authorization': f'Bearer {conf.TOKEN}'})[0], 401)
            self.assertEqual(get('/api/nu', basic('geheim é'))[0], 200)
            self.assertEqual(get('/', basic('geheim é'))[0], 200)
            self.assertEqual(get('/health')[0], 200)  # stays open for the Docker health check
            self.assertEqual(self.post(b'[1]')[0], 400)  # Homey keeps using its token, not the password
        self.assertEqual(get('/api/nu')[0], 200)  # no password set: open as before

    def test_health_warns_when_homey_is_silent(self):
        status, health = self.request('GET', '/health')
        self.assertEqual((status, health['status']), (200, 'waarschuwing'))
        self.assertIn('nog niets ontvangen van Homey', health['meldingen'])
        with storage.db() as con:
            storage.kv_zet(con, 'laatste_ontvangst', (datetime.now(UTC) - timedelta(minutes=5)).isoformat())
        status, health = self.request('GET', '/health')
        self.assertEqual(health['status'], 'ok')
        self.assertAlmostEqual(health['ontvangst_minuten_geleden'], 5, delta=1)
        self.assertEqual(health['versie'], server.__version__)


if __name__ == '__main__':
    unittest.main()
