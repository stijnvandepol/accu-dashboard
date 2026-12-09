"""
Laadplanner
===========

Ontvangt elk kwartier de data van de Homey-Laadplanner en toont die als dashboard:
het plan, voorspeld tegenover werkelijk, per dag en per week.

- Alleen de Python-standaardbibliotheek; draait direct op de officiële python-image.
- Opslag in SQLite (/data/accu.db).
- POST /api/ingest vraagt een token (DASHBOARD_TOKEN), lezen kan zonder (alleen op het thuisnetwerk).

Tijden worden opgeslagen in UTC als 'JJJJ-MM-DDTUU:MM' (begin van het kwartier).
"""

import base64
import binascii
import hmac
import json
import logging
import math
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from planner import __version__, control, settings, shadow, sources, week
from planner import score as score_log
from planner.config import battery_name
from planner.timeutil import get_tz

log = logging.getLogger('laadplanner')

# ---------------------------------------------------------------------
# Instellingen
# ---------------------------------------------------------------------
TOKEN = os.environ.get('DASHBOARD_TOKEN', '')
# wachtwoord voor het dashboard (de browser vraagt erom); leeg = iedereen op het netwerk kan meekijken
WACHTWOORD = os.environ.get('DASHBOARD_WACHTWOORD', '')
DB_PAD = os.environ.get('DASHBOARD_DB', '/data/accu.db')
POORT = int(os.environ.get('DASHBOARD_PORT', '8080'))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')


TZ = get_tz('Europe/Amsterdam')
# ligging, alleen voor de zonnestand (nachtwaarden van de omvormer wegfilteren); standaard midden-Nederland
LAT = float(os.environ.get('DASHBOARD_LAT', '52.1'))
LON = float(os.environ.get('DASHBOARD_LON', '5.2'))
MAX_BODY = 4 * 1024 * 1024        # 4 MB
ONTVANGST_OUD_MIN = 30            # langer niets van Homey gehoord: /health waarschuwt
VOORSPELLING_DAGEN = 400          # zo lang blijven oude voorspellingen bewaard

KWARTIER_VELDEN = ['prijs', 'net_w', 'pv_w', 'soc1', 'soc2', 'w1', 'w2',
                   'afn', 'ter', 'in1', 'uit1', 'in2', 'uit2', 'actie', 'temp']

# ---------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------
_lock = threading.Lock()


@contextmanager
def db():
    """Verbinding voor een blok: commit bij succes, rollback bij een fout, en daarna altijd dicht."""
    con = sqlite3.connect(DB_PAD, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PAD) or '.', exist_ok=True)
    with db() as con:
        con.executescript('''
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS kwartier (
                t TEXT PRIMARY KEY,
                prijs REAL, net_w REAL, pv_w REAL,
                soc1 REAL, soc2 REAL, w1 REAL, w2 REAL,
                afn REAL, ter REAL, in1 REAL, uit1 REAL, in2 REAL, uit2 REAL,
                actie TEXT, temp REAL
            );
            -- voorspelling zoals gemaakt bij het eerste plan van een dag (dag = lokale datum)
            CREATE TABLE IF NOT EXISTS voorspelling (
                dag TEXT, t TEXT,
                actie TEXT, accu_w REAL, soc REAL, prijs REAL,
                verbruik_w REAL, pv_w REAL, vsp INTEGER,
                PRIMARY KEY (dag, t)
            );
            CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, t TEXT);
        ''')
        shadow.init(con)


def kv_zet(con, k, v):
    con.execute('INSERT INTO kv (k, v, t) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v, t = excluded.t',
                (k, json.dumps(v), datetime.now(timezone.utc).isoformat()))


def kv_lees(con, k, standaard=None):
    r = con.execute('SELECT v, t FROM kv WHERE k = ?', (k,)).fetchone()
    return (json.loads(r['v']), r['t']) if r else (standaard, None)


def kwartier_upsert(con, t, waarden):
    """Voegt een kwartier toe of vult een bestaand kwartier aan. Lege velden overschrijven niets."""
    velden = [v for v in KWARTIER_VELDEN if waarden.get(v) is not None]
    if not velden:
        return
    kolommen = ', '.join(['t'] + velden)
    vraag = ', '.join(['?'] * (len(velden) + 1))
    bijwerken = ', '.join(f'{v} = excluded.{v}' for v in velden)
    con.execute(f'INSERT INTO kwartier ({kolommen}) VALUES ({vraag}) ON CONFLICT(t) DO UPDATE SET {bijwerken}',
                [t] + [waarden[v] for v in velden])


# ---------------------------------------------------------------------
# Hulpfuncties
# ---------------------------------------------------------------------
def getal(x):
    try:
        f = float(x)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def kw_tijd(s):
    """Normaliseert een tijd naar het begin van het kwartier in UTC: 'JJJJ-MM-DDTUU:MM'."""
    if not isinstance(s, str) or len(s) < 16:
        return None
    try:
        d = datetime.fromisoformat(s[:16]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    d = d.replace(minute=d.minute - d.minute % 15)
    return d.strftime('%Y-%m-%dT%H:%M')


def lokale_dag(dt_utc):
    return dt_utc.astimezone(TZ).strftime('%Y-%m-%d')


def dag_grenzen(dag):
    """UTC-begin en -eind van een lokale kalenderdag."""
    d = datetime.strptime(dag, '%Y-%m-%d').replace(tzinfo=TZ)
    return (d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M'),
            (d + timedelta(days=1)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M'))


def zon_hoogte(t):
    """Hoogte van de zon in graden (benadering, ruim voldoende om dag en nacht te scheiden)."""
    d = datetime.fromisoformat(t).replace(tzinfo=timezone.utc) + timedelta(minutes=7.5)
    n = d.timetuple().tm_yday
    decl = math.radians(23.44) * math.sin(math.radians(360 / 365 * (284 + n)))
    uur = d.hour + d.minute / 60 + LON / 15
    hoek = math.radians(15 * (uur - 12))
    lat = math.radians(LAT)
    s = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(hoek)
    return math.degrees(math.asin(max(-1, min(1, s))))


# ---------------------------------------------------------------------
# Ontvangen
# ---------------------------------------------------------------------
def eigen_accus(status, cfg):
    """De accu's uit een status, onder hun naam in het profiel. Een andere naam van dezelfde accu (zoals
    Venus1 van het oude Homey-script) wordt omgezet, een onbekende accu genegeerd en een accu telt maar een keer,
    zodat de bronnen elkaar nooit aanvullen of optellen."""
    uit = {}
    for a in (status or {}).get('accus') or []:
        naam = battery_name(cfg, a.get('naam')) if isinstance(a, dict) else None
        if naam:
            uit[naam] = {**a, 'naam': naam}
    return list(uit.values())


def verwerk(p):
    nu = datetime.now(timezone.utc)
    with _lock, db() as con:
        cfg = settings.read_profile(con, kv_lees)
        if isinstance(p.get('status'), dict):
            p = {**p, 'status': {**p['status'], 'accus': eigen_accus(p['status'], cfg)}}
        if isinstance(p.get('model'), dict):   # de capaciteit staat in het profiel, niet in wat er binnenkomt
            p = {**p, 'model': {**p['model'], 'cap_kwh': capaciteit(cfg)}}
        # 1. Historie (eens per uur meegestuurd): accu_log en lp_log uit Homey
        hist = p.get('historie') or {}
        for rij in hist.get('accu_log') or []:
            # [tijd, prijs, netW, afname, teruglevering,
            #  v1 %, v1 W, v1 geladen, v1 ontladen, v2 %, v2 W, v2 geladen, v2 ontladen]
            if not isinstance(rij, list) or len(rij) < 13:
                continue
            t = kw_tijd(rij[0])
            if t:
                kwartier_upsert(con, t, dict(zip(
                    ['prijs', 'net_w', 'afn', 'ter', 'soc1', 'w1', 'in1', 'uit1', 'soc2', 'w2', 'in2', 'uit2'],
                    [getal(x) for x in rij[1:13]], strict=True)))
        for rij in hist.get('lp_log') or []:
            # [tijd, net W, opwek W, accu %]; de omvormer geeft 's nachts soms onzin, dan telt 0
            if not isinstance(rij, list) or len(rij) < 3:
                continue
            t = kw_tijd(rij[0])
            pv = getal(rij[2])
            if t and pv is not None:
                kwartier_upsert(con, t, {'pv_w': pv if zon_hoogte(t) > 0 else 0})

        # 2. Meting van dit kwartier
        m = p.get('meting') or {}
        t = kw_tijd(m.get('t'))
        if t:
            w = {k: getal(m.get(k)) for k in KWARTIER_VELDEN if k != 'actie'}
            if w.get('pv_w') is not None and zon_hoogte(t) <= 0:
                w['pv_w'] = 0   # de omvormer geeft 's nachts onzin; de koppeling stuurt geen uurlog die dat herstelt
            w['actie'] = str(m['actie'])[:20] if m.get('actie') else None
            kwartier_upsert(con, t, w)

        # 3. Plan: laatste plan bewaren, en het eerste plan van elke dag als dagvoorspelling vastleggen
        plan = p.get('plan')
        if isinstance(plan, dict) and isinstance(plan.get('slots'), list):
            kv_zet(con, 'plan', plan)
            dag = lokale_dag(nu)
            heeft = con.execute('SELECT 1 FROM voorspelling WHERE dag = ? LIMIT 1', (dag,)).fetchone()
            if not heeft:
                for s in plan['slots']:
                    # [tijd, actie, accu W, accu %, prijs, verbruik W, opwek W, voorspeld]
                    if isinstance(s, list) and len(s) >= 8 and kw_tijd(s[0]):
                        con.execute('INSERT OR IGNORE INTO voorspelling VALUES (?,?,?,?,?,?,?,?,?)',
                                    (dag, kw_tijd(s[0]), str(s[1])[:20], getal(s[2]), getal(s[3]),
                                     getal(s[4]), getal(s[5]), getal(s[6]), 1 if s[7] else 0))
                grens = (nu - timedelta(days=VOORSPELLING_DAGEN)).strftime('%Y-%m-%d')
                con.execute('DELETE FROM voorspelling WHERE dag < ?', (grens,))

        # 4. Overige gegevens als geheel bewaren
        if p.get('score') is not None:   # het oude Homey-script houdt zelf het scorelog en de weekcontrole bij
            kv_zet(con, 'homey_score_t', int(nu.timestamp() * 1000))
            # per dag samenvoegen (Homey wint): dagen die de container zelf bijhield blijven staan bij terugdraaien
            eigen = kv_lees(con, 'score')[0]
            if isinstance(eigen, dict) and isinstance(p['score'], dict):
                samen = {**eigen, **p['score']}
                p = {**p, 'score': {dag: samen[dag] for dag in sorted(samen)[-score_log.KEEP_DAYS:]}}
        if isinstance(p.get('config'), dict):   # Homey kent alleen zijn eigen instellingen: de rest blijft staan
            eigen = kv_lees(con, 'config')[0]
            p = {**p, 'config': {**(eigen if isinstance(eigen, dict) else {}), **p['config']}}
        for k in ('status', 'score', 'week', 'week_log', 'config', 'profiel', 'model'):
            if p.get(k) is not None:
                kv_zet(con, k, p[k])
        kv_zet(con, 'fout', p.get('fout'))
        kv_zet(con, 'laatste_ontvangst', nu.isoformat())
        n = con.execute('SELECT COUNT(*) FROM kwartier').fetchone()[0]
    return {'ok': True, 'kwartieren': n}


# ---------------------------------------------------------------------
# Schaduwmodus: de container maakt zelf een plan en vergelijkt dat met dat van Homey
# ---------------------------------------------------------------------
SCHADUW_AAN = os.environ.get('DASHBOARD_SCHADUW', '1') != '0'
_schaduw = shadow.ShadowWorker(lambda p: shadow.run(p, db, kv_lees, kv_zet, LAT, LON))


# ---------------------------------------------------------------------
# Sturen: de Homey-koppeling vraagt elk kwartier wat de accu's moeten doen (protocol v1)
# ---------------------------------------------------------------------
_bronnen = control.SourceRefresher(
    lambda nu_ms, cfg: sources.refresh(nu_ms, cfg, shadow.DbCache(db, kv_lees, kv_zet)))


def api_stap(p, gemeten=True):
    """Maakt het plan voor dit kwartier, bewaart meting en plan voor het dashboard en geeft de opdrachten terug.
    gemeten=False: de meting is die van de vorige stap (bij een statusmelding) en wordt niet opnieuw bewaard."""
    antwoord, pakket = control.step(p, db, kv_lees, kv_zet, _bronnen, LAT, LON, measured_now=gemeten)
    if gemeten:
        verwerk(pakket)
        with db() as con:
            kv_zet(con, 'laatste_stap', antwoord['gemaakt'])
    return antwoord


STUURT_MAX_MIN = 20   # zo lang na de laatste stap geldt de container als degene die stuurt


def api_status(p):
    """Elke minuut van de koppeling: nieuwe opdrachten alleen als strategie of override veranderd is."""
    return control.status(p, db, kv_lees, kv_zet, lambda verzoek: api_stap(verzoek, gemeten=False))


def sturing_staat(con):
    """Strategie en override, of het dashboard mag wijzigen, en of de container op dit moment stuurt."""
    leeftijd = minuten_geleden(kv_lees(con, 'laatste_stap')[0])
    return control.read_state(con, kv_lees) | {
        'kan_wijzigen': bool(WACHTWOORD), 'stuurt': leeftijd is not None and leeftijd <= STUURT_MAX_MIN}


def api_sturing():
    with db() as con:
        return sturing_staat(con)


def api_sturing_zet(p):
    """Strategie of handmatige override vanuit het dashboard."""
    wijziging = {k: p[k] for k in ('strategie', 'override') if k in p}
    if not wijziging:
        raise control.BadRequest('geef strategie of override')
    with db() as con:
        control.set_state(con, kv_lees, kv_zet, wijziging, 'dashboard')
        staat = sturing_staat(con)
    log.info('sturing gewijzigd vanuit het dashboard: %s', wijziging)
    return staat


# ---------------------------------------------------------------------
# Wekelijkse controle: terugblik, weekvoorspelling en instellingen bijstellen
# ---------------------------------------------------------------------
CLAUDE_API_KEY = os.environ.get('CLAUDE_API_KEY', '')        # leeg = eigen berekening
CLAUDE_MODEL = os.environ.get('CLAUDE_MODEL', '') or week.DEFAULT_MODEL
WEEK_INTERVAL_S = 300
_week_lock = threading.Lock()


def weekcontrole(nu_ms=None, handmatig=False):
    """Draait de wekelijkse controle als het tijd is (of altijd bij handmatig). Geeft het weekverslag of None.
    Niet zolang het oude Homey-script zelf nog een scorelog levert, en alleen als de container stuurt."""
    nu_ms = int(time.time() * 1000) if nu_ms is None else nu_ms
    with _week_lock:
        with db() as con:
            cfg = shadow.load_config(con, kv_lees, kv_zet, LAT, LON)
            cfg = cfg.with_overrides(kv_lees(con, 'config')[0])
            vorige, score = kv_lees(con, 'week')[0], kv_lees(con, 'score')[0] or {}
            poging = kv_lees(con, 'week_poging')[0]
            homey = control.homey_owns_learning(con, kv_lees, nu_ms)
            stuurt = sturing_staat(con)['stuurt']
            profiel, model = kv_lees(con, 'profiel')[0] or {}, kv_lees(con, 'model')[0] or {}
            voorspelling = kv_lees(con, 'source_forecast')[0] if cfg.price_source != sources.SOURCE_FIXED else None
        prijzen = sources.price_records(nu_ms, cfg, shadow.DbCache(db, kv_lees, kv_zet))
        if homey:
            if handmatig:
                raise control.BadRequest('het Homey-script doet de weekcontrole nog zelf')
            return None
        laatst = vorige.get('t') if isinstance(vorige, dict) else None
        if not handmatig and not (stuurt and week.due(nu_ms, laatst, poging, get_tz(cfg.timezone))):
            return None
        with db() as con:
            kv_zet(con, 'week_poging', nu_ms)
        verslag, instellingen = week.review(
            nu_ms, cfg, score, sources.daily_weather(cfg), profiel, model, prijzen, voorspelling, vorige,
            CLAUDE_API_KEY, CLAUDE_MODEL)
        with db() as con:
            wie = 'Claude' if verslag['bron'].startswith('Claude') else 'weekcontrole'
            geldend = {naam: getattr(cfg, t.attr) for naam, t in week.LIMITS.items()}
            settings.write_config(con, kv_lees, kv_zet, instellingen, wie, verslag['waarom'], nu_ms, geldend)
            kv_zet(con, 'week', verslag)
            logboek = kv_lees(con, 'week_log')[0]
            logboek = logboek if isinstance(logboek, list) else []
            kv_zet(con, 'week_log', [*logboek, week.log_entry(verslag, instellingen)][-week.LOG_WEEKS:])
        log.info('weekcontrole: %s', verslag['samenvatting'])
        return verslag


def week_lus():
    while True:
        time.sleep(WEEK_INTERVAL_S)
        try:
            weekcontrole()
        except Exception:  # noqa: BLE001
            log.exception('weekcontrole mislukt')


def schaduw_plannen(p):
    """Laat de container zelf een plan maken voor dit pakket (op de achtergrond)."""
    if SCHADUW_AAN:
        _schaduw.submit(p)


# ---------------------------------------------------------------------
# Werkelijk verbruik per kwartier
# ---------------------------------------------------------------------
def met_verbruik(rijen):
    """Rekent per kwartier het werkelijke huisverbruik en de kosten uit, uit het verschil in tellerstanden.
    verbruik = van het net - naar het net + uit de accu's - in de accu's + opwek."""
    uit = []
    vorige = None
    for r in rijen:
        d = dict(r)
        d['verbruik_w'] = None
        d['afn_kwh'] = d['ter_kwh'] = None
        if vorige and vorige['afn'] is not None and d['afn'] is not None:
            dt = (datetime.fromisoformat(d['t']) - datetime.fromisoformat(vorige['t'])).total_seconds()
            if 840 <= dt <= 960:
                tellers = ['afn', 'ter', 'in1', 'uit1', 'in2', 'uit2']
                if all(vorige[k] is not None and d[k] is not None for k in tellers):
                    da = d['afn'] - vorige['afn']
                    dter = d['ter'] - vorige['ter']
                    accu = ((d['uit1'] - vorige['uit1']) + (d['uit2'] - vorige['uit2'])
                            - (d['in1'] - vorige['in1']) - (d['in2'] - vorige['in2']))
                    pv = (vorige['pv_w'] or 0) / 1000 * 0.25
                    v = da - dter + accu + pv
                    if 0 <= da < 5 and 0 <= dter < 5 and -0.2 <= v < 5:
                        d['verbruik_w'] = round(max(0, v) * 4000)
                        d['afn_kwh'] = round(da, 3)
                        d['ter_kwh'] = round(dter, 3)
        uit.append(d)
        vorige = d
    # de tellerstanden horen bij het begin van het kwartier: verbruik schuift een kwartier terug
    for i in range(len(uit) - 1):
        uit[i]['verbruik_w'] = uit[i + 1]['verbruik_w']
        uit[i]['afn_kwh'] = uit[i + 1]['afn_kwh']
        uit[i]['ter_kwh'] = uit[i + 1]['ter_kwh']
    if uit:
        uit[-1]['verbruik_w'] = uit[-1]['afn_kwh'] = uit[-1]['ter_kwh'] = None
    return uit


# ---------------------------------------------------------------------
# API
# ---------------------------------------------------------------------
def capaciteit(cfg):
    return round(sum(b.capacity_kwh for b in cfg.batteries if b.controlled), 2)


FOUT_SAMEN_S = 120   # een fout van dezelfde run als de ontvangst hoort daar nog bij


def actuele_fout(fout, laatste_ontvangst):
    """De laatste fout, alleen als hij niet achterhaald is. Een fout van het oude Homey-script begint met zijn
    tijd; is die ouder dan de laatste geslaagde ontvangst (op de marge van een run na), dan ging het daarna weer
    goed. Een fout zonder tijd (een waarschuwing van het plan) wordt bij elke ontvangst vervangen en is dus actueel."""
    if not isinstance(fout, str) or not fout.strip():
        return None
    try:
        t = datetime.fromisoformat(fout[:24].replace('Z', '+00:00'))
    except ValueError:
        return fout
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    try:
        ontvangen = datetime.fromisoformat(laatste_ontvangst)
    except (TypeError, ValueError):
        return fout
    return fout if (t - ontvangen).total_seconds() > -FOUT_SAMEN_S else None


def api_nu():
    with db() as con:
        cfg = settings.read_profile(con, kv_lees)
        plan, plan_t = kv_lees(con, 'plan')
        status, _ = kv_lees(con, 'status')
        fout, _ = kv_lees(con, 'fout')
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        score, _ = kv_lees(con, 'score', {})
        model, _ = kv_lees(con, 'model')
        vandaag = lokale_dag(datetime.now(timezone.utc))
        van, _tot = dag_grenzen(vandaag)
        # de laatste 12 uur aan metingen, voor de grafiek naast het plan
        sinds = (datetime.now(timezone.utc) - timedelta(hours=12)).strftime('%Y-%m-%dT%H:%M')
        rijen = met_verbruik(con.execute('SELECT * FROM kwartier WHERE t >= ? ORDER BY t', (sinds,)).fetchall())
    if isinstance(status, dict):   # ook een status die bewaard is voor de namen gelijkgetrokken werden
        status = {**status, 'accus': eigen_accus(status, cfg)}
    model = {**model, 'cap_kwh': capaciteit(cfg)} if isinstance(model, dict) else model
    capaciteiten = {b.name: b.capacity_kwh for b in cfg.batteries}
    return {'nu': datetime.now(timezone.utc).isoformat(), 'laatste_ontvangst': laatste, 'status': status,
            'fout': actuele_fout(fout, laatste), 'plan': plan, 'model': model, 'vandaag': vandaag,
            'capaciteiten': capaciteiten, 'score_vandaag': (score or {}).get(vandaag), 'recent': rijen}


def vergelijking(metingen, voorspelling):
    """Werkelijk tegenover voorspeld, per soort alleen over de kwartieren die gemeten zijn. De voorspelling voor
    de hele dag staat er los naast: een dag die nog bezig is, is anders altijd te hoog voorspeld."""
    vsp = {r['t']: r for r in voorspelling}

    def kwh(rijen, veld):
        waarden = [r[veld] for r in rijen if r.get(veld) is not None]
        return round(sum(waarden) / 4000, 2) if waarden else None

    def soort(veld):   # 'verbruik_w' en 'pv_w' heten in de metingen en in de voorspelling hetzelfde
        gemeten = [r for r in metingen if r.get(veld) is not None]
        werkelijk = kwh(gemeten, veld)
        zelfde = kwh([vsp[r['t']] for r in gemeten if r['t'] in vsp], veld)
        afwijking = round((zelfde - werkelijk) / werkelijk * 100) if zelfde is not None and werkelijk else None
        return {'kwartieren': len(gemeten), 'werkelijk': werkelijk, 'voorspeld': zelfde,
                'afwijking_pct': afwijking, 'voorspeld_dag': kwh(list(vsp.values()), veld)}

    return {'verbruik': soort('verbruik_w'), 'opwek': soort('pv_w')}


def api_dag(dag):
    """Eén lokale kalenderdag. Zonder datum de dag van vandaag; een datum zonder gegevens geeft een lege dag,
    nooit een andere dag; iets dat geen datum is, is een fout van de vrager."""
    if dag is None:
        dag = lokale_dag(datetime.now(timezone.utc))
    try:
        datetime.strptime(dag, '%Y-%m-%d')
    except (TypeError, ValueError):
        raise control.BadRequest('geen geldige datum (JJJJ-MM-DD)') from None
    van, tot = dag_grenzen(dag)
    with db() as con:
        rijen = con.execute('SELECT * FROM kwartier WHERE t >= ? AND t <= ? ORDER BY t', (van, tot)).fetchall()
        # voorspelling gemaakt op deze dag; anders die van de dag ervoor
        vorige_dag = (datetime.strptime(dag, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
        bron = None
        for d in (dag, vorige_dag):
            vsp = con.execute('SELECT * FROM voorspelling WHERE dag = ? AND t >= ? AND t < ? ORDER BY t',
                              (d, van, tot)).fetchall()
            if vsp:
                bron = d
                break
        score, _ = kv_lees(con, 'score', {})
        dagen = [r[0] for r in con.execute(
            "SELECT DISTINCT substr(t, 1, 10) FROM kwartier ORDER BY 1").fetchall()]
    metingen = [r for r in met_verbruik(rijen) if r['t'] < tot]
    voorspelling = [dict(r) for r in vsp] if bron else []
    return {'dag': dag, 'van': van, 'tot': tot, 'metingen': metingen, 'leeg': not metingen and not voorspelling,
            'voorspelling': voorspelling, 'voorspelling_van': bron,
            'vergelijking': vergelijking(metingen, voorspelling),
            'score': (score or {}).get(dag), 'eerste_dag': dagen[0] if dagen else None}


def api_week():
    with db() as con:
        score, _ = kv_lees(con, 'score', {})
        verslag, _ = kv_lees(con, 'week')
        week_log, _ = kv_lees(con, 'week_log', [])
        config_log, _ = kv_lees(con, settings.LOG_KEY, [])
        homey = control.homey_owns_learning(con, kv_lees, int(time.time() * 1000))
    return {'score': score or {}, 'week': verslag, 'week_log': week_log or [],
            'config_log': (config_log or [])[-20:], 'claude': bool(CLAUDE_API_KEY),
            'kan_draaien': bool(WACHTWOORD) and not homey}


# ---------------------------------------------------------------------
# Instellingen: huishoudprofiel, planner-instellingen, export/import en voorbeeldprofielen
# ---------------------------------------------------------------------
PROFIELEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'profiles')


def voorbeeldprofielen():
    uit = {}
    for bestand in sorted(os.listdir(PROFIELEN)) if os.path.isdir(PROFIELEN) else []:
        if bestand.endswith('.json'):
            with open(os.path.join(PROFIELEN, bestand), encoding='utf-8') as f:
                uit[bestand[:-5]] = json.load(f)
    return uit


def api_instellingen():
    with db() as con:
        profiel = settings.read_profile(con, kv_lees)
        waarden = settings.tunable_values(profiel, kv_lees(con, 'config')[0])
        logboek, _ = kv_lees(con, settings.LOG_KEY, [])
        strategie = control.read_state(con, kv_lees)['strategie']
        bevestigd = bool(kv_lees(con, 'setup_klaar')[0])
        stuurt = sturing_staat(con)['stuurt']
        homey_leert = control.homey_owns_learning(con, kv_lees, int(time.time() * 1000))
    veld = lambda grenzen: {k: {'min': v[0], 'max': v[1], 'label': v[2]} for k, v in grenzen.items()}  # noqa: E731
    return {
        'profiel': settings.profile_view(profiel),
        'velden': {'getallen': veld(settings.PROFILE_NUMBERS), 'vinkjes': settings.PROFILE_FLAGS,
                   'keuzes': {k: {'label': v[0], 'opties': v[1]} for k, v in settings.PROFILE_CHOICES.items()},
                   'accu': veld(settings.BATTERY_NUMBERS), 'max_accus': settings.MAX_BATTERIES},
        'instellingen': [{'naam': t.key, 'waarde': waarden[t.key], 'standaard': t.default, 'min': t.low, 'max': t.high}
                         for t in settings.TUNABLES],
        'strategie': strategie,
        'voorbeelden': [{'id': k, 'naam': v.get('naam', k), 'beschrijving': v.get('beschrijving', '')}
                        for k, v in voorbeeldprofielen().items()],
        'logboek': (logboek or [])[-30:],
        'kan_wijzigen': bool(WACHTWOORD),
        'bevestigd': bevestigd,
        'stuurt': stuurt,
        'homey_leert': homey_leert,
    }


def api_export():
    with db() as con:
        return settings.export(con, kv_lees, control.read_state(con, kv_lees)['strategie'])


def api_instellingen_zet(p):
    """Wijzigen vanuit het dashboard: profiel, planner-instellingen, een import of een voorbeeldprofiel.
    Alles of niets: bij een fout wordt er niets opgeslagen."""
    nu_ms = int(time.time() * 1000)
    with _lock, db() as con:
        if 'voorbeeld' in p or 'importeer' in p:
            if 'voorbeeld' in p:
                data = voorbeeldprofielen().get(str(p['voorbeeld']))
                if data is None:
                    raise settings.Invalid('onbekend voorbeeldprofiel')
                waarom = f'voorbeeldprofiel {p["voorbeeld"]}'
            else:
                data, waarom = p['importeer'], 'import'
            settings.import_(con, kv_lees, kv_zet, data, 'handmatig', waarom, nu_ms)
            if data.get('strategie') in control.STRATEGIES:
                control.set_state(con, kv_lees, kv_zet, {'strategie': data['strategie']}, 'dashboard')
        else:
            if not any(k in p for k in ('profiel', 'instellingen', 'bevestigd')):
                raise settings.Invalid('geef profiel of instellingen')
            waarden = settings.checked_tunables(p.get('instellingen') or {})
            profiel = settings.read_profile(con, kv_lees)
            geldend = settings.tunable_values(profiel, kv_lees(con, 'config')[0])
            if isinstance(p.get('profiel'), dict):
                settings.write_profile(con, kv_lees, kv_zet, p['profiel'], 'handmatig', None, nu_ms)
            if waarden:
                settings.write_config(con, kv_lees, kv_zet, waarden, 'handmatig', None, nu_ms, geldend)
        kv_zet(con, 'setup_klaar', True)
        kv_zet(con, 'control_pending', True)   # de koppeling krijgt bij de volgende status een nieuw plan
    log.info('instellingen gewijzigd vanuit het dashboard')
    return api_instellingen()


def api_weekcontrole(_p):
    """De weekcontrole nu draaien, vanuit het dashboard."""
    return {'week': weekcontrole(handmatig=True)}


def api_schaduw():
    with db() as con:
        samenvatting = shadow.summary(con)
        samenvatting['sources'], _ = kv_lees(con, sources.STATUS_KEY, {})
    return samenvatting


def minuten_geleden(iso):
    """Hoeveel minuten geleden een ISO-tijd was, of None."""
    if not iso:
        return None
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - t).total_seconds() / 60, 1)


def api_health():
    """Draait de server, en komt er nog data binnen? HTTP 200 zolang de database werkt;
    'status' zegt of er iets aandacht vraagt (Homey stil, bron onbereikbaar, schaduwplan mislukt)."""
    with db() as con:
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        bronnen, _ = kv_lees(con, sources.STATUS_KEY, {})
        laatste_stap, _ = kv_lees(con, 'laatste_stap')
        schaduw = con.execute('SELECT quarter, error FROM shadow ORDER BY quarter DESC LIMIT 1').fetchone()
    leeftijd = minuten_geleden(laatste)
    meldingen = []
    if leeftijd is None:
        meldingen.append('nog niets ontvangen van Homey')
    elif leeftijd > ONTVANGST_OUD_MIN:
        meldingen.append(f'{leeftijd:g} minuten niets ontvangen van Homey')
    if SCHADUW_AAN:
        meldingen += [f'{naam} niet bereikbaar: {b.get("error")}' for naam, b in (bronnen or {}).items()
                      if b.get('failures')]
        if schaduw and schaduw['error']:
            meldingen.append(f'laatste schaduwplan mislukt: {schaduw["error"]}')
    return {'ok': True, 'versie': __version__, 'status': 'waarschuwing' if meldingen else 'ok',
            'meldingen': meldingen, 'laatste_ontvangst': laatste, 'ontvangst_minuten_geleden': leeftijd,
            'schaduw': {'aan': SCHADUW_AAN, 'laatste_kwartier': schaduw['quarter'] if schaduw else None},
            'sturing': {'laatste_plan': laatste_stap, 'minuten_geleden': minuten_geleden(laatste_stap)},
            'bronnen': bronnen}


def api_model():
    with db() as con:
        config, _ = kv_lees(con, 'config', {})
        profiel, _ = kv_lees(con, 'profiel')
        model, _ = kv_lees(con, 'model')
        week, _ = kv_lees(con, 'week')
        n = con.execute('SELECT COUNT(*), MIN(t), MAX(t) FROM kwartier').fetchone()
    return {'config': config, 'profiel': profiel, 'model': model,
            'wijzigingen': (week or {}).get('wijzigingen'), 'waarom': (week or {}).get('waarom'),
            'opslag': {'kwartieren': n[0], 'van': n[1], 'tot': n[2]}}


# ---------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------
MIME = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
        '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.ico': 'image/x-icon'}


class Handler(BaseHTTPRequestHandler):
    server_version = f'Laadplanner/{__version__}'

    def log_message(self, fmt, *args):
        if os.environ.get('DASHBOARD_LOG'):
            log.info('%s %s', self.address_string(), fmt % args)

    def fout(self, code, melding):
        """Korte foutmelding naar buiten; de details staan in het log."""
        return self.stuur(code, {'fout': melding})

    def stuur(self, code, data, mime='application/json; charset=utf-8'):
        body = data if isinstance(data, bytes) else json.dumps(data, separators=(',', ':')).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def koppeling(self, functie, p):
        """Verzoek van de Homey-koppeling. Een fout geeft altijd een foutcode: de koppeling valt dan terug
        op haar bewaarde plan of op AUTO."""
        try:
            return self.stuur(200, functie(p))
        except control.BadRequest as e:
            return self.fout(400, str(e))
        except control.NoPlan as e:
            log.warning('geen plan voor de koppeling: %s', e)
            return self.fout(503, f'geen plan: {e}')
        except Exception:  # noqa: BLE001
            log.exception('verzoek van de koppeling mislukt')
            return self.fout(500, 'interne fout, zie het log van de container')

    def ingelogd(self):
        """Vraagt een wachtwoord als DASHBOARD_WACHTWOORD gezet is (HTTP Basic; de naam maakt niet uit)."""
        if not WACHTWOORD:
            return True
        soort, _, waarde = self.headers.get('Authorization', '').partition(' ')
        if soort.lower() != 'basic':
            return False
        try:
            _naam, _, wachtwoord = base64.b64decode(waarde, validate=True).decode('utf-8').partition(':')
        except (binascii.Error, UnicodeDecodeError):
            return False
        return hmac.compare_digest(wachtwoord.encode(), WACHTWOORD.encode())

    def vraag_wachtwoord(self):
        body = b'Wachtwoord nodig'
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="Laadplanner", charset="UTF-8"')
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        # /health blijft open: de healthcheck van Docker heeft geen wachtwoord
        if u.path != '/health' and not self.ingelogd():
            return self.vraag_wachtwoord()
        try:
            if u.path == '/api/nu':
                return self.stuur(200, api_nu())
            if u.path == '/api/dag':
                return self.stuur(200, api_dag((q.get('dag') or q.get('d') or [None])[0]))
            if u.path == '/api/week':
                return self.stuur(200, api_week())
            if u.path == '/api/model':
                return self.stuur(200, api_model())
            if u.path == '/api/instellingen':
                return self.stuur(200, api_instellingen())
            if u.path == '/api/instellingen/export':
                return self.stuur(200, api_export())
            if u.path == '/api/sturing':
                return self.stuur(200, api_sturing())
            if u.path == '/api/schaduw':
                return self.stuur(200, api_schaduw())
            if u.path == '/health':
                return self.stuur(200, api_health())
        except control.BadRequest as e:
            return self.fout(400, str(e))
        except Exception:  # noqa: BLE001
            log.exception('fout bij GET %s', u.path)
            return self.fout(500, 'interne fout, zie het log van de container')
        # statische bestanden
        naam = 'index.html' if u.path in ('/', '') else u.path.lstrip('/')
        pad = os.path.realpath(os.path.join(STATIC, naam))
        if not pad.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(pad):
            return self.stuur(404, {'fout': 'niet gevonden'})
        with open(pad, 'rb') as f:
            self.stuur(200, f.read(), MIME.get(os.path.splitext(pad)[1], 'application/octet-stream'))

    def lees_json(self):
        """Het JSON-object uit de body, of None nadat de foutmelding verstuurd is."""
        try:
            lengte = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            return self.fout(400, 'Content-Length is geen getal')
        if lengte <= 0:
            return self.fout(400, 'leeg verzoek')
        if lengte > MAX_BODY:
            return self.fout(413, 'te groot')
        try:
            p = json.loads(self.rfile.read(lengte))
        except (ValueError, UnicodeDecodeError):    # JSONDecodeError is een ValueError
            return self.fout(400, 'geen geldige JSON')
        if not isinstance(p, dict):
            return self.fout(400, 'geen JSON-object')
        return p

    def do_POST(self):
        pad = urlparse(self.path).path
        if pad in DASHBOARD_ACTIES:
            return self.dashboard_actie(DASHBOARD_ACTIES[pad])
        if pad not in ('/api/ingest', '/api/v1/stap', '/api/v1/status'):
            return self.stuur(404, {'fout': 'niet gevonden'})
        auth = self.headers.get('Authorization', '')
        if not TOKEN or not hmac.compare_digest(auth.encode(), ('Bearer ' + TOKEN).encode()):
            return self.stuur(401, {'fout': 'token klopt niet'})
        p = self.lees_json()
        if p is None:
            return None
        if pad == '/api/v1/stap':
            return self.koppeling(api_stap, p)
        if pad == '/api/v1/status':
            return self.koppeling(api_status, p)
        try:
            antwoord = verwerk(p)
        except (ValueError, TypeError, KeyError, AttributeError) as e:     # pakket klopt niet
            log.warning('ongeldig pakket van %s: %r', self.address_string(), e)
            return self.fout(400, f'pakket klopt niet: {type(e).__name__}')
        except Exception:  # noqa: BLE001
            log.exception('pakket verwerken mislukt')
            return self.fout(500, 'interne fout, zie het log van de container')
        schaduw_plannen(p)
        return self.stuur(200, antwoord)

    def dashboard_actie(self, functie):
        """Wijzigen vanuit het dashboard: alleen met het wachtwoord, en alleen vanaf de eigen pagina.
        De eigen header kan een andere website niet meesturen, dus die kan niet stiekem iets instellen."""
        if not WACHTWOORD:
            return self.fout(403, 'stel DASHBOARD_WACHTWOORD in om vanuit het dashboard te kunnen sturen')
        if not self.ingelogd():
            return self.vraag_wachtwoord()
        if self.headers.get('X-Laadplanner') != '1':
            return self.fout(403, 'alleen vanuit het dashboard')
        p = self.lees_json()
        if p is None:
            return None
        try:
            return self.stuur(200, functie(p))
        except (control.BadRequest, settings.Invalid) as e:
            return self.fout(400, str(e))
        except Exception:  # noqa: BLE001
            log.exception('actie vanuit het dashboard mislukt')
            return self.fout(500, 'interne fout, zie het log van de container')


DASHBOARD_ACTIES = {'/api/sturing': api_sturing_zet, '/api/weekcontrole': api_weekcontrole,
                    '/api/instellingen': api_instellingen_zet}


if __name__ == '__main__':
    logging.basicConfig(level=os.environ.get('DASHBOARD_LOGNIVEAU', 'INFO').upper(),
                        format='%(asctime)s %(levelname)-7s %(name)s: %(message)s')
    if not WACHTWOORD:
        log.info('DASHBOARD_WACHTWOORD is leeg: het dashboard is zonder wachtwoord te lezen')
    if not TOKEN:
        log.warning('DASHBOARD_TOKEN is leeg, Homey kan dan niets aanleveren')
    init_db()
    threading.Thread(target=week_lus, daemon=True, name='weekcontrole').start()
    bron = f'met Claude ({CLAUDE_MODEL})' if CLAUDE_API_KEY else 'eigen berekening (geen CLAUDE_API_KEY)'
    log.info('weekcontrole: %s', bron)
    log.info('Laadplanner %s luistert op poort %s, database %s', __version__, POORT, DB_PAD)
    ThreadingHTTPServer(('0.0.0.0', POORT), Handler).serve_forever()
