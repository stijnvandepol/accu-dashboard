"""Shadow mode: on every /api/ingest the container makes its own plan (own prices, weather and history)
and compares the decision with the one the Homey script just made. Nothing here controls anything."""

import json
import logging
import time
from dataclasses import replace
from datetime import datetime, timezone

from . import bronnen
from .config import from_dict, reference_household, to_dict
from .kern import AccuState, PlanError, PlanInput, make_plan
from .tijd import iso_min

log = logging.getLogger('laadplanner.schaduw')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS schaduw (
    t TEXT PRIMARY KEY,               -- quarter (UTC)
    js_actie TEXT, py_actie TEXT, gelijk INTEGER,
    overeen_pct REAL,                 -- same action over the overlapping plan (%)
    eerste4u_gelijk INTEGER,          -- 1 = same action in every quarter of the first 4 hours
    js_prijs REAL, py_prijs REAL,
    verschillen TEXT,                 -- JSON: first differing quarters [[t, js, py], ...]
    py_opdrachten TEXT, py_kosten TEXT, meldingen TEXT,
    ms INTEGER, fout TEXT
);
'''
# the Homey script of the reference household names its accus Venus1/Venus2
LEGACY_NAMEN = {'venus1': 'accu-1', 'venus2': 'accu-2'}


def init(con):
    con.executescript(SCHEMA)


def laad_config(con, kv_lees, kv_zet, lat, lon):
    """The household profile lives in the database; the first start seeds the reference household."""
    d, _ = kv_lees(con, 'planner_config')
    if not d:
        d = to_dict(reference_household())
        kv_zet(con, 'planner_config', d)
    return replace(from_dict(d), lat=lat, lon=lon)


def _accu_log(con, voor, n=960):
    """History as the reference script sees it: finished quarters only (before `voor`)."""
    rijen = con.execute('SELECT * FROM (SELECT * FROM kwartier WHERE t < ? ORDER BY t DESC LIMIT ?) ORDER BY t',
                        (voor, n)).fetchall()
    accu = [[r['t'], r['prijs'], r['net_w'], r['afn'], r['ter'], r['soc1'], r['w1'], r['in1'], r['uit1'],
             r['soc2'], r['w2'], r['in2'], r['uit2']] for r in rijen]
    lp = []
    for r in rijen:
        socs = [x for x in (r['soc1'], r['soc2']) if x is not None]
        lp.append([r['t'], r['net_w'], r['pv_w'], sum(socs) / len(socs) if socs else None])
    return accu, lp


def invoer_uit_ingest(p, cfg, accu_log, lp_log, cache_get, cache_set):
    st = p.get('status') or {}
    nu = int(datetime.fromisoformat((st.get('t') or p['plan']['gemaakt']).replace('Z', '+00:00')).timestamp() * 1000)
    accus = []
    for a in st.get('accus') or []:
        naam = LEGACY_NAMEN.get(str(a.get('naam', '')).lower())
        if naam:
            accus.append(AccuState(naam, a.get('soc'), a.get('w'), a.get('noodstroom_w'), a.get('temp'), a.get('stil_s')))
    return PlanInput(
        nu=nu, config=cfg.met_overrides(p.get('config')),
        prijzen=bronnen.frank_prijzen(nu, cfg, cache_get, cache_set),
        voorspelling=bronnen.prijsvoorspelling(nu, cache_get, cache_set),
        instraling=bronnen.instraling(nu, cfg, cache_get, cache_set),
        accu_log=accu_log, lp_log=lp_log, accus=accus, net_w=st.get('net_w'), fasen_a=st.get('fasen_a') or [],
        pv_w=st.get('pv_w') or 0,
        vorige_opdrachten={LEGACY_NAMEN.get(str(a.get('naam', '')).lower()): a.get('opdracht')
                           for a in st.get('accus') or [] if a.get('opdracht')})


def vergelijk(js_slots, py_regels):
    """js_slots: [time, action, ...] of the Homey script; py_regels: plan rows of the planner."""
    py = {r[0]: r for r in py_regels}
    paren = [(s[0], s[1], py[s[0]][1]) for s in js_slots if s[0] in py]
    if not paren:
        return None
    verschil = [[t, j, p] for t, j, p in paren if j != p]
    eerste = paren[:16]
    return {'overeen_pct': 100 * (len(paren) - len(verschil)) / len(paren),
            'eerste4u_gelijk': int(all(j == p for _, j, p in eerste)),
            'gelijk': int(paren[0][1] == paren[0][2]), 'js_actie': paren[0][1], 'py_actie': paren[0][2],
            'verschillen': verschil[:8]}


def draai(p, db, kv_lees, kv_zet, lat, lon):
    """Makes the shadow plan for one ingest payload and stores the comparison. Never raises."""
    t0 = time.time()
    plan = p.get('plan') or {}
    if not isinstance(plan.get('slots'), list) or not plan['slots']:
        return
    kwartier = plan['slots'][0][0]
    fout, res, vgl = None, None, None
    try:
        with db() as con:
            cfg = laad_config(con, kv_lees, kv_zet, lat, lon)
            accu_log, lp_log = _accu_log(con, kwartier)

        # fetching prices and weather can take seconds: one short transaction per cache access
        def cache_get(k):
            with db() as c:
                return kv_lees(c, k)[0]

        def cache_set(k, v):
            with db() as c:
                kv_zet(c, k, v)

        inp = invoer_uit_ingest(p, cfg, accu_log, lp_log, cache_get, cache_set)
        res = make_plan(inp)
        vgl = vergelijk(plan['slots'], res.regels)
    except PlanError as e:
        fout = str(e)
    except Exception as e:  # noqa: BLE001
        log.exception('schaduwplan mislukt')
        fout = f'{type(e).__name__}: {e}'
    try:
        with db() as con:
            con.execute('INSERT OR REPLACE INTO schaduw (t, js_actie, py_actie, gelijk, overeen_pct, eerste4u_gelijk, '
                        'js_prijs, py_prijs, verschillen, py_opdrachten, py_kosten, meldingen, ms, fout) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                kwartier, (vgl or {}).get('js_actie') or plan['slots'][0][1], (vgl or {}).get('py_actie'),
                (vgl or {}).get('gelijk'), (vgl or {}).get('overeen_pct'), (vgl or {}).get('eerste4u_gelijk'),
                plan['slots'][0][4], res.regels[0][4] if res else None,
                json.dumps((vgl or {}).get('verschillen') or []),
                json.dumps([[o.naam, o.actie, o.vermogen_w, o.reden] for o in res.opdrachten]) if res else None,
                json.dumps(res.kosten) if res else None, json.dumps(res.meldingen) if res else None,
                int((time.time() - t0) * 1000), fout))
            con.execute('DELETE FROM schaduw WHERE t < ?', (iso_min(int(time.time() * 1000) - 30 * 86400000),))
    except Exception:  # noqa: BLE001  a failing shadow plan must never disturb the server
        log.exception('schaduwplan opslaan mislukt')


def samenvatting(con):
    """Numbers for the dashboard."""
    def kop(sql, *a):
        return con.execute(sql, a).fetchone()
    nu = iso_min(int(time.time() * 1000))
    totaal = {}
    for naam, uren in (('24u', 24), ('7d', 168), ('30d', 720)):
        sinds = iso_min(int(time.time() * 1000) - uren * 3600000)
        r = kop('SELECT COUNT(*), SUM(gelijk), AVG(overeen_pct), SUM(eerste4u_gelijk), SUM(fout IS NOT NULL) '
                'FROM schaduw WHERE t >= ?', sinds)
        n = r[0] or 0
        totaal[naam] = {'n': n, 'gelijk': r[1] or 0, 'overeen_pct': r[2], 'eerste4u_gelijk': r[3] or 0, 'fouten': r[4] or 0}
    verschillen = [dict(r) for r in con.execute(
        'SELECT t, js_actie, py_actie, js_prijs, py_prijs, overeen_pct, verschillen, fout FROM schaduw '
        'WHERE gelijk = 0 OR fout IS NOT NULL ORDER BY t DESC LIMIT 15')]
    laatste = con.execute('SELECT * FROM schaduw ORDER BY t DESC LIMIT 1').fetchone()
    return {'totaal': totaal, 'verschillen': verschillen, 'laatste': dict(laatste) if laatste else None, 'nu': nu}
