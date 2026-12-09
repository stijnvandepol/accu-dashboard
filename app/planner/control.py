"""Control: answers the Homey link's quarterly `stap` request (protocol v1, docs/OPDRACHT.md paragraph 7).

The link measures and executes; this module decides. One step:
  measurement -> plan (from cached prices and weather, so it answers within seconds) -> commands per battery.
It also returns the packet the dashboard storage expects, so history, plan and model stay filled once the
old Homey planner is switched off. Safety rules in Homey still have the last word.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from . import sources
from .config import PlannerConfig
from .core import AUTO, BatteryState, PlanError, PlanInput, PlanResult, make_plan
from .shadow import Connect, DbCache, KvRead, KvWrite, _history, load_config
from .timeutil import QUARTER_MS, format_minute, parse_iso, round_to

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_CLOCK_DIFFERENCE_MS = 5 * 60_000
REFRESH_WAIT_S = 2.0  # how long a step waits for fresh prices and weather before planning from the cache
STRATEGY_SAVINGS = 'maximale_besparing'
STRATEGY_ZERO = 'nul_op_de_meter'
ACTIONS = ('AUTO', 'VASTHOUDEN', 'LADEN', 'ONTLADEN')


class BadRequest(Exception):
    """The request does not follow the protocol (HTTP 400)."""


class NoPlan(Exception):
    """No plan can be made now (HTTP 503); the link falls back to its stored plan, then to AUTO."""


class SourceRefresher:
    """Refreshes prices and weather in a background thread, one run at a time.
    A step waits briefly for it, so it normally plans with fresh data but never hangs on a slow source."""

    def __init__(self, job: Callable[[int, PlannerConfig], None]):
        self._job = job
        self._lock = threading.Lock()
        self._running: threading.Event | None = None

    def refresh(self, now_ms: int, cfg: PlannerConfig, wait_s: float) -> None:
        with self._lock:
            done = self._running
            if done is None:
                done = self._running = threading.Event()
                threading.Thread(target=self._run, args=(now_ms, cfg, done), daemon=True).start()
        done.wait(wait_s)

    def _run(self, now_ms: int, cfg: PlannerConfig, done: threading.Event) -> None:
        try:
            self._job(now_ms, cfg)
        except Exception:  # noqa: BLE001  a failing source must never stop control
            log.exception('bronnen verversen mislukt')
        finally:
            with self._lock:
                self._running = None
            done.set()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _parse(request: dict) -> tuple[int, str, dict]:
    """Checks the envelope; returns (time ms, quarter, measurement)."""
    if request.get('v') != PROTOCOL_VERSION:
        raise BadRequest(f'versie {request.get("v")!r} wordt niet ondersteund, verwacht {PROTOCOL_VERSION}')
    try:
        now = parse_iso(request['t'])
    except (KeyError, TypeError, ValueError) as e:
        raise BadRequest('t ontbreekt of is geen tijd') from e
    if abs(now - _now_ms()) > MAX_CLOCK_DIFFERENCE_MS:
        raise BadRequest('de klok van de koppeling wijkt meer dan 5 minuten af')
    quarter = format_minute(now // QUARTER_MS * QUARTER_MS)
    if request.get('kwartier') != quarter:
        raise BadRequest(f'kwartier {request.get("kwartier")!r} hoort niet bij t, verwacht {quarter}')
    measurement = request.get('meting')
    if not isinstance(measurement, dict) or not isinstance(measurement.get('accus'), list):
        raise BadRequest('meting.accus ontbreekt')
    return now, quarter, measurement


def _plan_input(
    now: int, measurement: dict, cfg: PlannerConfig, history: list[list], solar_log: list[list], cache: sources.Cache
) -> PlanInput:
    meter = measurement.get('meter') or {}
    batteries = [b for b in measurement['accus'] if isinstance(b, dict) and isinstance(b.get('naam'), str)]
    return PlanInput(
        now_ms=now,
        config=cfg,
        prices=sources.frank_prices(now, cfg, cache, fetch=False),
        price_forecast=sources.price_forecast(now, cache, fetch=False),
        irradiance=sources.irradiance(now, cfg, cache, fetch=False),
        history=history,
        solar_log=solar_log,
        batteries=[
            BatteryState(
                b['naam'],
                _number(b.get('soc')),
                _number(b.get('w')),
                _number(b.get('noodstroom_w')),
                _number(b.get('temp')),
                _number(b.get('stil_s')),
            )
            for b in batteries
        ],
        grid_w=_number(meter.get('net_w')),
        phase_currents_a=[_number(a) for a in meter.get('fasen_a') or []],
        solar_w=_solar_w(measurement),
        previous_actions={b['naam']: b['laatste_opdracht'] for b in batteries if b.get('laatste_opdracht') in ACTIONS},
    )


def _solar_w(measurement: dict) -> float:
    return sum(_number(z.get('w')) or 0 for z in measurement.get('zon') or [] if isinstance(z, dict))


def _zero_on_the_meter(result: PlanResult) -> PlanResult:
    """Strategy 'nul op de meter': the batteries only follow the meter, the plan is kept for the forecast."""
    commands = [replace(c, action=AUTO, power_w=0, reason='strategie nul op de meter') for c in result.commands]
    return replace(result, action=AUTO, commands=commands, rows=[[r[0], AUTO, *r[2:]] for r in result.rows])


def _response(now: int, cfg: PlannerConfig, strategy: str, result: PlanResult) -> dict[str, Any]:
    valid_until = format_minute(now + cfg.command_seconds * 1000) + ':00Z'
    plan = [list(row) for row in result.rows]
    plan[0].append({c.battery: c.action for c in result.commands})  # only known for the running quarter
    return {
        'v': PROTOCOL_VERSION,
        'gemaakt': format_minute(now) + ':00Z',
        'strategie': strategy,
        'opdrachten': [
            {
                'naam': c.battery,
                'actie': c.action,
                'vermogen_w': c.power_w,
                'geldig_tot': valid_until,
                'reden': c.reason,
            }
            for c in result.commands
        ],
        'plan': plan,
        'adviezen': [],
        'waarschuwingen': result.warnings,
    }


def _storage_packet(
    now: int, quarter: str, request: dict, cfg: PlannerConfig, result: PlanResult, link: str
) -> dict[str, Any]:
    """The step in the shape /api/ingest stores, so the dashboard and the learning keep their data."""
    measurement = request['meting']
    meter = measurement.get('meter') or {}
    by_name: dict[str, dict] = {
        b['naam']: b for b in measurement['accus'] if isinstance(b, dict) and isinstance(b.get('naam'), str)
    }
    commands = {c.battery: c.action for c in result.commands}
    solar = _solar_w(measurement)
    price = result.rows[0][4]
    reading: dict[str, Any] = {
        't': quarter,
        'prijs': price,
        'net_w': meter.get('net_w'),
        'pv_w': solar,
        'actie': result.action,
        'afn': meter.get('afname_kwh'),
        'ter': meter.get('teruglevering_kwh'),
    }
    for column, name in enumerate(cfg.log_batteries, start=1):  # the history table has two battery columns
        b = by_name.get(name) or {}
        reading |= {
            f'soc{column}': b.get('soc'),
            f'w{column}': b.get('w'),
            f'in{column}': b.get('geladen_kwh'),
            f'uit{column}': b.get('ontladen_kwh'),
        }
    temperatures = [t for b in by_name.values() if (t := _number(b.get('temp'))) is not None]
    reading['temp'] = min(temperatures) if temperatures else None
    minimum = {b.name: b.min_pct for b in cfg.batteries}
    eta = result.efficiency
    return {
        'meting': reading,
        'plan': {
            'gemaakt': request['t'],
            'nBekend': result.known_quarters,
            'kosten': {'zonder': result.costs['without'], 'auto': result.costs['auto'], 'plan': result.costs['plan']},
            'slots': [
                [*row[:5], result.consumption_w[i], result.solar_forecast_w[i], row[6]]
                for i, row in enumerate(result.rows)
            ],
        },
        'status': {
            't': request['t'],
            'live': True,
            'actie': result.action,
            'uitvoer': f'container stuurt via {link}',
            'accus': [
                {
                    'naam': name,
                    'min': minimum.get(name),
                    'soc': b.get('soc'),
                    'w': b.get('w'),
                    'noodstroom_w': b.get('noodstroom_w'),
                    'temp': b.get('temp'),
                    'opdracht': commands.get(name),
                    'stil_s': b.get('stil_s'),
                }
                for name, b in by_name.items()
            ],
            'net_w': meter.get('net_w'),
            'pv_w': solar,
            'prijs': price,
            'fasen_a': meter.get('fasen_a') or [],
        },
        'model': {
            'eta': round_to(eta, 3),
            'eta_tekst': result.efficiency_source,
            'pvFactor': round_to(result.pv_factor, 2),
            'nKal': result.calibration_points,
            'cap_kwh': sum(b.capacity_kwh for b in cfg.batteries if b.controlled),
            'drempel': {'factor': round_to(1 / (eta * eta), 3), 'slijtage': cfg.wear_cost, 'marge': cfg.min_margin},
        },
        'profiel': {
            'werkdag': [round_to(x, 3) for x in result.profile['workday']],
            'weekend': [round_to(x, 3) for x in result.profile['weekend']],
        },
        'fout': '; '.join(result.warnings) or None,
        'historie': request.get('historie') if isinstance(request.get('historie'), dict) else None,
    }


def step(
    request: dict,
    connect: Connect,
    kv_read: KvRead,
    kv_write: KvWrite,
    refresher: SourceRefresher,
    latitude: float,
    longitude: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One quarter: returns (answer for the link, packet for the dashboard storage).
    Raises BadRequest or NoPlan; the link then falls back."""
    now, quarter, measurement = _parse(request)
    with connect() as con:
        cfg = load_config(con, kv_read, kv_write, latitude, longitude)
        cfg = cfg.with_overrides(kv_read(con, 'config')[0])  # settings last tuned by the weekly review
        strategy = kv_read(con, 'strategy')[0] or STRATEGY_SAVINGS
        history, solar_log = _history(con, quarter)
    refresher.refresh(now, cfg, REFRESH_WAIT_S)
    cache = DbCache(connect, kv_read, kv_write)
    try:
        result = make_plan(_plan_input(now, measurement, cfg, history, solar_log, cache))
    except PlanError as e:
        raise NoPlan(str(e)) from e
    if strategy == STRATEGY_ZERO:
        result = _zero_on_the_meter(result)
    link = str(request.get('koppeling') or 'onbekende koppeling')[:40]
    return _response(now, cfg, strategy, result), _storage_packet(now, quarter, request, cfg, result, link)
