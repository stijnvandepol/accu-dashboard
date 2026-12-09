"""Advice for other consumers than the batteries, sent along in the answer (`adviezen`).

For now one kind: preheating. A heat pump or air conditioner can store warmth in the house in a cheap quarter
before a more expensive period. The rule is the one of the reference script Klimaat-Regelaar.js, so that script
can later read the advice instead of working it out itself. The advice never changes the battery commands.

An advice is {'soort', 'apparaat', 'graden', 'tot', 'reden'}: `tot` is when it stops being valid, so a link that
reuses a stored answer does not keep following it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .timeutil import HOUR_MS, QUARTER_MS, format_minute, parse_minute

PREHEAT = 'voorverwarmen'
LOOK_AHEAD_HOURS = 12  # cheap = within the cheapest quarter of the prices of the coming 12 hours
SOON_HOURS = 3  # warmth from an air conditioner only lingers a few hours
MIN_RATIO = 1.25  # soon must be at least 25% more expensive, or preheating costs more than it saves
STRONG_RATIO = 1.5
DEGREES, DEGREES_STRONG = 1.0, 1.5
MIN_QUARTERS = 8
DISCHARGE = 'ONTLADEN'


def preheat(rows: Sequence[Sequence[Any]], quarter_ms: int) -> list[dict[str, Any]]:
    """Advice to heat a little extra now. rows are plan rows: [time UTC, action, ..., buy price at index 4]."""
    coming = [r for r in rows if quarter_ms <= parse_minute(r[0]) < quarter_ms + LOOK_AHEAD_HOURS * HOUR_MS]
    if len(coming) < MIN_QUARTERS or parse_minute(coming[0][0]) != quarter_ms:
        return []
    if coming[0][1] == DISCHARGE:
        # the plan discharges now: extra heating would drain the batteries for warmth. (The reference script looks
        # at the measured battery power instead, so it also skips this in AUTO; a reader can add that check.)
        return []
    prices = [r[4] for r in coming]
    now = prices[0]
    cheap_up_to = sorted(prices)[len(prices) // 4]
    peak_soon = max(prices[1 : 1 + SOON_HOURS * 4])
    if now <= 0:
        degrees, reason = DEGREES_STRONG, 'stroom is nu gratis of de prijs is negatief'
    elif now <= cheap_up_to and peak_soon >= now * MIN_RATIO:
        degrees = DEGREES_STRONG if peak_soon >= now * STRONG_RATIO else DEGREES
        more = round((peak_soon / now - 1) * 100)
        reason = f'goedkoop kwartier, binnen {SOON_HOURS} uur wordt het {more}% duurder'
    else:
        return []
    return [
        {
            'soort': PREHEAT,
            'apparaat': 'verwarming',
            'graden': degrees,
            'tot': format_minute(quarter_ms + QUARTER_MS) + ':00Z',
            'reden': reason,
        }
    ]
