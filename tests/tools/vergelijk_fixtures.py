"""Prints per test case how well the Python planner matches the JavaScript planner.
Run:  python tests/tools/vergelijk_fixtures.py"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import fixture_adapter as fa  # noqa: E402
from planner.kern import make_plan  # noqa: E402

print('| testgeval | kwartieren | zelfde actie | eerste 4 uur | max prijsafwijking | max accu-% verschil | opdrachten |')
print('|---|---|---|---|---|---|---|')
for naam in fa.namen():
    fx = fa.laad(naam)
    v = fa.vergelijk(fx, make_plan(fa.plan_input(fx)))
    print(f"| {naam} | {v['regels_py']}/{v['regels_js']} | {v['gelijk_pct']:.1f}% | {v['eerste4u']} | "
          f"{v['prijs_max_afwijking_pct']:.4f}% | {v['soc_max_afwijking_punt']:g} | {'gelijk' if v['opdrachten_gelijk'] else 'VERSCHILT'} |")
