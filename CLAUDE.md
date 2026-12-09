# Accu-dashboard

Zelf te hosten laadplanner en dashboard voor thuisaccu's, met Homey als koppeling naar de apparaten.
Bedoeld om open source te worden. De lopende opdracht staat in `docs/OPDRACHT.md`; lees die eerst, en leg de open
beslissingen (paragraaf 9) voor voordat je begint.

- `app/` de server (Python, standaardbibliotheek, SQLite) en het dashboard (`app/static/`)
- `homey/Accu-Uitvoerder.js` eerste versie van de Homey-koppeling (wordt de universele koppeling)
- `homey/referentie/` de scripts die nu in Homey draaien, als bron voor de overzetting
- `tests/fixtures/js_planner/` invoer en uitkomst van de JavaScript-planner; de Python-planner moet daarmee overeenkomen

Afspraken
- De container praat nooit zelf met accu's of met Homey; alleen de Homey-koppeling stuurt aan.
- Geen geheimen of persoonlijke gegevens in de repo; alles via configuratie of omgevingsvariabelen.
- Tests: `python -m unittest discover -s tests` en `node tests/homey/test_uitvoerder.js`.
- Werk op een branch per fase, met een pull request naar `main`.
