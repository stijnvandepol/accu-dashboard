"""The SQLite database (quarter readings, forecasts, key-value store) and the time helpers on top of it."""

import json
import logging
import math
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import conf
from planner import shadow

log = logging.getLogger('laadplanner')

# the columns soc1 .. uit2 of release 0.7.0 are no longer written: the batteries have their own table (battery_reading)
KWARTIER_VELDEN = ['prijs', 'net_w', 'pv_w', 'afn', 'ter', 'actie', 'temp']
BATTERY_VELDEN = ['soc', 'w', 'kwh_in', 'kwh_out']   # per battery per quarter

# ---------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------
_lock = threading.Lock()

@contextmanager
def db():
    """Verbinding voor een blok: commit bij succes, rollback bij een fout, en daarna altijd dicht."""
    con = sqlite3.connect(conf.DB_PAD, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()

SCHEMA = """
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
"""

# Schema changes after the first release, in order: (version, function(connection)).
# Version 1 is the schema of release 0.7.0 (SCHEMA above); an existing database is only stamped with it.
# A change is never edited afterwards: add a new version. The version lives in PRAGMA user_version.
def _migrate_battery_readings(con):
    """2: the readings of the batteries move from fixed columns (two batteries) to a table with a row per battery.
    The columns of the first battery belong to the first name in the profile's log_batteries, the second to the second
    (accu-1 and accu-2 by default). The old columns stay where they are, unused."""
    con.execute(
        'CREATE TABLE IF NOT EXISTS battery_reading ('
        't TEXT, name TEXT, soc REAL, w REAL, kwh_in REAL, kwh_out REAL, PRIMARY KEY (t, name))'
    )
    stored = con.execute("SELECT v FROM kv WHERE k = 'planner_config'").fetchone()
    names = [n for n in (json.loads(stored[0]).get('log_batteries') or [] if stored else []) if n]
    names = names[:2] or ['accu-1', 'accu-2']
    for index, name in enumerate(names, start=1):
        con.execute(
            f'INSERT OR IGNORE INTO battery_reading (t, name, soc, w, kwh_in, kwh_out) '
            f'SELECT t, ?, soc{index}, w{index}, in{index}, uit{index} FROM kwartier '
            f'WHERE soc{index} IS NOT NULL OR w{index} IS NOT NULL OR in{index} IS NOT NULL OR uit{index} IS NOT NULL',
            (name,),
        )


MIGRATIONS = [(2, _migrate_battery_readings)]


def schema_version():
    return MIGRATIONS[-1][0] if MIGRATIONS else 1


def _backup(old_version):
    """A copy of the database next to it before it is changed: accu.db.bak-v<old version>. Only once per version."""
    target = f'{conf.DB_PAD}.bak-v{old_version}'
    if os.path.exists(target):
        return
    source = sqlite3.connect(conf.DB_PAD)
    copy = sqlite3.connect(target)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    log.info('back-up van de database v%s gemaakt: %s', old_version, target)


def init_db():
    """Creates the database or brings an existing one to the current schema. Never loses data: an existing database
    is copied first when a migration is going to run."""
    os.makedirs(os.path.dirname(conf.DB_PAD) or '.', exist_ok=True)
    with db() as con:
        version = con.execute('PRAGMA user_version').fetchone()[0]
        existing = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'kwartier'").fetchone() is not None
    if version > schema_version():
        raise RuntimeError(
            f'de database hoort bij een nieuwere versie van Laadplanner '
            f'(schema {version}, deze versie kent {schema_version()})'
        )
    pending = [(v, fn) for v, fn in MIGRATIONS if v > max(version, 1)]
    if existing and pending:
        _backup(version)
    with db() as con:
        con.execute('PRAGMA journal_mode = WAL')
        con.executescript(SCHEMA)
        shadow.init(con)
        if version < 1:
            con.execute('PRAGMA user_version = 1')
    for v, fn in pending:
        with db() as con:   # one transaction per version: a failed migration changes nothing
            con.execute('BEGIN')   # explicit: Python does not open one before DDL
            fn(con)
            con.execute(f'PRAGMA user_version = {v}')
        log.info('database naar schema %s gebracht', v)
    ensure_token()


def ensure_token():
    """Makes sure conf.TOKEN is set: the environment wins, else the token kept in the database, else a new one."""
    if conf.TOKEN_FROM_ENV:
        return conf.TOKEN
    with db() as con:
        token = kv_lees(con, 'token')[0]
        if not isinstance(token, str) or len(token) < 20:
            token = secrets.token_urlsafe(24)
            kv_zet(con, 'token', token)
            log.info('nieuw token voor de Homey-koppeling gemaakt; het staat in de wizard van het dashboard')
    conf.TOKEN = token
    return token


def kv_zet(con, k, v):
    con.execute('INSERT INTO kv (k, v, t) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v, t = excluded.t',
                (k, json.dumps(v), datetime.now(timezone.utc).isoformat()))

def kv_lees(con, k, standaard=None):
    r = con.execute('SELECT v, t FROM kv WHERE k = ?', (k,)).fetchone()
    return (json.loads(r['v']), r['t']) if r else (standaard, None)

def battery_upsert(con, t, name, waarden):
    """Voegt de meting van een accu in een kwartier toe of vult die aan. Lege velden overschrijven niets."""
    velden = [v for v in BATTERY_VELDEN if waarden.get(v) is not None]
    if not velden:
        return
    kolommen = ', '.join(['t', 'name'] + velden)
    vraag = ', '.join(['?'] * (len(velden) + 2))
    bijwerken = ', '.join(f'{v} = excluded.{v}' for v in velden)
    con.execute(
        f'INSERT INTO battery_reading ({kolommen}) VALUES ({vraag}) ON CONFLICT(t, name) DO UPDATE SET {bijwerken}',
        [t, name] + [waarden[v] for v in velden],
    )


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
    return dt_utc.astimezone(conf.TZ).strftime('%Y-%m-%d')

def dag_grenzen(dag):
    """UTC-begin en -eind van een lokale kalenderdag."""
    d = datetime.strptime(dag, '%Y-%m-%d').replace(tzinfo=conf.TZ)
    return (d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M'),
            (d + timedelta(days=1)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M'))

def zon_hoogte(t):
    """Hoogte van de zon in graden (benadering, ruim voldoende om dag en nacht te scheiden)."""
    d = datetime.fromisoformat(t).replace(tzinfo=timezone.utc) + timedelta(minutes=7.5)
    n = d.timetuple().tm_yday
    decl = math.radians(23.44) * math.sin(math.radians(360 / 365 * (284 + n)))
    uur = d.hour + d.minute / 60 + conf.LON / 15
    hoek = math.radians(15 * (uur - 12))
    lat = math.radians(conf.LAT)
    s = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(hoek)
    return math.degrees(math.asin(max(-1, min(1, s))))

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
