"""Fetches prices, price forecast and solar irradiance for the shadow planner, with simple caching.
The caller supplies `cache_get(key)` and `cache_set(key, value)`. Network errors fall back to the cache."""

import json
import logging
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from .kern import Kwartierprijs
from .tijd import UUR_MS, day_str, get_tz, local_hour

log = logging.getLogger('laadplanner.bronnen')
TIMEOUT_S = 10


def _post_json(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return json.load(r)


def _get_json(url):
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as r:
        return json.load(r)


def _ms(iso):
    return int(datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp() * 1000)


def frank_prijzen(nu_ms, cfg, cache_get, cache_set):
    """Frank Energie quarter prices for today and (after 13:00 local) tomorrow, cached per day."""
    tz = get_tz(cfg.tijdzone)
    vandaag, morgen = day_str(nu_ms, tz), day_str(nu_ms + 86400000, tz)
    cache = cache_get('bron_prijzen') or {}
    ruw = []
    for dag in (vandaag, morgen):
        lijst = cache.get(dag)
        if not isinstance(lijst, list) or len(lijst) < 92:
            if dag == morgen and local_hour(nu_ms, tz) < 13:
                continue
            try:
                q = ('query { marketPrices(date: "%s", resolution: PT15M) { electricityPrices '
                     '{ from till marketPrice marketPriceTax sourcingMarkupPrice energyTaxPrice } } }' % dag)
                j = _post_json('https://graphql.frankenergie.nl/', {'query': q})
                nieuw = (((j.get('data') or {}).get('marketPrices') or {}).get('electricityPrices')) or []
                if nieuw:
                    lijst = cache[dag] = nieuw
            except Exception as e:  # noqa: BLE001
                log.warning('prijzen ophalen mislukt voor %s: %s', dag, e)
        if isinstance(lijst, list):
            ruw += lijst
    cache_set('bron_prijzen', {k: v for k, v in cache.items() if k >= vandaag})
    return [Kwartierprijs(_ms(x['from']), x['marketPrice'], x['marketPriceTax'], x['sourcingMarkupPrice'], x['energyTaxPrice'])
            for x in ruw]


def prijsvoorspelling(nu_ms, cache_get, cache_set):
    """EpexPredictor market price forecast, cached for an hour; used up to 12 hours."""
    vs = cache_get('bron_voorspel')
    if not vs or nu_ms - vs['t'] > UUR_MS:
        try:
            j = _get_json('https://epexpredictor.batzill.com/prices?region=NL&unit=EUR_PER_KWH&timezone=UTC&hours=120')
            if isinstance(j.get('prices'), list) and j['prices']:
                vs = {'t': nu_ms, 'p': [[_ms(x['startsAt']), x['total']] for x in j['prices']]}
                cache_set('bron_voorspel', vs)
        except Exception as e:  # noqa: BLE001
            log.warning('prijsvoorspelling ophalen mislukt: %s', e)
    if vs and nu_ms - vs['t'] < 12 * UUR_MS:
        return [(t, p) for t, p in vs['p']]
    return None


def instraling(nu_ms, cfg, cache_get, cache_set):
    """Open-Meteo irradiance on the roof plane per hour (W/m2), cached for 3 hours."""
    c = cache_get('bron_gti')
    if c and nu_ms - c['t'] < 3 * UUR_MS:
        return {int(k): v for k, v in c['d'].items()}
    try:
        url = ('https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=global_tilted_irradiance'
               '&tilt=%s&azimuth=%s&past_days=5&forecast_days=5&timezone=UTC' % (cfg.lat, cfg.lon, cfg.dak_helling, cfg.dak_azimut))
        j = _get_json(url)
        gti = {_ms(t + ':00Z') - UUR_MS: (w or 0) for t, w in zip(j['hourly']['time'], j['hourly']['global_tilted_irradiance'])}
        cache_set('bron_gti', {'t': nu_ms, 'd': gti})
        return gti
    except Exception as e:  # noqa: BLE001
        log.warning('zonvoorspelling ophalen mislukt: %s', e)
        return {int(k): v for k, v in c['d'].items()} if c else {}
