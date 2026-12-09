# Roadmap to 1.0

Goal: someone with a Homey Pro and a home battery installs one container, walks through a wizard, pastes one generated
HomeyScript, makes one flow, and saves money within 15 minutes, without programming. Simplest thing that works, fewer
features done well over many done halfway.

This plan is the first step of the assignment; nothing below is built until the owner agrees. It replaces the
"vervallen" note in `docs/OPDRACHT.md` for the wizard, the generated script and solar per roof group: those are in
scope again, on the owner's request.

## Where we start (0.7.0 plus open PRs)

Already there: protocol v1 (`status`, `stap`), the planner, three price sources, two battery drivers, four strategies
(three plus override), weekly review, dashboard with settings, export/import, CI, MIT licence, contributing, security,
issue templates. PR 13 fixes consistent battery names, stale errors, like-for-like day comparison and the day parameter.

Gaps against the assignment, found in the code:

| Gap | Today |
|---|---|
| Setup wizard, status page | None; a settings tab only. Tabs: Nu, Dag, Week, Model, Instellingen |
| Generated script, device discovery | The script is pasted by hand; device ids are typed into its config block |
| Start/stop controlling from the dashboard | `LIVE` is a constant in the script |
| 1 to N batteries | Hard limit of 2: the history table has two battery columns |
| Solar per group in kWp | No kWp; one learned factor (W per W/m2) |
| One or three phases | Phase currents come from the meter; the profile has one fuse value |
| Price presets, day/night tariff | Frank, EnergyZero with typed markup, fixed tariff |
| i18n (NL and EN) | Dutch strings in code and HTML; the repo language rule says English |
| Database migrations | `CREATE TABLE IF NOT EXISTS`; no schema version |
| Token generated on first start | Required environment variable |
| File size | `app/server.py` is 860 lines, `week.py` 540, `app.js` 540 (limit about 500) |
| Releases | The image is built and pushed on every push to `main` |

## Milestones

Small pull requests, each with tests and a changelog line. The running installation must keep working: the current
profile, the pasted script and protocol v1 stay valid or get a migration.

### A. Tidy up, names, errors (mostly done in PR 13)
1. Merge PR 13 and PR 14.
2. Split `app/server.py` into `server.py` (HTTP) and `api.py` (the handlers), and the dashboard script per tab.
3. Schema version and migrations (`PRAGMA user_version`), with a test that opens a database of release 0.7.0.
4. Batteries 1 to N: move the per-battery history columns to a `battery_reading` table, migrate the old rows, drop
   the limit of two. This is the riskiest change of the whole plan; it gets its own pull request and a backup note.
5. i18n: strings out of the code into `app/static/i18n/nl.json` and `en.json`; language by browser, switch in the UI.
6. Tab *Status* (checklist, see B) and the tab *Model* folded into *Week* and *Status*. Decision 2 below.

### B. Wizard, generated script, discovery
1. Token generated at first start and kept in the database; shown in the wizard. `DASHBOARD_TOKEN` stays an override.
2. Wizard, seven steps, back button, defaults everywhere: contract, connection (1 or 3 phases, fuse), batteries,
   solar (kWp per group, direction, tilt, or "unknown": learn it), strategy, connect Homey, devices, trial run.
   It writes the same profile as the settings tab, so the tab stays the way to change things later.
3. Solar per group: `pv_kwp` per solar source (`zon-garage`, `zon-huis`) in the profile; the planner uses it as the
   starting point and keeps learning the real yield per kWp. Export and import carry it.
4. Generated script: `GET /api/v1/script` (password, not token) fills `homey/Accu-Uitvoerder.js` with URL and token.
   The script file stays the single source; the container serves it with two constants replaced. Copy button and the
   flow steps in the wizard.
5. Discovery mode, additive to protocol v1: `POST /api/v1/ontdek` with the list of devices and capabilities (no
   personal data beyond names); the dashboard lets the user pick meter, batteries and inverters; the answer to
   `status` and `stap` gains a `koppeling` object with the mapping. An old script ignores it and keeps its own config.
6. Controlling from the dashboard: the answer gains `sturen: true|false`. A script that sees `false` runs as trial.
   A missing field means "the script's own LIVE", so old pairs keep working. The script's safety rules stay on top.
7. Status page: container reachable, script last seen, token, price source, meter, per battery; every red line says in
   plain words what to do. Errors only when newer than the last success.

### C. Prices and suppliers
1. A `PriceSource` interface (quarter prices, buying and feed-in, status) around what `sources.py` does now.
2. Presets as JSON files in `app/presets/` (markup, tax, VAT per supplier: Frank, Tibber, ANWB Energie, Zonneplan,
   EasyEnergy, ...), chosen in the wizard; updated by pull request. Day-ahead via EnergyZero is the base.
3. Day/night tariff next to the fixed tariff. Net metering end date and feed-in cost stay in the profile.
4. Own-API sources (Tibber and so on) only as optional extras with a token in `.env`, after the presets.

### D. Docs and 1.0
1. README with a screenshot, install in five steps, FAQ, supported batteries and suppliers as tables, honest about
   savings and risks. Docs: install, Homey link, writing a driver, adding a price source, protocol v1, one
   architecture diagram, troubleshooting.
2. Per driver: tested yes/no, by whom, which Homey app and version; untested drivers start in trial mode only.
3. Issue templates "new battery", "new supplier", "bug". Disclaimer in README and the script header.
4. CI: tests on every pull request; the image is built and tagged (semver) on a release only. Lint: ruff, plus a
   plain `node --check` and syntax test for the JavaScript.
5. Release 1.0 with notes.

## Left out on purpose

- Cloud version, accounts, multi-tenant, own Homey app (researched in `docs/homey-app.md`), other smart homes.
- More strategies than the four, imbalance-market trading, ML libraries, a strategy editor.
- Prettier/eslint configuration and a pre-commit hook: the project has no JavaScript tooling and does not need it.
- Tibber and other own-API sources until the presets work.
- A real screenshot pipeline: the README screenshot is made once by hand.

## Decisions for the owner

1. Licence: MIT stays (it is chosen and in the repo); GPL-3.0 would force forks to stay open, MIT is simpler for
   anyone who wants to build on it. Say if you want to change it.
2. Tabs: the assignment lists Nu, Dag, Week, Instellingen, Status. *Model* has useful numbers (efficiency, solar
   factor, shadow mode). Proposal: shadow mode and the model cards move to *Status*, learning figures to *Week*.
3. Batteries 1 to N needs a database migration that cannot be undone from the dashboard. Proposal: automatic backup
   of `./data/accu.db` before the first migration.
4. The script served by the container replaces pasting a hand-edited copy. Anyone who edited the script keeps their
   copy working (protocol v1), but gets nothing new from the container until they paste the generated one.

## What you do yourself

- Merge the pull requests; update the pasted `Laadplanner.js`/`Accu-Uitvoerder.js` in Homey after B.
- Test drivers on real devices: nothing in this plan touches your batteries or Homey.
- Make the README screenshot and confirm the supplier presets against your own contract.
