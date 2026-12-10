"""Time helpers. The planner works with integer milliseconds since the epoch (UTC)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, tzinfo

QUARTER_MS = 15 * 60_000
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS


class AmsterdamFallback(tzinfo):
    """Europe/Amsterdam without a tz database: CET, and CEST from the last Sunday of March
    to the last Sunday of October (switching at 01:00 UTC). Only used when zoneinfo has no data."""

    @staticmethod
    def _last_sunday(year: int, month: int) -> datetime:
        last_day = datetime(year, month + 1, 1) - timedelta(days=1)
        return last_day - timedelta(days=(last_day.weekday() + 1) % 7)

    def _is_summer(self, utc: datetime) -> bool:
        begin = self._last_sunday(utc.year, 3).replace(hour=1)
        end = self._last_sunday(utc.year, 10).replace(hour=1)
        return begin <= utc < end

    def utcoffset(self, dt: datetime | None) -> timedelta:
        assert dt is not None
        # local time: first convert back as if it were winter time, then decide
        utc = dt.replace(tzinfo=None) - timedelta(hours=1)
        return timedelta(hours=2 if self._is_summer(utc) else 1)

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt: datetime | None) -> str:
        return 'CEST' if self.dst(dt) else 'CET'

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=None)
        return (utc + timedelta(hours=2 if self._is_summer(utc) else 1)).replace(tzinfo=self)


def get_tz(name: str = 'Europe/Amsterdam') -> tzinfo:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # noqa: BLE001  no tz database available
        if name != 'Europe/Amsterdam':
            raise
        return AmsterdamFallback()


def js_round(x: float) -> int:
    """Math.round of JavaScript (halves round up), so results match the reference planner."""
    return math.floor(x + 0.5)


def round_to(x: float, digits: int) -> float:
    factor = 10**digits
    return js_round(x * factor) / factor


def to_datetime(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def parse_iso(text: str) -> int:
    """ISO 8601 with offset or 'Z' -> ms."""
    return to_ms(datetime.fromisoformat(text.replace('Z', '+00:00')))


def format_minute(ms: int) -> str:
    """'YYYY-MM-DDTHH:MM' in UTC, the time format of storage and API."""
    return to_datetime(ms).strftime('%Y-%m-%dT%H:%M')


def parse_minute(text: str) -> int:
    """'YYYY-MM-DDTHH:MM' (UTC) -> ms."""
    return to_ms(datetime.fromisoformat(text[:16]).replace(tzinfo=UTC))


def local_day(ms: int, tz: tzinfo) -> str:
    return to_datetime(ms).astimezone(tz).strftime('%Y-%m-%d')


def local_hour(ms: int, tz: tzinfo) -> int:
    return to_datetime(ms).astimezone(tz).hour


def is_weekend(ms: int, tz: tzinfo) -> bool:
    return to_datetime(ms).astimezone(tz).weekday() >= 5


def sun_elevation(ms: int, latitude: float, longitude: float) -> float:
    """Height of the sun above the horizon in degrees (an approximation, plenty to tell day from night).
    `ms` is the start of a quarter or hour; the middle of a quarter is used."""
    day_of_year = datetime.fromtimestamp(ms / 1000, UTC).timetuple().tm_yday
    declination = math.radians(23.44) * math.sin(math.radians(360 / 365 * (284 + day_of_year)))
    solar_hour = (ms / 3_600_000 + 0.125) % 24 + longitude / 15
    angle = math.radians(15 * (solar_hour - 12))
    lat = math.radians(latitude)
    s = math.sin(lat) * math.sin(declination) + math.cos(lat) * math.cos(declination) * math.cos(angle)
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))
