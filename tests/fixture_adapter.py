"""Turns a fixture of the JavaScript planner (tests/fixtures/js_planner) into planner input, and planner
commands into the Homey flow cards the JavaScript planner sends, so both can be compared."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'app'))

from planner.config import PlannerConfig  # noqa: E402
from planner.core import BatteryState, Command, PlanInput, PlanResult, QuarterPrice  # noqa: E402
from planner.timeutil import HOUR_MS, parse_iso  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / 'fixtures'
PLANNER_FIXTURES = FIXTURES / 'js_planner'
INGEST_FIXTURES = FIXTURES / 'js_ingest'
DEVICE_IDS = {'accu-1': 'homey-id-venus1', 'accu-2': 'homey-id-venus2'}
METER, SOLAR_GARAGE, SOLAR_HOUSE = 'homey-id-p1', 'homey-id-pv-garage', 'homey-id-pv-huis'
SOLAR_HOUSE_CAPABILITY = 'measure_devicecapabilities_number-custom_12.number1'
FIRST_HOURS = 16  # quarters


def names() -> list[str]:
    return sorted(p.stem for p in PLANNER_FIXTURES.glob('*.json'))


def load(name: str) -> dict[str, Any]:
    return json.loads((PLANNER_FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def load_ingest(name: str) -> dict[str, Any]:
    return json.loads((INGEST_FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def frank_prices(api: dict[str, Any]) -> list[QuarterPrice]:
    prices = []
    for key in sorted(k for k in api if k.startswith('frank:')):
        for x in api[key]['data']['marketPrices']['electricityPrices']:
            prices.append(
                QuarterPrice(
                    parse_iso(x['from']),
                    x['marketPrice'],
                    x['marketPriceTax'],
                    x['sourcingMarkupPrice'],
                    x['energyTaxPrice'],
                )
            )
    return prices


def price_forecast(api: dict[str, Any]) -> list[tuple[int, float]] | None:
    epex = api.get('epexpredictor')
    return [(parse_iso(x['startsAt']), x['total']) for x in epex['prices']] if isinstance(epex, dict) else None


def irradiance(api: dict[str, Any]) -> dict[int, float]:
    hourly = api['open-meteo']['hourly']
    return {
        parse_iso(t + ':00Z') - HOUR_MS: (g or 0)
        for t, g in zip(hourly['time'], hourly['global_tilted_irradiance'], strict=True)
    }


def plan_input(fixture: dict[str, Any]) -> PlanInput:
    inv = fixture['invoer']
    api, store, devices = inv['api'], inv['globals'], inv['apparaten']
    batteries = []
    for name, device_id in DEVICE_IDS.items():
        caps = devices[device_id]
        batteries.append(
            BatteryState(
                name,
                caps.get('measure_battery'),
                caps.get('measure_power_ongrid'),
                caps.get('measure_power_offgrid'),
                caps.get('measure_temperature'),
                caps.get('last_message_received'),
            )
        )
    meter = devices[METER]
    solar = (devices[SOLAR_GARAGE].get('measure_power') or 0) + (devices[SOLAR_HOUSE].get(SOLAR_HOUSE_CAPABILITY) or 0)
    previous = store.get('laadplan_actie', {})
    return PlanInput(
        now_ms=parse_iso(inv['nu']),
        config=PlannerConfig(solar_calibration='legacy').with_overrides(store.get('lp_config')),
        prices=frank_prices(api),
        price_forecast=price_forecast(api),
        irradiance=irradiance(api),
        history=store.get('accu_log') or [],
        solar_log=store.get('lp_log') or [],
        batteries=batteries,
        grid_w=meter.get('measure_power'),
        phase_currents_a=[meter.get(f'measure_current.{phase}') for phase in ('l1', 'l2', 'l3')],
        solar_w=solar,
        previous_actions={name: previous[i] for name, i in DEVICE_IDS.items() if previous.get(i)},
    )


def as_cards(commands: list[Command], seconds: int = 960) -> list[dict[str, Any]]:
    """Planner commands -> cards of the reference script (passive power: negative = charging)."""
    cards = []
    for c in commands:
        device_id = DEVICE_IDS[c.battery]
        if c.action == 'AUTO':
            cards.append({'id': f'{device_id}:marstek_auto_mode', 'args': {}})
        else:
            power = {'LADEN': -c.power_w, 'ONTLADEN': c.power_w, 'VASTHOUDEN': 0}[c.action]
            cards.append({'id': f'{device_id}:marstek_passive_mode', 'args': {'power': power, 'seconds': seconds}})
    return cards


def js_cards(fixture: dict[str, Any]) -> list[dict[str, Any]]:
    return [card for card in fixture['uitvoer']['opdrachten'] if 'marstek' in card['id']]


def compare(fixture: dict[str, Any], result: PlanResult) -> dict[str, Any]:
    """How well the Python plan matches the JavaScript plan of one test case."""
    js, py = fixture['uitvoer']['plan']['regels'], result.rows
    pairs = list(zip(js, py, strict=False))
    first = pairs[:FIRST_HOURS]
    return {
        'quarters': f'{len(py)}/{len(js)}',
        'same_pct': 100 * sum(a[1] == b[1] for a, b in pairs) / max(1, len(js)),
        'first_hours': f'{sum(a[1] == b[1] for a, b in first)}/{len(first)}',
        'max_price_deviation_pct': 100 * max((abs(a[4] - b[4]) / a[4] for a, b in pairs if a[4]), default=0),
        'max_soc_deviation': max((abs(a[3] - b[3]) for a, b in pairs), default=0),
        'same_commands': as_cards(result.commands) == js_cards(fixture),
    }
