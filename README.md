# Laadplanner

Self-hosted charge planner and dashboard for home batteries, with [Homey](https://homey.app) as the link to the
devices. It plans when your batteries charge from the grid, hold their charge or feed the house, based on dynamic
(quarter-hour) electricity prices, a solar forecast and what it learns about your home.

> **Status: phase 1.** The planner runs inside Homey as a script (`homey/referentie/Laadplanner.js`) and sends its
> data to this container, which shows it as a dashboard. The container now also makes its own plan in
> **shadow mode** and shows how often it agrees with Homey. In phase 2 the container takes over planning and Homey
> only measures and executes. See [`docs/OPDRACHT.md`](docs/OPDRACHT.md) for the full roadmap.
>
> The dashboard is in Dutch for now, and the price source is Frank Energie (the Netherlands). Other suppliers and
> batteries are planned; contributions are welcome.

## How it works

```
Homey (script)                                       Container (this repo)
  measures meter, batteries, solar      every        stores history (SQLite)
  plans and controls the batteries  ── quarter ──►   dashboard
  safety rules have the last word                    shadow planner: own prices, weather, plan, comparison
```

- **Plan**: dynamic programming over 72 hours; actions per quarter: `AUTO` (battery keeps the meter at zero),
  `VASTHOUDEN` (hold), `LADEN` (charge from the grid).
- **Learns** charge efficiency from the battery counters, solar output from measured production, and consumption per
  hour for workdays and weekends.
- **Safety**: charging is limited by the room left on the main fuse per phase, never below a battery's reserve,
  never when it is too cold, and everything falls back to `AUTO` when something is wrong.
- **The container never talks to batteries or Homey itself.** Only Homey controls devices.

Reference setup: two Marstek Venus E 3.0 (5.12 kWh each) via the Homey app *Marstek Venus Connector*,
a HomeWizard P1 meter, solar panels, 3x25 A, Frank Energie.

## Install

Runs anywhere Docker runs; images are built for `amd64` and `arm64`.

1. Create a folder, for example `/volume1/docker/laadplanner` on a Synology NAS.
2. Put [`docker-compose.yml`](docker-compose.yml) in it, and a `.env` based on [`.env.example`](.env.example) with
   a long random `DASHBOARD_TOKEN`.
3. Start it:
   - **Synology Container Manager**: *Project* → *Create* → choose the folder → it uses the compose file.
   - **Command line**: `docker compose up -d`
4. Open `http://<server-ip>:8095`.

Health: `http://<server-ip>:8095/health` reports the version, how long ago Homey last sent data, and whether
the price and weather sources are reachable (`status`: `ok` or `waarschuwing`).

Update: `docker compose pull && docker compose up -d` (Container Manager: stop the project, then *Build*).
Your data lives in `./data`; include that folder in your backups.

> Coming from `accu-dashboard`? Only change the image line to `ghcr.io/stijnvandepol/laadplanner:latest`
> and pull again. Keep the folder and `./data`: that is your database.

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DASHBOARD_TOKEN` | *(required)* | Shared secret; Homey sends it with every packet. |
| `DASHBOARD_LAT`, `DASHBOARD_LON` | `52.1`, `5.2` | Location, roughly; used for the solar forecast and night filtering. |
| `DASHBOARD_SCHADUW` | `1` | `0` turns shadow mode off. Shadow mode needs internet access. |
| `DASHBOARD_PORT` | `8080` | Port inside the container. |
| `DASHBOARD_DB` | `/data/accu.db` | Database file. |
| `DASHBOARD_LOG` | *(empty)* | Any value logs every HTTP request. |
| `DASHBOARD_LOGNIVEAU` | `INFO` | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

The household profile (batteries, reserves, fuse) is stored in the database. On first start the reference household
is filled in; a settings screen follows in phase 3.

## Connect Homey

1. In HomeyScript, open the script **Laadplanner** (copy from [`homey/referentie/Laadplanner.js`](homey/referentie/Laadplanner.js)
   and fill in your own device ids at the top).
2. Set `DASHBOARD_URL` to `'http://<server-ip>:8095/api/ingest'` and `DASHBOARD_TOKEN` to the token from `.env`.
3. Save. After the next quarter the dashboard fills; ten days of history arrive with the first run after the full hour.

If the dashboard is unreachable, Homey shows "dashboard niet bereikbaar" on its timeline. Battery control continues:
in phase 1 the dashboard only watches.

## Dashboard

- **Nu**: battery levels, what they do, the price and the plan for 72 hours.
- **Dag**: actual against predicted per day: consumption, battery content, prices with actions, solar.
- **Week**: weekly forecast and a look back at the last 14 days.
- **Model**: efficiency, when charging pays off, solar factor, learned consumption, settings, and the
  **Schaduwmodus** card: how often the container decides the same as Homey, and where not.

Every chart has a *Tabel* button with the same numbers.

## Security

Meant for a home network: reading needs no login, sending data needs the token. Do not expose it to the internet
without an access layer in front (Cloudflare Access, a VPN). See [`SECURITY.md`](SECURITY.md).

## Development

```sh
python -m unittest discover -s tests       # Python tests (standard library only)
node tests/homey/test_uitvoerder.js         # Homey link
python tests/tools/compare_fixtures.py     # Python planner vs the JavaScript reference, per test case
```

The planner core (`app/planner/core.py`) is a pure function and is checked against ten recorded cases of the
reference script. More in [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

[MIT](LICENSE)
