"""Sources wait after a failure instead of asking again every quarter, and report their state."""

import unittest
from unittest import mock

from planner import sources
from planner.timeutil import HOUR_MS

MINUTE = 60_000


class MemoryCache(dict):
    def set(self, key, value):
        self[key] = value


class Backoff(unittest.TestCase):
    def setUp(self):
        self.cache = MemoryCache()
        self.calls = 0

    def failing(self):
        self.calls += 1
        raise OSError('offline')

    def attempt(self, now_ms, request=None):
        with mock.patch.object(sources.log, 'warning'):
            try:
                return sources._fetch('test', now_ms, self.cache, request or self.failing)
            except sources.SourceUnavailable:
                return None

    def test_waits_longer_after_each_failure(self):
        now = 0
        for expected_wait in (5, 10, 20, 40, 60, 60):
            self.attempt(now)
            state = self.cache[sources.STATUS_KEY]['test']
            self.assertEqual((state['retry_at'] - now) // MINUTE, expected_wait)
            calls = self.calls
            self.attempt(state['retry_at'] - 1)  # still waiting: no request
            self.assertEqual(self.calls, calls)
            now = state['retry_at']
        self.assertEqual(state['failures'], 6)
        self.assertIn('OSError: offline', state['error'])

    def test_success_resets(self):
        self.attempt(0)
        self.assertEqual(self.attempt(HOUR_MS, lambda: 42), 42)
        self.assertEqual(self.cache[sources.STATUS_KEY]['test'], {'ok_at': HOUR_MS, 'failures': 0})

    def test_irradiance_falls_back_to_cache(self):
        cfg = mock.Mock(latitude=52, longitude=5, roof_tilt=30, roof_azimuth=0)
        self.cache['source_irradiance'] = {'t': 0, 'd': {'3600000': 100}}
        with (
            mock.patch.object(sources, '_get_json', side_effect=OSError('offline')),
            mock.patch.object(sources.log, 'warning'),
        ):
            self.assertEqual(sources.irradiance(4 * HOUR_MS, cfg, self.cache), {3600000: 100})
            sources.irradiance(4 * HOUR_MS + MINUTE, cfg, self.cache)
        self.assertEqual(self.cache[sources.STATUS_KEY]['open-meteo']['failures'], 1)  # second call waited


if __name__ == '__main__':
    unittest.main()
