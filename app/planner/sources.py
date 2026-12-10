"""External data for the planner: quarter prices (one of PRICE_SOURCES), a price forecast (EpexPredictor)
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
from datetime import datetime, tzinfo
from functools import partial
from typing import Any, Protocol

from .config import PlannerConfig
from .core import QuarterPrice
from .timeutil import (
    DAY_MS,
    HOUR_MS,
    QUARTER_MS,
    format_minute,
    get_tz,
    is_weekend,
    local_day,
    local_hour,
    parse_iso,
    to_ms,
)

log = logging.getLogger(__name__)

TIMEOUT_S = 10
FRANK_URL = 'https://graphql.frankenergie.nl/'
ENERGYZERO_URL = 'https://api.energyzero.nl/v1/energyprices'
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


# ---------------------------------------------------------------------------
# Prices: one function for the planner, a module-level entry per source
# ---------------------------------------------------------------------------
# A stored quarter is a dict in the shape Frank delivers: from, marketPrice (excl. VAT) and, when the source knows
# them, marketPriceTax, sourcingMarkupPrice and energyTaxPrice (incl. VAT). A source that only knows the market
# price leaves those out; VAT, markup and energy tax then come from the household profile.
SOURCE_FRANK, SOURCE_ENERGYZERO, SOURCE_FIXED = 'frank', 'energyzero', 'vast'
PRICE_SOURCES = {
    SOURCE_FRANK: 'Frank Energie (dynamisch, alles inbegrepen)',
    SOURCE_ENERGYZERO: 'Day-ahead via EnergyZero, met eigen opslag en belasting',
    SOURCE_FIXED: 'Vast tarief',
}
FIXED_DAYS_AHEAD = 8


def _frank_day(day: str, start_ms: int, end_ms: int) -> list[dict]:
    answer = _post_json(FRANK_URL, {'query': FRANK_QUERY % day})
    return (((answer.get('data') or {}).get('marketPrices') or {}).get('electricityPrices')) or []


def _energyzero_day(day: str, start_ms: int, end_ms: int) -> list[dict]:
    """Hourly day-ahead prices excl. VAT, repeated for the four quarters of each hour."""
    stamp = lambda ms: format_minute(ms) + ':00Z'  # noqa: E731
    query = urllib.parse.urlencode(
        {
            'fromDate': stamp(start_ms),
            'tillDate': stamp(end_ms - 60_000),
            'interval': 4,
            'usageType': 1,
            'inclBtw': 'false',
        }
    )
    quarters = []
    for hour in _get_json(f'{ENERGYZERO_URL}?{query}').get('Prices') or []:
        start = parse_iso(hour['readingDate'])
        if start_ms <= start < end_ms:
            quarters += [{'from': stamp(start + q * QUARTER_MS), 'marketPrice': float(hour['price'])} for q in range(4)]
    return sorted(quarters, key=lambda x: x['from'])


_DAY_SOURCES: dict[str, Callable[[str, int, int], list[dict]]] = {
    SOURCE_FRANK: _frank_day,
    SOURCE_ENERGYZERO: _energyzero_day,
}


def price_cache_key(source: str) -> str:
    return 'source_prices' if source == SOURCE_FRANK else f'source_prices_{source}'


def _local_midnight(day: str, tz: tzinfo) -> int:
    return to_ms(datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=tz))


def _fixed_price_at(t: int, cfg: PlannerConfig, tz: tzinfo) -> float:
    """The fixed price of the quarter starting at t: the night price in the night hours and all weekend, when set."""
    if cfg.fixed_price_night <= 0:
        return cfg.fixed_price
    hour, start, end = local_hour(t, tz), cfg.night_start_hour, cfg.night_end_hour
    night = (start <= hour or hour < end) if start > end else (start <= hour < end)
    return cfg.fixed_price_night if night or is_weekend(t, tz) else cfg.fixed_price


def _fixed_days(now_ms: int, cfg: PlannerConfig) -> dict[str, list[dict]]:
    """A fixed tariff needs no source: the same price for every quarter, far enough ahead for the horizon."""
    tz = get_tz(cfg.timezone)
    days: dict[str, list[dict]] = {}
    start = _local_midnight(local_day(now_ms, tz), tz)
    end = _local_midnight(local_day(now_ms + FIXED_DAYS_AHEAD * DAY_MS, tz), tz)
    for t in range(start, end, QUARTER_MS):
        days.setdefault(local_day(t, tz), []).append(
            {'from': format_minute(t) + ':00Z', 'marketPrice': _fixed_price_at(t, cfg, tz), 'feedIn': cfg.fixed_feed_in}
        )
    return days


def _fetched_days(now_ms: int, cfg: PlannerConfig, cache: Cache, fetch: bool) -> dict[str, list[dict]]:
    """Today and, after 13:00 local time, tomorrow. A complete day is cached for good.
    With fetch=False only the cache is read (for callers that must answer quickly)."""
    source = cfg.price_source
    tz = get_tz(cfg.timezone)
    today, tomorrow = local_day(now_ms, tz), local_day(now_ms + DAY_MS, tz)
    key = price_cache_key(source)
    days: dict[str, list] = cache.get(key) or {}
    for day in (today, tomorrow):
        prices = days.get(day)
        if isinstance(prices, list) and len(prices) >= FULL_DAY_QUARTERS:
            continue
        if not fetch or (day == tomorrow and local_hour(now_ms, tz) < TOMORROW_AFTER_HOUR):
            continue
        start = _local_midnight(day, tz)
        end = _local_midnight(local_day(start + 36 * HOUR_MS, tz), tz)  # the next local midnight, also on DST days
        try:
            fetched = _fetch(source, now_ms, cache, partial(_DAY_SOURCES[source], day, start, end))
        except SourceUnavailable:
            fetched = []  # use what is cached
        if fetched:
            days[day] = fetched
    if fetch:
        cache.set(key, {day: p for day, p in days.items() if day >= today})
    return {day: p for day, p in days.items() if day in (today, tomorrow) and isinstance(p, list)}


def price_records(now_ms: int, cfg: PlannerConfig, cache: Cache, fetch: bool = False) -> dict[str, list[dict]]:
    """Stored quarters per local day, completed with VAT, markup and energy tax from the profile where the
    source does not deliver them. The same shape for every source."""
    days = _fixed_days(now_ms, cfg) if cfg.price_source == SOURCE_FIXED else _fetched_days(now_ms, cfg, cache, fetch)
    fixed = cfg.price_source == SOURCE_FIXED
    complete = {
        'marketPriceTax': 0.0 if fixed else None,
        'sourcingMarkupPrice': 0.0 if fixed else cfg.price_markup,
        'energyTaxPrice': 0.0 if fixed else cfg.price_energy_tax,
    }
    return {
        day: [
            x
            if 'marketPriceTax' in x
            else {**x, **complete, 'marketPriceTax': 0.0 if fixed else x['marketPrice'] * cfg.vat}
            for x in quarters
        ]
        for day, quarters in days.items()
    }


def prices(now_ms: int, cfg: PlannerConfig, cache: Cache, fetch: bool = True) -> list[QuarterPrice]:
    """Quarter prices from the price source of the household, oldest first. Never beyond the planning horizon:
    a fixed tariff is known for ever, but the plan must stay as long as with any other source."""
    end = now_ms // QUARTER_MS * QUARTER_MS + cfg.horizon_hours * HOUR_MS
    return [
        QuarterPrice(
            parse_iso(x['from']),
            x['marketPrice'],
            x['marketPriceTax'],
            x['sourcingMarkupPrice'],
            x['energyTaxPrice'],
            x.get('feedIn'),
        )
        for _, quarters in sorted(price_records(now_ms, cfg, cache, fetch).items())
        for x in quarters
        if parse_iso(x['from']) < end
    ]


def forecast(now_ms: int, cfg: PlannerConfig, cache: Cache, fetch: bool = True) -> list[tuple[int, float]] | None:
    """Predicted market prices after the known ones; none for a fixed tariff."""
    return None if cfg.price_source == SOURCE_FIXED else price_forecast(now_ms, cache, fetch)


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
    status = cache.get(STATUS_KEY) or {}
    unused = [name for name in _DAY_SOURCES if name != cfg.price_source and name in status]
    if unused:  # a price source no longer in use must not keep reporting an old failure
        cache.set(STATUS_KEY, {name: state for name, state in status.items() if name not in unused})
    prices(now_ms, cfg, cache)
    forecast(now_ms, cfg, cache)
    irradiance(now_ms, cfg, cache)
