"""Turns a fixture of the JavaScript planner (tests/fixtures/js_planner) into planner input,
and planner commands into the Homey flow cards the JavaScript planner would have sent."""

import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'app'))

from planner.config import PlannerConfig  # noqa: E402
from planner.kern import AccuState, Kwartierprijs, PlanInput  # noqa: E402
from planner.tijd import UUR_MS  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'js_planner')
IDS = {'accu-1': 'homey-id-venus1', 'accu-2': 'homey-id-venus2'}
P1, PV_GARAGE, PV_HUIS = 'homey-id-p1', 'homey-id-pv-garage', 'homey-id-pv-huis'


def ms(iso):
    return int(datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(timezone.utc).timestamp() * 1000)


def laad(naam):
    with open(os.path.join(FIXTURES, naam + '.json'), encoding='utf-8') as f:
        return json.load(f)


def namen():
    return sorted(f[:-5] for f in os.listdir(FIXTURES) if f.endswith('.json'))


def plan_input(fx):
    inv = fx['invoer']
    api, glob, dev = inv['api'], inv['globals'], inv['apparaten']
    prijzen = []
    for sleutel in sorted(k for k in api if k.startswith('frank:')):
        for x in api[sleutel]['data']['marketPrices']['electricityPrices']:
            prijzen.append(Kwartierprijs(ms(x['from']), x['marketPrice'], x['marketPriceTax'],
                                         x['sourcingMarkupPrice'], x['energyTaxPrice']))
    epex = api.get('epexpredictor')
    voorspelling = None if not isinstance(epex, dict) else [(ms(x['startsAt']), x['total']) for x in epex['prices']]
    h = api['open-meteo']['hourly']
    instraling = {ms(t + ':00Z') - UUR_MS: (g or 0) for t, g in zip(h['time'], h['global_tilted_irradiance'])}
    accus = []
    for naam, id_ in IDS.items():
        c = dev[id_]
        accus.append(AccuState(naam, c.get('measure_battery'), c.get('measure_power_ongrid'), c.get('measure_power_offgrid'),
                               c.get('measure_temperature'), c.get('last_message_received')))
    p1 = dev[P1]
    pv = (dev[PV_GARAGE].get('measure_power') or 0) + (dev[PV_HUIS].get('measure_devicecapabilities_number-custom_12.number1') or 0)
    cfg = PlannerConfig().met_overrides(glob.get('lp_config'))
    vorige = {naam: glob.get('laadplan_actie', {}).get(id_) for naam, id_ in IDS.items()}
    return PlanInput(
        nu=ms(inv['nu']), config=cfg, prijzen=prijzen, voorspelling=voorspelling, instraling=instraling,
        accu_log=glob.get('accu_log') or [], lp_log=glob.get('lp_log') or [], accus=accus,
        net_w=p1.get('measure_power'), fasen_a=[p1.get('measure_current.' + f) for f in ('l1', 'l2', 'l3')],
        pv_w=pv, vorige_opdrachten={k: v for k, v in vorige.items() if v})


def als_kaarten(opdrachten, seconden=960):
    """Planner commands -> the cards of the reference script (passive power: negative = charging)."""
    uit = []
    for o in opdrachten:
        id_ = IDS[o.naam]
        if o.actie == 'AUTO':
            uit.append({'id': id_ + ':marstek_auto_mode', 'args': {}})
        else:
            p = {'LADEN': -o.vermogen_w, 'ONTLADEN': o.vermogen_w, 'VASTHOUDEN': 0}[o.actie]
            uit.append({'id': id_ + ':marstek_passive_mode', 'args': {'power': p, 'seconds': seconden}})
    return uit


def js_kaarten(fx):
    return [k for k in fx['uitvoer']['opdrachten'] if 'marstek' in k['id']]


def vergelijk(fx, res):
    """Numbers per test case: how well the Python plan matches the JavaScript plan."""
    js, py = fx['uitvoer']['plan']['regels'], res.regels
    n = min(len(js), len(py))
    gelijk = sum(1 for a, b in zip(js, py) if a[1] == b[1])
    eerste4 = min(16, n)
    gelijk4 = sum(1 for a, b in zip(js[:eerste4], py[:eerste4]) if a[1] == b[1])
    max_prijs = max((abs(a[4] - b[4]) / a[4] for a, b in zip(js, py) if a[4]), default=0)
    max_soc = max((abs(a[3] - b[3]) for a, b in zip(js, py)), default=0)
    return {'regels_js': len(js), 'regels_py': len(py), 'gelijk_pct': 100 * gelijk / max(1, len(js)),
            'eerste4u': f'{gelijk4}/{eerste4}', 'eerste4u_ok': gelijk4 == eerste4,
            'prijs_max_afwijking_pct': 100 * max_prijs, 'soc_max_afwijking_punt': max_soc,
            'opdrachten_gelijk': als_kaarten(res.opdrachten) == js_kaarten(fx)}
