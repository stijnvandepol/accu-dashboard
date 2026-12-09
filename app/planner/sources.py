"""External data for the planner: quarter prices (Frank Energie), a price forecast (EpexPredictor)
and solar irradiance (Open-Meteo). Every source caches its answer; on a network error the cache is used.

The caller supplies a Cache: get(key) -> value or None, and set(key, value).

After a failure a source waits before it tries again (5, 10, 20, 40, then every 60 minutes), so an outage does not
cause a request every quarter. The state per source is kept under STATUS_KEY for the dashboard and /health.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from collections.abc import Callable
from functools import partial
from typing import Any, Protocol

from .config import PlannerConfig
from .core import QuarterPrice
from .timeutil import DAY_MS, HOUR_MS, get_tz, local_day, local_hour, parse_iso

log = logging.getLogger(__name__)

TIMEOUT_S = 10
FRANK_URL = 'https://graphql.frankenergie.nl/'
FRANK_QUERY = (
    'query { marketPrices(date: "%s", resolution: PT15M) { electricityPrices '
    '{ from till marketPrice marketPriceTax sourcingMarkupPrice energyTaxPrice } } }'
)
TOMORROW_AFTER_HOUR = 13  # day-ahead prices are published around 13:00 local time
FULL_DAY_QUARTERS = 92  # fewer cached quarters: fetch the day again
EPEX_URL = 'https://epexpredictor.batzill.com/prices?region=NL&unit=EUR_PER_KWH&timezone=UTC&hours=120'
EPEX_REFRESH_MS = HOUR_MS
EPEX_MAX_AGE_MS = 12 * HOUR_MS
OPEN_METEO_URL = 'https://api.open-meteo.com/v1/forecast'
IRRADIANCE_REFRESH_MS = 3 * HOUR_MS
BACKOFF_FIRST_MS = 5 * 60_000
BACKOFF_MAX_MS = HOUR_MS
STATUS_KEY = 'source_status'


class Cache(Protocol):
    def get(self, key: str) -> Any: ...
    def set(self, key: str, value: Any) -> None: ...


def _post_json(url: str, body: dict) -> Any:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        return json.load(response)


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:
        return json.load(response)


class SourceUnavailable(Exception):
    """The source failed just now, or is still waiting after an earlier failure."""


def _fetch[T](name: str, now_ms: int, cache: Cache, request: Callable[[], T]) -> T:
    """Runs one request for a source with a waiting time after failures, and records the outcome."""
    status: dict[str, dict] = cache.get(STATUS_KEY) or {}
    state = status.get(name) or {}
    if state.get('retry_at', 0) > now_ms:
        raise SourceUnavailable(name)
    try:
        result = request()
    except Exception as e:  # noqa: BLE001  network, HTTP and parse errors all mean: not available
        failures = state.get('failures', 0) + 1
        wait_ms = min(BACKOFF_MAX_MS, BACKOFF_FIRST_MS * 2 ** (failures - 1))
        status[name] = {
            'ok_at': state.get('ok_at'),
            'failures': failures,
            'retry_at': now_ms + wait_ms,
            'error': f'{type(e).__name__}: {e}'[:200],
        }
        cache.set(STATUS_KEY, status)
        log.warning(
            '%s niet bereikbaar (%d keer), volgende poging over %d min: %s', name, failures, wait_ms // 60_000, e
        )
        raise SourceUnavailable(name) from e
    status[name] = {'ok_at': now_ms, 'failures': 0}
    cache.set(STATUS_KEY, status)
    return result


def frank_prices(now_ms: int, cfg: PlannerConfig, cache: Cache, fetch: bool = True) -> list[QuarterPrice]:
    """Quarter prices for today and, after 13:00 local time, tomorrow. A complete day is cached for good.
    With fetch=False only the cache is read (for callers that must answer quickly)."""
    tz = get_tz(cfg.timezone)
    today, tomorrow = local_day(now_ms, tz), local_day(now_ms + DAY_MS, tz)
    days: dict[str, list] = cache.get('source_prices') or {}
    raw: list[dict] = []
    for day in (today, tomorrow):
        prices = days.get(day)
        if not isinstance(prices, list) or len(prices) < FULL_DAY_QUARTERS:
            if day == tomorrow and local_hour(now_ms, tz) < TOMORROW_AFTER_HOUR:
                continue
            if fetch:
                try:
                    request = partial(_post_json, FRANK_URL, {'query': FRANK_QUERY % day})
                    answer = _fetch('frank', now_ms, cache, request)
                except SourceUnavailable:
                    answer = {}  # use what is cached
                fetched = (((answer.get('data') or {}).get('marketPrices') or {}).get('electricityPrices')) or []
                if fetched:
                    prices = days[day] = fetched
        if isinstance(prices, list):
            raw += prices
    if fetch:
        cache.set('source_prices', {day: p for day, p in days.items() if day >= today})
    return [
        QuarterPrice(
            parse_iso(x['from']), x['marketPrice'], x['marketPriceTax'], x['sourcingMarkupPrice'], x['energyTaxPrice']
        )
        for x in raw
    ]


def price_forecast(now_ms: int, cache: Cache, fetch: bool = True) -> list[tuple[int, float]] | None:
    """Predicted market prices per quarter, refreshed every hour and used for at most 12 hours."""
    cached = cache.get('source_forecast')
    if fetch and (not cached or now_ms - cached['t'] > EPEX_REFRESH_MS):
        try:
            answer = _fetch('epexpredictor', now_ms, cache, lambda: _get_json(EPEX_URL))
        except SourceUnavailable:
            answer = {}
        if isinstance(answer.get('prices'), list) and answer['prices']:
            cached = {'t': now_ms, 'p': [[parse_iso(x['startsAt']), x['total']] for x in answer['prices']]}
            cache.set('source_forecast', cached)
    if cached and now_ms - cached['t'] < EPEX_MAX_AGE_MS:
        return [(t, price) for t, price in cached['p']]
    return None


def irradiance(now_ms: int, cfg: PlannerConfig, cache: Cache, fetch: bool = True) -> dict[int, float]:
    """Irradiance on the roof plane per hour (W/m2), keyed by the start of the hour.
    Open-Meteo gives the average over the preceding hour, hence the shift of one hour."""
    cached = cache.get('source_irradiance')
    if cached and (not fetch or now_ms - cached['t'] < IRRADIANCE_REFRESH_MS):
        return {int(k): v for k, v in cached['d'].items()}
    if not fetch:
        return {}
    query = urllib.parse.urlencode(
        {
            'latitude': cfg.latitude,
            'longitude': cfg.longitude,
            'hourly': 'global_tilted_irradiance',
            'tilt': cfg.roof_tilt,
            'azimuth': cfg.roof_azimuth,
            'past_days': 5,
            'forecast_days': 5,
            'timezone': 'UTC',
        }
    )

    def request() -> dict[int, float]:
        hourly = _get_json(f'{OPEN_METEO_URL}?{query}')['hourly']
        return {
            parse_iso(t + ':00Z') - HOUR_MS: (w or 0)
            for t, w in zip(hourly['time'], hourly['global_tilted_irradiance'], strict=True)
        }

    try:
        by_hour = _fetch('open-meteo', now_ms, cache, request)
    except SourceUnavailable:
        return {int(k): v for k, v in cached['d'].items()} if cached else {}
    cache.set('source_irradiance', {'t': now_ms, 'd': by_hour})
    return by_hour


def daily_weather(cfg: PlannerConfig) -> dict[str, dict[str, float | None]]:
    """Mean temperature (C) and solar radiation (MJ/m2) per local day: 14 days back and 7 ahead, for the
    weekly review. Empty when the source cannot be reached."""
    url = (
        f'{OPEN_METEO_URL}?latitude={cfg.latitude}&longitude={cfg.longitude}'
        '&daily=temperature_2m_mean,shortwave_radiation_sum&past_days=14&forecast_days=8'
        f'&timezone={urllib.parse.quote(cfg.timezone, safe="")}'
    )
    try:
        daily = _get_json(url)['daily']
        return {
            day: {'temp': daily['temperature_2m_mean'][i], 'straling': daily['shortwave_radiation_sum'][i]}
            for i, day in enumerate(daily['time'])
        }
    except Exception as e:  # noqa: BLE001  the review then forecasts without temperature
        log.warning('weer per dag niet bereikbaar: %s', type(e).__name__)
        return {}


def refresh(now_ms: int, cfg: PlannerConfig, cache: Cache) -> None:
    """Brings all caches up to date; can take seconds per source."""
    frank_prices(now_ms, cfg, cache)
    price_forecast(now_ms, cache)
    irradiance(now_ms, cfg, cache)
