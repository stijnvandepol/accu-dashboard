"""
Accu-dashboard
==============

Ontvangt elk kwartier de data van de Homey-Laadplanner en toont die als dashboard:
het plan, voorspeld tegenover werkelijk, per dag en per week.

- Alleen de Python-standaardbibliotheek; draait direct op de officiële python-image.
- Opslag in SQLite (/data/accu.db).
- POST /api/ingest vraagt een token (DASHBOARD_TOKEN), lezen kan zonder (alleen op het thuisnetwerk).

Tijden worden opgeslagen in UTC als 'JJJJ-MM-DDTUU:MM' (begin van het kwartier).
"""

import hmac
import json
import math
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone, tzinfo
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

# ---------------------------------------------------------------------
# Instellingen
# ---------------------------------------------------------------------
TOKEN = os.environ.get('DASHBOARD_TOKEN', '')
DB_PAD = os.environ.get('DASHBOARD_DB', '/data/accu.db')
POORT = int(os.environ.get('DASHBOARD_PORT', '8080'))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')


class _Amsterdam(tzinfo):
    """Europe/Amsterdam zonder tijdzonedatabase: CET, en CEST van de laatste zondag van maart
    tot de laatste zondag van oktober (wissel om 01:00 UTC). Alleen gebruikt als zoneinfo ontbreekt."""

    @staticmethod
    def _laatste_zondag(jaar, maand):
        d = datetime(jaar, maand + 1, 1) - timedelta(days=1)
        return d - timedelta(days=(d.weekday() + 1) % 7)

    def _zomer_utc(self, utc):
        begin = self._laatste_zondag(utc.year, 3).replace(hour=1)
        eind = self._laatste_zondag(utc.year, 10).replace(hour=1)
        return begin <= utc < eind

    def utcoffset(self, dt):
        # lokale tijd: eerst als winter terugrekenen naar UTC, dan bepalen of het zomertijd is
        utc = dt.replace(tzinfo=None) - timedelta(hours=1)
        return timedelta(hours=2 if self._zomer_utc(utc) else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt):
        return 'CEST' if self.dst(dt) else 'CET'

    def fromutc(self, dt):
        utc = dt.replace(tzinfo=None)
        return (utc + timedelta(hours=2 if self._zomer_utc(utc) else 1)).replace(tzinfo=self)


try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo('Europe/Amsterdam')
except Exception:  # noqa: BLE001  geen tijdzonedatabase in de image
    TZ = _Amsterdam()
# ligging, alleen voor de zonnestand (nachtwaarden van de omvormer wegfilteren); standaard midden-Nederland
LAT = float(os.environ.get('DASHBOARD_LAT', '52.1'))
LON = float(os.environ.get('DASHBOARD_LON', '5.2'))
MAX_BODY = 4 * 1024 * 1024        # 4 MB
VOORSPELLING_DAGEN = 400          # zo lang blijven oude voorspellingen bewaard

KWARTIER_VELDEN = ['prijs', 'net_w', 'pv_w', 'soc1', 'soc2', 'w1', 'w2',
                   'afn', 'ter', 'in1', 'uit1', 'in2', 'uit2', 'actie', 'temp']

# ---------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------
_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB_PAD, timeout=10)
    con.row_factory = sqlite3.Row
    return con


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
def verwerk(p):
    nu = datetime.now(timezone.utc)
    with _lock, db() as con:
        # 1. Historie (eens per uur meegestuurd): accu_log en lp_log uit Homey
        hist = p.get('historie') or {}
        for rij in hist.get('accu_log') or []:
            # [tijd, prijs, netW, afname, teruglevering, v1 %, v1 W, v1 geladen, v1 ontladen, v2 %, v2 W, v2 geladen, v2 ontladen]
            if not isinstance(rij, list) or len(rij) < 13:
                continue
            t = kw_tijd(rij[0])
            if t:
                kwartier_upsert(con, t, dict(zip(
                    ['prijs', 'net_w', 'afn', 'ter', 'soc1', 'w1', 'in1', 'uit1', 'soc2', 'w2', 'in2', 'uit2'],
                    [getal(x) for x in rij[1:13]])))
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
        for k in ('status', 'score', 'week', 'week_log', 'config', 'profiel', 'model'):
            if p.get(k) is not None:
                kv_zet(con, k, p[k])
        kv_zet(con, 'fout', p.get('fout'))
        kv_zet(con, 'laatste_ontvangst', nu.isoformat())
        n = con.execute('SELECT COUNT(*) FROM kwartier').fetchone()[0]
    return {'ok': True, 'kwartieren': n}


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
                    accu = (d['uit1'] - vorige['uit1']) + (d['uit2'] - vorige['uit2']) - (d['in1'] - vorige['in1']) - (d['in2'] - vorige['in2'])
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
def api_nu():
    with db() as con:
        plan, plan_t = kv_lees(con, 'plan')
        status, _ = kv_lees(con, 'status')
        fout, _ = kv_lees(con, 'fout')
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        score, _ = kv_lees(con, 'score', {})
        model, _ = kv_lees(con, 'model')
        vandaag = lokale_dag(datetime.now(timezone.utc))
        # de laatste 12 uur aan metingen, voor de grafiek naast het plan
        sinds = (datetime.now(timezone.utc) - timedelta(hours=12)).strftime('%Y-%m-%dT%H:%M')
        rijen = met_verbruik(con.execute('SELECT * FROM kwartier WHERE t >= ? ORDER BY t', (sinds,)).fetchall())
    return {'nu': datetime.now(timezone.utc).isoformat(), 'laatste_ontvangst': laatste, 'status': status,
            'fout': fout, 'plan': plan, 'model': model, 'vandaag': vandaag,
            'score_vandaag': (score or {}).get(vandaag), 'recent': rijen}


def api_dag(dag):
    try:
        datetime.strptime(dag, '%Y-%m-%d')
    except (TypeError, ValueError):
        dag = lokale_dag(datetime.now(timezone.utc))
    van, tot = dag_grenzen(dag)
    with db() as con:
        rijen = con.execute('SELECT * FROM kwartier WHERE t >= ? AND t <= ? ORDER BY t', (van, tot)).fetchall()
        # voorspelling gemaakt op deze dag; anders die van de dag ervoor
        vorige_dag = (datetime.strptime(dag, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
        bron = None
        for d in (dag, vorige_dag):
            vsp = con.execute('SELECT * FROM voorspelling WHERE dag = ? AND t >= ? AND t < ? ORDER BY t', (d, van, tot)).fetchall()
            if vsp:
                bron = d
                break
        score, _ = kv_lees(con, 'score', {})
        dagen = [r[0] for r in con.execute(
            "SELECT DISTINCT substr(t, 1, 10) FROM kwartier ORDER BY 1").fetchall()]
    metingen = [r for r in met_verbruik(rijen) if r['t'] < tot]
    return {'dag': dag, 'van': van, 'tot': tot, 'metingen': metingen,
            'voorspelling': [dict(r) for r in vsp] if bron else [], 'voorspelling_van': bron,
            'score': (score or {}).get(dag), 'eerste_dag': dagen[0] if dagen else None}


def api_week():
    with db() as con:
        score, _ = kv_lees(con, 'score', {})
        week, _ = kv_lees(con, 'week')
        week_log, _ = kv_lees(con, 'week_log', [])
    return {'score': score or {}, 'week': week, 'week_log': week_log or []}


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
    server_version = 'AccuDashboard/1.0'
    timeout = 30  # trage of halve verbindingen niet eeuwig openhouden

    def log_message(self, fmt, *args):
        if os.environ.get('DASHBOARD_LOG'):
            super().log_message(fmt, *args)

    def stuur(self, code, data, mime='application/json; charset=utf-8'):
        body = data if isinstance(data, bytes) else json.dumps(data, separators=(',', ':')).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == '/api/nu':
                return self.stuur(200, api_nu())
            if u.path == '/api/dag':
                return self.stuur(200, api_dag((q.get('d') or [None])[0]))
            if u.path == '/api/week':
                return self.stuur(200, api_week())
            if u.path == '/api/model':
                return self.stuur(200, api_model())
            if u.path == '/health':
                return self.stuur(200, {'ok': True})
        except Exception as e:  # noqa: BLE001
            return self.stuur(500, {'fout': str(e)})
        # statische bestanden
        naam = 'index.html' if u.path in ('/', '') else u.path.lstrip('/')
        pad = os.path.realpath(os.path.join(STATIC, naam))
        if not pad.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(pad):
            return self.stuur(404, {'fout': 'niet gevonden'})
        with open(pad, 'rb') as f:
            self.stuur(200, f.read(), MIME.get(os.path.splitext(pad)[1], 'application/octet-stream'))

    def do_POST(self):
        if urlparse(self.path).path != '/api/ingest':
            return self.stuur(404, {'fout': 'niet gevonden'})
        auth = self.headers.get('Authorization', '')
        if not TOKEN or not hmac.compare_digest(auth.encode(), ('Bearer ' + TOKEN).encode()):
            return self.stuur(401, {'fout': 'token klopt niet'})
        try:
            lengte = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            lengte = 0
        if lengte <= 0 or lengte > MAX_BODY:
            return self.stuur(413, {'fout': 'te groot of leeg'})
        try:
            p = json.loads(self.rfile.read(lengte))
            if not isinstance(p, dict):
                raise ValueError('geen object')
            return self.stuur(200, verwerk(p))
        except Exception as e:  # noqa: BLE001
            return self.stuur(400, {'fout': str(e)})


if __name__ == '__main__':
    if not TOKEN:
        print('LET OP: DASHBOARD_TOKEN is leeg, Homey kan dan niets aanleveren.')
    init_db()
    print(f'Accu-dashboard luistert op poort {POORT}, database {DB_PAD}')
    ThreadingHTTPServer(('0.0.0.0', POORT), Handler).serve_forever()
