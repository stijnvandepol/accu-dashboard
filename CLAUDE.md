# Laadplanner

Zelf te hosten laadplanner en dashboard voor thuisaccu's, met Homey als koppeling naar de apparaten.
Bedoeld om open source te worden. De lopende opdracht staat in `docs/OPDRACHT.md`; lees die eerst, en leg de open
beslissingen (paragraaf 9) voor voordat je begint.

- `app/` de server (Python, standaardbibliotheek, SQLite) en het dashboard (`app/static/`)
- `homey/Accu-Uitvoerder.js` de Homey-koppeling (protocol v1): meet, vraagt de container, controleert en voert uit
- `homey/referentie/` de scripts die nu in Homey draaien, als bron voor de overzetting
- `tests/fixtures/js_planner/` invoer en uitkomst van de JavaScript-planner; de Python-planner moet daarmee overeenkomen

Afspraken
- De container praat nooit zelf met accu's of met Homey; alleen de Homey-koppeling stuurt aan.
- Geen geheimen of persoonlijke gegevens in de repo; alles via configuratie of omgevingsvariabelen.
- Tests: `python -m unittest discover -s tests` en `node tests/homey/test_uitvoerder.js`;
  lint: `ruff check app tests` en `ruff format app/planner tests` (versie in de workflow).
- Nieuwe code en documentatie in het Engels; het dashboard blijft Nederlands. Werk `CHANGELOG.md` bij.
- Werk op een branch per fase, met een pull request naar `main`.
