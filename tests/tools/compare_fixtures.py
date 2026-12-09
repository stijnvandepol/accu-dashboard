"""Prints per test case how well the Python planner matches the JavaScript planner (Markdown table).

python tests/tools/compare_fixtures.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fixture_adapter as fa  # noqa: E402
from planner.core import make_plan  # noqa: E402

HEADER = (
    '| test case | quarters | same action | first 4 hours | max price deviation | max battery % deviation | commands |'
)
print(HEADER)
print('|---|---|---|---|---|---|---|')
for name in fa.names():
    fixture = fa.load(name)
    m = fa.compare(fixture, make_plan(fa.plan_input(fixture)))
    commands = 'same' if m['same_commands'] else 'DIFFERENT'
    print(
        f'| {name} | {m["quarters"]} | {m["same_pct"]:.1f}% | {m["first_hours"]} | '
        f'{m["max_price_deviation_pct"]:.4f}% | {m["max_soc_deviation"]:g} | {commands} |'
    )
