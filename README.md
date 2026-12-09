# Accu-dashboard

Dashboard voor de Homey-Laadplanner: het plan voor de komende 72 uur, voorspeld tegenover werkelijk per dag,
een weekvoorspelling en terugblik, en wat het model heeft geleerd.

De Laadplanner in Homey stuurt elk kwartier de meting, het plan en het scorelog naar dit dashboard,
en eens per uur de historie van de afgelopen 10 dagen. Het dashboard bewaart alles in een SQLite-database.

## Neerzetten op de Synology

### Route A: de NAS bouwt de image zelf (geen GitHub nodig)

1. Kopieer de hele repo-map (met `Dockerfile`, `app/` en `docker-compose.yml`) naar `/volume1/docker/accu-dashboard`.
2. Maak daar een `.env` aan (zie `.env.example`) en vul `DASHBOARD_TOKEN` in.
3. Via SSH in die map:
   ```
   sudo docker compose up -d --build
   ```
   Of in Container Manager: Project, Aanmaken, die map kiezen; hij bouwt dan vanuit de `Dockerfile`.
4. Open `http://<ip-van-de-nas>:8095`.

Bijwerken: nieuwe bestanden erover kopiëren en opnieuw `sudo docker compose up -d --build`.

### Route B: image uit GitHub (ghcr.io)

GitHub bouwt de image bij elke push naar `main` (amd64 en arm64): `ghcr.io/stijnvandepol/accu-dashboard`.
Daarvoor moet de repo op GitHub staan. Is hij privé, dan moet de NAS eenmalig inloggen:

1. Maak op GitHub een token aan (Settings, Developer settings, Personal access tokens, Tokens (classic))
   met alleen het recht `read:packages`.
2. Log op de NAS eenmalig in via SSH: `sudo docker login ghcr.io -u stijnvandepol` en plak het token als wachtwoord.
3. Zet alleen `docker-compose.yml` en `.env` in `/volume1/docker/accu-dashboard`.
4. Start: `sudo docker compose pull && sudo docker compose up -d`.

### De map `data`

De container draait zonder extra rechten (`cap_drop: ALL`), dus ook root in de container mag alleen schrijven
in een map die van root is of waar iedereen mag schrijven. Laat `./data` daarom door Docker aanmaken
(gebeurt vanzelf bij de eerste start), of maak hem via SSH: `sudo mkdir data`.
Heb je de map in File Station gemaakt en start de container met een databasefout, dan:
`sudo chown root:root data`, of zet in `docker-compose.yml` bij `user:` de uid:gid van de eigenaar.

Poort 8095 bezet? Pas dan in `docker-compose.yml` het eerste getal aan (bijvoorbeeld `"8096:8080"`).

## Homey koppelen

1. Open in HomeyScript het script **Laadplanner**.
2. Vul bij `DASHBOARD_URL` het adres in: `'http://<ip-van-de-nas>:8095/api/ingest'`.
3. Het token (`DASHBOARD_TOKEN`) moet hetzelfde zijn als in `.env` op de NAS.
4. Opslaan. Na het volgende kwartier staat er data in het dashboard. De historie van de afgelopen
   10 dagen komt mee bij de eerste run na het hele uur (tussen :00 en :15).

Werkt het niet, dan krijg je op de Homey-tijdlijn de melding "dashboard niet bereikbaar". De sturing van
de accu's gaat gewoon door; het dashboard is alleen een kijkvenster.

## Wat je ziet

- **Nu**: hoe vol de accu's zijn, wat ze doen, de prijs, en het plan voor 72 uur (prijs met acties,
  geplande accu-inhoud, verwacht verbruik en zon). De kruisdraad loopt mee over alle grafieken.
- **Dag**: per dag werkelijk tegenover voorspeld: verbruik, accu-inhoud, prijs met wat de accu's deden, en zon.
  De voorspelling is die van het eerste plan van die dag.
- **Week**: de weekvoorspelling van Laadplanner-Week, en een terugblik op de afgelopen 14 dagen
  (verbruik voorspeld tegenover werkelijk, besparing per dag).
- **Model**: rendement, wanneer laden loont, zonfactor, het geleerde verbruikspatroon en de instellingen.

Elke grafiek heeft een knop **Tabel** met dezelfde getallen.

## Beheer

- Data staat in `./data/accu.db`. Neem die map mee in je backup.
- Bijwerken: route A `docker compose up -d --build`, route B `docker compose pull && docker compose up -d`.
- Alleen voor je thuisnetwerk bedoeld: lezen kan zonder inlog. Wil je het later buitenshuis openen,
  zet er dan Cloudflare Access voor, net als bij je andere diensten.
- Een nieuw token: pas `.env` en `DASHBOARD_TOKEN` in de Laadplanner allebei aan en herstart de container.
- Lokaal draaien zonder image kan ook: `cd app && DASHBOARD_TOKEN=... DASHBOARD_DB=./accu.db python3 server.py`.
