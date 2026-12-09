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

## Options added after this comparison

All are off by default, so the planner keeps deciding like the Homey script. Set them in the household profile.

| Setting | Range | Default | What it does |
|---|---|---|---|
| `VOORSPELLING_VERTROUWEN` | 0.5–1 | 1 | Pulls predicted prices towards their mean. |
| `TERUGLEVERKOSTEN` | 0–0.30 €/kWh | 0 | What the supplier charges per exported kWh after net metering ends; lowers the value of export, so storing solar is worth more. |
| `VOORZICHTIG` | 0–0.5 | 0 | Weight of a pessimistic scenario (30% less sun, 10% more consumption) in the forecast. The running quarter is measured and stays as it is. |
| `LADEN_AFBOUWEN_VANAF` | 80–100 % | 100 | Above this level the charge power drops linearly to a quarter at full, as batteries do. Makes charge times near full realistic. |
| `solar_per_quarter` (profile field) | on/off | off | Spreads the hourly irradiance smoothly over the quarters, so sunrise and sunset are followed better. |

Measured on `winter_avondpiek_middag`: `VOORZICHTIG` 0.5 changes 84 of the plan rows and `LADEN_AFBOUWEN_VANAF` 80
changes 13; the current decision stays LADEN. `TERUGLEVERKOSTEN` changes nothing in the test cases: they are all
winter days without a solar surplus. Its effect shows from spring 2027; test it then on real days.

## Not done yet

1. **Check the taper against the real battery.** The Marstek charge curve near full is not measured; the quarter
   share at full is an assumption.
2. **Efficiency per power level** (EMHASS), instead of a single threshold of 250 W.
3. **Selling to the grid** (Victron "trade"): after 2027 energy tax is not paid back on export, so this rarely pays
   for a home battery *(not calculated)*.

The savings per day against "no battery" already exist: the Homey score log, shown under **Week**.

Changes that make the planner decide differently from the Homey script belong in phase 2. Judge them on the score
log with real prices, not on the test cases.
