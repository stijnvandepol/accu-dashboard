"""External data for the planner: quarter prices (Frank Energie), a price forecast (EpexPredictor)
and solar irradiance (Open-Meteo). Every source caches its answer; on a network error the cache is used.

The caller supplies a Cache: get(key) -> value or None, and set(key, value).
"""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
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


def frank_prices(now_ms: int, cfg: PlannerConfig, cache: Cache) -> list[QuarterPrice]:
    """Quarter prices for today and, after 13:00 local time, tomorrow. A complete day is cached for good."""
    tz = get_tz(cfg.timezone)
    today, tomorrow = local_day(now_ms, tz), local_day(now_ms + DAY_MS, tz)
    days: dict[str, list] = cache.get('source_prices') or {}
    raw: list[dict] = []
    for day in (today, tomorrow):
        prices = days.get(day)
        if not isinstance(prices, list) or len(prices) < FULL_DAY_QUARTERS:
            if day == tomorrow and local_hour(now_ms, tz) < TOMORROW_AFTER_HOUR:
                continue
            try:
                answer = _post_json(FRANK_URL, {'query': FRANK_QUERY % day})
                fetched = (((answer.get('data') or {}).get('marketPrices') or {}).get('electricityPrices')) or []
                if fetched:
                    prices = days[day] = fetched
            except Exception as e:  # noqa: BLE001  any failure: use what is cached
                log.warning('prijzen ophalen mislukt voor %s: %s', day, e)
        if isinstance(prices, list):
            raw += prices
    cache.set('source_prices', {day: p for day, p in days.items() if day >= today})
    return [
        QuarterPrice(
            parse_iso(x['from']), x['marketPrice'], x['marketPriceTax'], x['sourcingMarkupPrice'], x['energyTaxPrice']
        )
        for x in raw
    ]


def price_forecast(now_ms: int, cache: Cache) -> list[tuple[int, float]] | None:
    """Predicted market prices per quarter, refreshed every hour and used for at most 12 hours."""
    cached = cache.get('source_forecast')
    if not cached or now_ms - cached['t'] > EPEX_REFRESH_MS:
        try:
            answer = _get_json(EPEX_URL)
            if isinstance(answer.get('prices'), list) and answer['prices']:
                cached = {'t': now_ms, 'p': [[parse_iso(x['startsAt']), x['total']] for x in answer['prices']]}
                cache.set('source_forecast', cached)
        except Exception as e:  # noqa: BLE001
            log.warning('prijsvoorspelling ophalen mislukt: %s', e)
    if cached and now_ms - cached['t'] < EPEX_MAX_AGE_MS:
        return [(t, price) for t, price in cached['p']]
    return None


def irradiance(now_ms: int, cfg: PlannerConfig, cache: Cache) -> dict[int, float]:
    """Irradiance on the roof plane per hour (W/m2), keyed by the start of the hour.
    Open-Meteo gives the average over the preceding hour, hence the shift of one hour."""
    cached = cache.get('source_irradiance')
    if cached and now_ms - cached['t'] < IRRADIANCE_REFRESH_MS:
        return {int(k): v for k, v in cached['d'].items()}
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
    try:
        answer = _get_json(f'{OPEN_METEO_URL}?{query}')
        hourly = answer['hourly']
        by_hour = {
            parse_iso(t + ':00Z') - HOUR_MS: (w or 0)
            for t, w in zip(hourly['time'], hourly['global_tilted_irradiance'], strict=True)
        }
        cache.set('source_irradiance', {'t': now_ms, 'd': by_hour})
        return by_hour
    except Exception as e:  # noqa: BLE001
        log.warning('zonvoorspelling ophalen mislukt: %s', e)
        return {int(k): v for k, v in cached['d'].items()} if cached else {}
