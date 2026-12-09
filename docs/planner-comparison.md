# Laadplanner compared with other battery planners

Research from December 2026. Use it to decide what to improve. Claims about other projects link to their documentation;
points marked *(unverified)* come from general knowledge, not from their docs.

## Overview

| Planner | Method | Horizon / step | Losses | Wear cost | Value of energy at the end | Uncertainty |
|---|---|---|---|---|---|---|
| **Laadplanner** | dynamic programming, 80 levels | 72 h / 15 min | learned round trip, penalty below 250 W per battery | €0.02/kWh discharged | at the **lowest** buy price in the horizon | one scenario; option `VOORSPELLING_VERTROUWEN` |
| [Predbat](https://springfall2008.github.io/batpred/customisation/) | search over charge/export windows *(unverified)* | 48 h / 30 min plan, 5 min control | charge 3%, discharge 3%, inverter 4% | `metric_battery_cycle`, default 0 | `metric_battery_value_scaling` 1.0 | PV10 weight 0.15, load ×1.05, offset on unknown prices |
| [EMHASS](https://emhass.readthedocs.io/en/latest/advanced_math_model.html) | LP/MILP | 24 h or rolling (MPC) / 30 min | separate charge/discharge efficiency, inverter curves | weights, default 0 | end state = start state, or `soc_final` | ML or typical load forecast |
| [Victron Dynamic ESS](https://www.victronenergy.com/media/pg/Dynamic_ESS/en/setup-and-configuration.html) | proprietary | not stated | not documented | €0.02–0.08/kWh "typical", never 0 | cost of stored energy is an input | load = last 4 weeks |
| [OpenEMS / FENECON](https://docs.fenecon.de/en/fems/fems-app/time-of-use/App_TOU.html) | genetic algorithm | published prices / 15 min | in the grid-charge decision | not documented | not documented | learned PV and load; no grid charging above 90% |
| [evcc optimizer](https://docs.evcc.io/en/features/optimizer) | experimental | multi-day, 15 min then 1 h | – | – | – | historic load profile |
| [HomeWizard](https://helpdesk.homewizard.com/en/articles/14209959-how-does-the-battery-determine-when-to-charge-and-discharge) | proprietary | – | – | – | – | grid charging only on a "large enough" price difference |

What Laadplanner already has that the others do not document: learned efficiency, no grid charging in the cold,
fuse headroom per phase, and one battery regulating small loads.

## Measured on our ten test cases

**Value of energy at the end.** Every plan ends at the battery reserve, and leftover energy is already valued at the
lowest price in the horizon. A scaling factor (Predbat style) changed nothing, so it was not added.

**Trust in predicted prices** (`VOORSPELLING_VERTROUWEN`, added, default 1 = off). It pulls predicted prices (after the
published day-ahead prices) towards their mean. The current decision stayed the same in all ten cases; later in the
plan there were fewer charge quarters:

| Trust | Quarters with a different plan (of 154–229 predicted) | Charge quarters |
|---|---|---|
| 0.8 | 0–24 | −0 to −1 |
| 0.6 | 14–45 | −1 to −2 |
| 0.5 | 14–47 | −1 to −2 |

**Wear cost** (`SLIJTAGE`, already adjustable 0–0.06). Victron advises €0.02–0.08. A 5.12 kWh battery at roughly
€1,300–1,500 and 6,000 cycles costs about €0.04–0.05 per kWh *(price and cycles unverified)*. At 0.04 the plan charges
2–7 quarters less in eight of ten cases, and in one case (`kleine_vraag_een_accu`) the current decision becomes
VASTHOUDEN instead of AUTO. Raising it is a choice between battery life and small gains; decide on the score log.

## Not done yet, in order of value

1. **Feed-in price and feed-in costs after 2027.** The planner already switches export to market price + markup on
   1 January 2027. Supplier feed-in costs (terugleverkosten) are not modelled yet.
2. **A pessimistic scenario** for solar and consumption (Predbat: PV10 weight 0.15, consumption ×1.1), against empty
   evenings. About twice the computing time.
3. **Savings report** against "no battery" and "always AUTO" per day. The costs are already computed (`costs`).
4. **Efficiency per power level** and lower charge power near full (EMHASS), instead of a single threshold of 250 W.
5. **Selling to the grid** (Victron "trade"): after 2027 energy tax is not paid back on export, so this rarely pays
   for a home battery *(not calculated)*.

Changes that make the planner decide differently from the Homey script belong in phase 2. Judge them on the score
log with real prices, not on the test cases.
