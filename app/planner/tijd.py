"""Time helpers. All planner times are integer milliseconds since the epoch (UTC)."""

import math
from datetime import datetime, timedelta, timezone, tzinfo

KW_MS = 15 * 60000       # one quarter hour
UUR_MS = 3600000


class _Amsterdam(tzinfo):
    """Europe/Amsterdam without a tz database (used only when zoneinfo has no data)."""

    @staticmethod
    def _last_sunday(year, month):
        d = datetime(year, month + 1, 1) - timedelta(days=1)
        return d - timedelta(days=(d.weekday() + 1) % 7)

    def _summer_utc(self, utc):
        begin = self._last_sunday(utc.year, 3).replace(hour=1)
        end = self._last_sunday(utc.year, 10).replace(hour=1)
        return begin <= utc < end

    def utcoffset(self, dt):
        utc = dt.replace(tzinfo=None) - timedelta(hours=1)
        return timedelta(hours=2 if self._summer_utc(utc) else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt):
        return 'CEST' if self.dst(dt) else 'CET'

    def fromutc(self, dt):
        utc = dt.replace(tzinfo=None)
        return (utc + timedelta(hours=2 if self._summer_utc(utc) else 1)).replace(tzinfo=self)


def get_tz(name='Europe/Amsterdam'):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001  no tz database in the image
        return _Amsterdam()


def js_round(x):
    """Math.round of JavaScript (halves go up), so results match the reference planner."""
    return math.floor(x + 0.5)


def r(x, n):
    f = 10 ** n
    return js_round(x * f) / f


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def iso_min(ms):
    """'YYYY-MM-DDTHH:MM' in UTC."""
    return utc(ms).strftime('%Y-%m-%dT%H:%M')


def parse_min(s):
    """'YYYY-MM-DDTHH:MM' (UTC) -> ms."""
    return int(datetime.fromisoformat(s[:16]).replace(tzinfo=timezone.utc).timestamp() * 1000)


def day_str(ms, tz):
    return utc(ms).astimezone(tz).strftime('%Y-%m-%d')


def local_hour(ms, tz):
    return utc(ms).astimezone(tz).hour


def is_weekend(ms, tz):
    return 1 if utc(ms).astimezone(tz).weekday() >= 5 else 0
