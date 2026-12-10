"""Shadow mode: on every /api/ingest the container makes its own plan (own prices, weather and history)
and compares its decision with the one the Homey script just made. It controls nothing.

The ingest packet is the one the reference script homey/referentie/Laadplanner.js sends."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from . import sources
from .config import PlannerConfig, battery_name, from_dict, reference_household, to_dict
from .core import BatteryState, PlanError, PlanInput, PlanResult, make_plan
from .timeutil import format_minute, parse_iso

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow (
    quarter TEXT PRIMARY KEY,          -- UTC, start of the quarter
    homey_action TEXT,
    planner_action TEXT,
    same_action INTEGER,               -- 1 = same action for the running quarter
    plan_match_pct REAL,               -- same action over the overlapping plan
    first_hours_same INTEGER,          -- 1 = same action in every quarter of the first 4 hours
    homey_price REAL,
    planner_price REAL,
    differences TEXT,                  -- JSON: first differing quarters [[time, homey, planner], ...]
    commands TEXT,                     -- JSON: [[battery, action, power W, reason], ...]
    costs TEXT,
    warnings TEXT,
    duration_ms INTEGER,
    error TEXT
);
"""
KEEP_DAYS = 30
FIRST_HOURS_QUARTERS = 16
MAX_DIFFERENCES = 8
HISTORY_ROWS = 960

Connect = Callable[[], sqlite3.Connection]
KvRead = Callable[[sqlite3.Connection, str], tuple[Any, Any]]
KvWrite = Callable[[sqlite3.Connection, str, Any], None]


class DbCache:
    """sources.Cache on the key-value table; one short transaction per access."""

    def __init__(self, connect: Connect, kv_read: KvRead, kv_write: KvWrite):
        self._connect, self._read, self._write = connect, kv_read, kv_write

    def get(self, key: str) -> Any:
        with self._connect() as con:
            return self._read(con, key)[0]

    def set(self, key: str, value: Any) -> None:
        with self._connect() as con:
            self._write(con, key, value)


def init(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)


def load_config(
    con: sqlite3.Connection, kv_read: KvRead, kv_write: KvWrite, latitude: float, longitude: float
) -> PlannerConfig:
    """The household profile lives in the database; the first start stores the reference household.
    The location comes from the environment, so it never ends up in an export."""
    stored, _ = kv_read(con, 'planner_config')
    if not stored:
        stored = to_dict(reference_household())
        kv_write(con, 'planner_config', stored)
    return replace(from_dict(stored), latitude=latitude, longitude=longitude)


def _history(con: sqlite3.Connection, before: str, batteries: tuple[str, ...]) -> tuple[list[list], list[list]]:
    """History as the reference script sees it: finished quarters only. Per quarter the grid counters, then four
    columns for each battery of `batteries` (soc %, W, charged kWh, discharged kWh), None where nothing was kept."""
    rows = con.execute(
        'SELECT * FROM (SELECT * FROM kwartier WHERE t < ? ORDER BY t DESC LIMIT ?) ORDER BY t', (before, HISTORY_ROWS)
    ).fetchall()
    readings: dict[tuple[str, str], sqlite3.Row] = {}
    if rows:
        for r in con.execute('SELECT * FROM battery_reading WHERE t >= ? AND t < ?', (rows[0]['t'], before)):
            readings[(r['t'], r['name'])] = r
    history, solar = [], []
    for r in rows:
        row = [r['t'], r['prijs'], r['net_w'], r['afn'], r['ter']]
        socs = []
        for name in batteries:
            b = readings.get((r['t'], name))
            row += [b['soc'], b['w'], b['kwh_in'], b['kwh_out']] if b else [None] * 4
            if b and b['soc'] is not None:
                socs.append(b['soc'])
        history.append(row)
        solar.append([r['t'], r['net_w'], r['pv_w'], sum(socs) / len(socs) if socs else None])
    return history, solar


def _battery_name(packet_battery: dict, cfg: PlannerConfig) -> str | None:
    return battery_name(cfg, packet_battery.get('naam'))


def input_from_packet(
    packet: dict, cfg: PlannerConfig, history: list[list], solar_log: list[list], cache: sources.Cache
) -> PlanInput:
    status = packet.get('status') or {}
    now = parse_iso(status.get('t') or packet['plan']['gemaakt'])
    batteries = [
        BatteryState(name, b.get('soc'), b.get('w'), b.get('noodstroom_w'), b.get('temp'), b.get('stil_s'))
        for b in status.get('accus') or []
        if (name := _battery_name(b, cfg))
    ]
    previous = {
        name: b['opdracht'] for b in status.get('accus') or [] if (name := _battery_name(b, cfg)) and b.get('opdracht')
    }
    return PlanInput(
        now_ms=now,
        config=cfg.with_overrides(packet.get('config')),
        prices=sources.prices(now, cfg, cache),
        price_forecast=sources.forecast(now, cfg, cache),
        irradiance=sources.irradiance(now, cfg, cache),
        history=history,
        solar_log=solar_log,
        batteries=batteries,
        grid_w=status.get('net_w'),
        phase_currents_a=status.get('fasen_a') or [],
        solar_w=status.get('pv_w') or 0,
        previous_actions=previous,
    )


def compare(homey_slots: list[list], planner_rows: list[list]) -> dict[str, Any] | None:
    """Compares the plans quarter by quarter where they overlap. Index 0 is the time, 1 the action."""
    planner = {row[0]: row[1] for row in planner_rows}
    pairs = [(s[0], s[1], planner[s[0]]) for s in homey_slots if s[0] in planner]
    if not pairs:
        return None
    differences = [[t, homey, mine] for t, homey, mine in pairs if homey != mine]
    first_hours = pairs[:FIRST_HOURS_QUARTERS]
    return {
        'homey_action': pairs[0][1],
        'planner_action': pairs[0][2],
        'same_action': int(pairs[0][1] == pairs[0][2]),
        'plan_match_pct': 100 * (len(pairs) - len(differences)) / len(pairs),
        'first_hours_same': int(all(homey == mine for _, homey, mine in first_hours)),
        'differences': differences[:MAX_DIFFERENCES],
    }


def run(packet: dict, connect: Connect, kv_read: KvRead, kv_write: KvWrite, latitude: float, longitude: float) -> None:
    """Makes the shadow plan for one ingest packet and stores the comparison. Never raises."""
    started = time.monotonic()
    homey_slots = (packet.get('plan') or {}).get('slots')
    if not isinstance(homey_slots, list) or not homey_slots:
        return
    quarter = homey_slots[0][0]
    result: PlanResult | None = None
    comparison: dict[str, Any] | None = None
    error = None
    try:
        with connect() as con:
            cfg = load_config(con, kv_read, kv_write, latitude, longitude)
            history, solar_log = _history(con, quarter, cfg.log_batteries)
        # fetching prices and weather can take seconds: no transaction stays open meanwhile
        cache = DbCache(connect, kv_read, kv_write)
        result = make_plan(input_from_packet(packet, cfg, history, solar_log, cache))
        comparison = compare(homey_slots, result.rows)
    except PlanError as e:
        error = str(e)
    except Exception as e:  # noqa: BLE001  the shadow plan must never disturb the server
        log.exception('schaduwplan mislukt')
        error = f'{type(e).__name__}: {e}'
    _store(connect, quarter, homey_slots[0], result, comparison or {}, error, started)


def _store(
    connect: Connect,
    quarter: str,
    homey_first: list,
    result: PlanResult | None,
    comparison: dict,
    error: str | None,
    started: float,
) -> None:
    row = {
        'quarter': quarter,
        'homey_action': comparison.get('homey_action') or homey_first[1],
        'planner_action': comparison.get('planner_action'),
        'same_action': comparison.get('same_action'),
        'plan_match_pct': comparison.get('plan_match_pct'),
        'first_hours_same': comparison.get('first_hours_same'),
        'homey_price': homey_first[4] if len(homey_first) > 4 else None,
        'planner_price': result.rows[0][4] if result else None,
        'differences': json.dumps(comparison.get('differences') or []),
        'commands': (
            json.dumps([[c.battery, c.action, c.power_w, c.reason] for c in result.commands]) if result else None
        ),
        'costs': json.dumps(result.costs) if result else None,
        'warnings': json.dumps(result.warnings) if result else None,
        'duration_ms': int((time.monotonic() - started) * 1000),
        'error': error,
    }
    try:
        with connect() as con:
            con.execute(
                f'INSERT OR REPLACE INTO shadow ({", ".join(row)}) VALUES ({", ".join("?" * len(row))})',
                list(row.values()),
            )
            con.execute('DELETE FROM shadow WHERE quarter < ?', (format_minute(_now_ms() - KEEP_DAYS * 86_400_000),))
    except Exception:  # noqa: BLE001
        log.exception('schaduwplan opslaan mislukt')


def _now_ms() -> int:
    return int(time.time() * 1000)


def summary(con: sqlite3.Connection) -> dict[str, Any]:
    """Numbers for the dashboard: how often the decisions agree, and the latest differences."""
    totals = {}
    for label, hours in (('24h', 24), ('7d', 168), ('30d', 720)):
        since = format_minute(_now_ms() - hours * 3_600_000)
        n, same, match, first, errors = con.execute(
            'SELECT COUNT(*), SUM(same_action), AVG(plan_match_pct), SUM(first_hours_same), SUM(error IS NOT NULL) '
            'FROM shadow WHERE quarter >= ?',
            (since,),
        ).fetchone()
        totals[label] = {
            'quarters': n or 0,
            'same': same or 0,
            'plan_match_pct': match,
            'first_hours_same': first or 0,
            'errors': errors or 0,
        }
    differences = [
        dict(r)
        for r in con.execute(
            'SELECT quarter, homey_action, planner_action, homey_price, planner_price, plan_match_pct, '
            'differences, error '
            'FROM shadow WHERE same_action = 0 OR error IS NOT NULL ORDER BY quarter DESC LIMIT 15'
        )
    ]
    latest = con.execute('SELECT * FROM shadow ORDER BY quarter DESC LIMIT 1').fetchone()
    return {'totals': totals, 'differences': differences, 'latest': dict(latest) if latest else None}


class ShadowWorker:
    """Runs one shadow plan at a time in a background thread, so the ingest answers immediately.
    While a plan runs, only the newest waiting packet is kept."""

    def __init__(self, job: Callable[[dict], None]):
        self._job = job
        self._lock = threading.Lock()
        self._waiting: dict | None = None
        self._busy = False

    def submit(self, packet: dict) -> None:
        with self._lock:
            self._waiting = packet
            if self._busy:
                return
            self._busy = True
        threading.Thread(target=self._drain, name='shadow', daemon=True).start()

    def _drain(self) -> None:
        while True:
            with self._lock:
                packet, self._waiting = self._waiting, None
                if packet is None:
                    self._busy = False
                    return
            self._job(packet)
