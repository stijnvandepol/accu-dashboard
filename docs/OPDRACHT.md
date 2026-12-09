# Opdracht: een open-source laadplanner voor thuisaccu's met Homey

## 0. Wat we bouwen

Een zelf te hosten container die de thuisaccu's van een huishouden slim laat laden en ontladen, met een dashboard,
en die door andere Homey-gebruikers te installeren is. De container is het brein: plannen, leren, voorspellen,
instellingen, dashboard. Homey is de koppeling met de apparaten: meten en uitvoeren, via een klein, universeel script.

Het begon als het systeem van één huishouden (de eigenaar van deze repo). Dat blijft het eerste profiel en de
referentie, maar niets in de code mag meer van dat ene huis uitgaan. Alles wat nu vast staat (apparaten, capaciteit,
zekering, reserve, leverancier, ligging) wordt configuratie.

Werk in fasen en rond een fase af, met tests, voordat je aan de volgende begint. Vraag het als iets in deze opdracht
niet klopt met wat je in de code ziet, in plaats van te gokken. Stel open beslissingen (paragraaf 9) eerst aan de eigenaar.

---

## 1. De huidige situatie

**Referentiehuishouden.** Nederland, 3x25 A. Twee Marstek Venus E 3.0 (elk 5,12 kWh, max 2.500 W), elk op een eigen fase.
Venus1 voedt via zijn noodstroomuitgang de koelkast en houdt daarom minimaal 30%; Venus2 minimaal 12%.
Zonnepanelen op twee omvormers. HomeWizard P1-meter. Verwarming vooral met een airco, daarnaast een cv-ketel.
Vanaf 1 januari 2027 dynamisch bij Frank Energie (kwartierprijzen).

**Homey en de accu's.** Aansturing via de Homey-app "Marstek Venus Connector" (flowkaarten `marstek_auto_mode`,
`marstek_passive_mode(power, seconds)`; negatief vermogen in de passieve stand is laden). De lokale API van Marstek
(UDP) is instabiel als meer dan één systeem hem gebruikt.

**Wat nu in Homey draait** (kopieën in `homey/referentie/`, zonder geheimen):
- `Laadplanner.js`, elk kwartier: prijzen (Frank GraphQL, EpexPredictor voor 72 uur vooruit), zonvoorspelling
  (Open-Meteo, gekalibreerd op de gemeten opwek), rendement en verbruikspatroon leren, plan met dynamisch programmeren
  (acties AUTO, VASTHOUDEN, LADEN), uitvoeren met veiligheidsregels, scorelog per dag, meldingen, data naar het dashboard.
- `Laadplanner-Week.js`, maandagochtend: terugblik, weekvoorspelling, instellingen laten bijstellen door Claude binnen grenzen.
- `Klimaat-Regelaar.js`, elke 5 minuten: airco volgt de thermostaat en kijkt naar het plan (prijzen, accu's, zonoverschot).

**Deze repo:** het dashboard (`app/server.py`, alleen standaardbibliotheek, SQLite; `app/static/`), een eerste versie van
het uitvoerscript (`homey/Accu-Uitvoerder.js`, nog met vaste apparaat-id's), en testgevallen uit de JavaScript-planner
(`tests/fixtures/js_planner/`).

---

## 2. Architectuur

```
Homey: Homey-koppeling (HomeyScript, later een Homey-app)          Container
  ┌───────────────────────────────────────────┐                     ┌────────────────────────────────────────┐
  │ drivers: Marstek Venus Connector, ...     │  POST /api/v1/stap  │ configuratie en setup                  │
  │ meten: meter, accu's, zon, schakelaars    │ ──────────────────► │ prijsbronnen, weer, historie           │
  │ veiligheidsregels (laatste woord)         │                     │ voorspellen en leren                   │
  │ uitvoeren                                 │ ◄────────────────── │ strategieën en optimalisatie           │
  │ terugval: bewaard plan, daarna AUTO       │  opdrachten + plan  │ handmatige overrides                   │
  └───────────────────────────────────────────┘                     │ dashboard, scorelog, wekelijkse AI     │
                                                                    └────────────────────────────────────────┘
```

**De Homey-koppeling werkt als universele API.** Homey kan vanuit HomeyScript geen verzoeken ontvangen, en een Homey Pro
2019 heeft geen lokale API-sleutels. Daarom haalt de koppeling zelf op (pull): hij stuurt elke minuut een korte
statusmelding en krijgt zo nodig opdrachten terug, en elk kwartier een volledige meting voor het plan. Zo werkt het in
elk thuisnetwerk zonder poorten of tokens op Homey. Handmatige knoppen in het dashboard zijn daardoor binnen een minuut
actief.

**Drivers.** De koppeling kent generieke opdrachten per accu: `AUTO` (nul op de meter), `VASTHOUDEN`, `LADEN(W)`,
`ONTLADEN(W)`. Een driver vertaalt die naar de flowkaarten van één merk/app. Eerste driver: Marstek Venus Connector
(gedrag in `homey/Accu-Uitvoerder.js`). Ontwerp het zo dat een tweede driver (bijvoorbeeld HomeWizard Plug-In Battery,
Sessy of Zendure via hun Homey-app) alleen een nieuwe driverfunctie is.

**Apparaatkoppeling staat in Homey, de rest in de container.** Homey-apparaat-id's en capability-namen zijn
Homey-specifiek; die staan in een configblok bovenin het script. De container kent alleen logische namen
(`accu-1`, `meter`, `zon-garage`). Het dashboard genereert dat script tijdens de setup, met het token en de
apparaatkeuze al ingevuld, zodat een nieuwe gebruiker alleen hoeft te plakken.

### Harde grenzen
1. **De container praat nooit rechtstreeks met accu's of met Homey.** Alleen de Homey-koppeling stuurt aan.
2. **Veiligheid in Homey heeft het laatste woord**: zekering per fase, minimum per accu (reserve), kou, verse data,
   en een geldig antwoord. De container past dezelfde regels toe zodat het plan klopt.
3. **Geen geheimen of persoonlijke gegevens in de repo.** Token, API-sleutels, wachtwoord, ligging en apparaat-id's komen
   uit configuratie of omgevingsvariabelen. Let op: `homey/referentie/` en de testgevallen bevatten nog apparaat-id's van
   het referentiehuis; vervang die door neutrale id's voordat de repo openbaar wordt.
4. **Herstarten zonder dataverlies**, en niets schrijven buiten `/data` (de compose draait read-only).
5. **Afhankelijkheden minimaal.** Nu alleen de standaardbibliotheek. Een pakket toevoegen mag als het echt iets oplevert
   (bijvoorbeeld een LP-solver voor de strategie "eigen verbruik" met meerdere accu's); pin de versie.
6. **Tijden:** opslag en API in UTC (`JJJJ-MM-DDTUU:MM`, begin van het kwartier). Kalenderdagen en weergave in de
   tijdzone uit de configuratie (standaard Europe/Amsterdam). Test dagen met 92 en 100 kwartieren.
7. **Eén huishouden per container.** Geen multi-tenant; wie het wil gebruiken, draait een eigen container.

---

## 3. Configuratie en setup

Een **setup-wizard** in het dashboard bij de eerste start (en later onder Instellingen):
1. Huis: tijdzone, ligging (grof is genoeg), hoofdzekering (fasen x ampère).
2. Accu's: aantal, per accu capaciteit, max laad- en ontlaadvermogen, minimum (reserve), fase, of hij een noodstroomuitgang
   voedt, driver.
3. Zon: per dakvlak of omvormer helling, richting en piekvermogen (mag ook "onbekend": dan leert hij een factor uit de metingen).
4. Energiecontract: leverancier/prijsbron, vast of dynamisch, opslag, energiebelasting, btw, terugleververgoeding,
   vanaf welke datum (bijvoorbeeld overstap op 1 januari, einde salderen).
5. Strategie (paragraaf 4) en de eventuele Claude-sleutel voor de wekelijkse controle.
6. Homey-koppeling: het dashboard genereert het script met token en de logische namen; in het script kies je per
   logische naam het Homey-apparaat.

Configuratie staat in de database, met een versienummer en een logboek van wijzigingen (wie: setup, handmatig, Claude;
oud, nieuw, waarom). Een export/import als JSON maakt back-ups en het delen van een voorbeeldconfiguratie makkelijk.
Lever twee voorbeeldprofielen mee: het referentiehuis (twee Marstek, Frank) en een eenvoudig huis (één accu, vast contract).

**Prijsbronnen** als losse modules met één interface (`prijzen(dag) -> kwartierprijzen`): Frank Energie (bestaat al in JS),
en ruimte voor ENTSO-E day-ahead plus eigen opslag (werkt voor elke leverancier), Tibber, Zonneplan, EasyEnergy en ANWB.
Prijsvoorspelling na de bekende prijzen: EpexPredictor (bestaat al).

---

## 4. Strategieën en handmatige bediening

De strategie bepaalt wat de optimalisatie nastreeft. Allemaal met dezelfde veiligheidsregels.
- **Maximale besparing** (huidig gedrag): laden van het net als de prijsverschillen het waard zijn, ontladen in dure uren,
  zon opslaan. Dynamisch programmeren zoals nu.
- **Eigen verbruik zon**: niet van het net laden; zonoverschot opslaan en 's avonds/'s nachts zelf gebruiken.
  Met dynamische prijzen: ontladen bewaren voor de duurste uren in plaats van meteen. Belangrijk na het einde van salderen,
  als terugleveren weinig oplevert.
- **Alleen nul op de meter**: accu's op AUTO, de container plant niets maar meet en leert wel (voor wie wil kijken).
- Later mogelijk: piekbeperking (capaciteitstarief), netcongestie.

**Handmatige bediening**, met voorrang op de strategie en altijd een eindtijd:
- in het dashboard: knoppen als "laden tot 80%", "vasthouden tot 18:00", "AUTO tot morgen", "strategie wisselen";
- vanuit Homey: een HomeyScript-variabele (bijvoorbeeld `accu_override`) die flows of knoppen in Homey zetten; de koppeling
  stuurt die mee en de container verwerkt hem;
- een override is zichtbaar in het dashboard, met wie hem zette en wanneer hij afloopt.

**Andere verbruikers** (fase 4): de airco van het referentiehuis is een verschuifbare warmtevraag. Ontwerp het plan-antwoord
zo dat er later adviezen voor andere apparaten bij kunnen (bijvoorbeeld "voorverwarmen +1 graad tot 16:30"), zonder de
accu-opdrachten te raken. De huidige `Klimaat-Regelaar.js` leest `laadplan.regels` index 0 en 4; dat moet blijven werken.

---

## 5. Zelflerend

Alles leert per huishouden uit de eigen metingen, met de huidige JavaScript-aanpak als vertrekpunt:
- **Rendement** uit de laad- en ontlaadtellers, apart voor laag en hoog vermogen.
- **Zon**: factor tussen voorspelde instraling en gemeten opwek, per omvormer; nachtwaarden negeren.
- **Verbruik**: profiel per kwartier van de dag, werkdag en weekend, plus het effect van buitentemperatuur
  (graaddagen, zoals in `Laadplanner-Week.js`). Begin eenvoudig en meetbaar; een complexer model alleen als het
  aantoonbaar beter voorspelt op de eigen historie.
- **Scorelog**: per dag voorspeld tegenover werkelijk, kosten met en zonder accu. Dit is de meetlat voor elke verbetering.
- **Wekelijkse controle** (optioneel, met Claude-sleutel): terugblik, weekvoorspelling, instellingen bijstellen binnen
  grenzen met een maximale stap per week. Zonder sleutel een eigen berekening.

---

## 6. Fasen

**Fase 1: de planner in Python, in schaduwmodus.**
1. Zet de planner uit `homey/referentie/Laadplanner.js` over naar een module (bijvoorbeeld `app/planner/`): prijzen,
   zon, verbruik, rendement, optimalisatie, opdrachten per accu. De kern is een pure functie zonder netwerk of database.
   Neem de details mee (restwaarde tegen de laagste prijs, `MIN_MARGE` alleen op het netdeel, lager rendement onder
   `LAAG_W`, één accu bij kleine vraag, zekering, kou, reserve, nachtwaarden van de omvormer).
2. Bewijs het met `tests/fixtures/js_planner/` (volledige invoer en uitkomst van de JS-planner; opnieuw maken met
   `node tests/tools/gen_fixtures.js homey/referentie/Laadplanner.js <map>`). Eis per testgeval: zelfde actie in alle
   kwartieren van de eerste 4 uur, minstens 97% gelijk over het hele plan, prijzen en accu-percentages binnen 0,5%,
   exact dezelfde opdrachten. Gebruik `unittest`.
3. Schaduwmodus: bij elke `/api/ingest` (stuurt de huidige Laadplanner al) maakt de container zelf een plan, met eigen
   prijzen, weer en historie. Toon in het dashboard hoe vaak beide besluiten gelijk zijn, en waar niet.
4. De configuratie van het referentiehuis wordt hier al het eerste profiel in de database, niet meer vast in de code.

**Fase 2: de universele koppeling en de container stuurt.**
1. API v1 volgens paragraaf 7. Antwoord op `stap` binnen 3 seconden.
2. Maak van `homey/Accu-Uitvoerder.js` de universele koppeling: configblok bovenin (logische namen naar Homey-apparaten,
   driver per accu), drivers als losse functies, de minuutstatus en de kwartiermeting, overrides vanuit Homey, en de
   terugval. Houd de tests in `tests/homey/` bij.
3. Strategieën "maximale besparing" en "alleen nul op de meter"; handmatige overrides in het dashboard en vanuit Homey.
4. Overstappen doet de eigenaar zelf: oude flow uit, nieuwe aan. Schrijf de stappen en het terugdraaien in de README.

**Fase 3: setup, configuratie, leren en de wekelijkse controle.**
1. Setup-wizard en instellingen in het dashboard, met logboek, export/import en de twee voorbeeldprofielen.
2. Strategie "eigen verbruik zon".
3. `Laadplanner-Week.js` overzetten: eigen planning (maandag 05:30 lokale tijd, inhalen na uitval), `CLAUDE_API_KEY`
   en `CLAUDE_MODEL` (standaard `claude-sonnet-5-5`), dezelfde controles op het antwoord.
4. Verbruiksmodel met temperatuur, geëvalueerd op het scorelog.
5. Wijzigen in het dashboard vraagt een wachtwoord (`ADMIN_PASSWORD`); lezen blijft open op het thuisnetwerk.

Stand na 0.5.0: punt 2, 3 en 4 zijn gebouwd, plus het scorelog in de container. Afwijkingen van de tekst hierboven:
- punt 5: het wachtwoord heet `DASHBOARD_WACHTWOORD` (gebouwd in fase 2) en beschermt ook het lezen; er komt geen
  tweede wachtwoord `ADMIN_PASSWORD`;
- punt 3: het weekverslag staat in het dashboard en niet op de Homey-tijdlijn, omdat de container nooit zelf met
  Homey praat; de Claude-aanroep gaat met de standaardbibliotheek (geen SDK), omdat de container geen
  afhankelijkheden heeft;
- punt 4: het temperatuurmodel wordt alleen gebruikt als het op de eigen historie beter voorspelt dan het uurprofiel;
- punt 1: sinds 0.6.0 zijn er het instellingenscherm, het logboek, export/import en de twee voorbeeldprofielen.
  Nog open: de wizard in stappen bij de eerste start, het genereren van het Homey-script met token en namen, zon per
  dakvlak, en het energiecontract (andere prijsbron of vast tarief; dat hoort bij de tweede prijsbron van fase 4).
  Er passen hooguit twee accu's in een profiel, omdat de historie twee accukolommen heeft.

**Fase 4: klaar voor anderen.**
1. Repo openbaar maken (na akkoord van de eigenaar): licentie, README voor nieuwe gebruikers, voorbeeldconfiguraties,
   `CONTRIBUTING.md`, issue-sjablonen, versienummers en een changelog. Persoonlijke gegevens uit de geschiedenis.
2. Een tweede accu-driver en een tweede prijsbron, om te bewijzen dat de abstracties kloppen.
3. Advies voor andere verbruikers (airco) in het plan-antwoord.
4. Onderzoek een echte Homey-app (Homey Apps SDK) als alternatief voor het script: installeren uit de app store is voor
   anderen veel makkelijker dan een script plakken. Het protocol van paragraaf 7 blijft gelijk.

Stand na 0.7.0:
- punt 1: de repo is openbaar met MIT-licentie, `CONTRIBUTING.md`, `SECURITY.md`, issue-sjablonen, versienummers en
  changelog; de README zegt wat ondersteund is. De geschiedenis is opgeschoond op verzoek van de eigenaar. Nog
  open: de Nederlandse namen in `app/server.py` en het dashboard naar het Engels (paragraaf 9.2);
- punt 2: tweede prijsbron (day-ahead via EnergyZero, en een vast tarief) en tweede driver (`homey_target_power`,
  niet op een apparaat getest);
- punt 3: advies "voorverwarmen" in `adviezen`, standaard uit;
- punt 4: onderzocht in `docs/homey-app.md`; niets gebouwd.

Vervallen op verzoek van de eigenaar (9 december 2026), dus niet meer open: de setup-wizard in stappen, het
genereren van het Homey-script met token en namen, zon per dakvlak, de Klimaat-Regelaar het advies laten lezen, en
het bouwen van de Homey-app.

---

## 7. Protocol tussen de Homey-koppeling en de container (v1)

Alle verzoeken met `Authorization: Bearer <token>`; het token maakt de setup aan. JSON, tijden in UTC.

**`POST /api/v1/status`**, elke minuut, klein:
```json
{ "v": 1, "t": "2026-12-09T09:31:12Z", "koppeling": "homeyscript 1.0",
  "override": { "actie": "LADEN", "tot": "2026-12-09T12:00:00Z", "bron": "homey" } }
```
Antwoord: `{ "opdrachten": [...] }` alleen als er iets veranderd is (bijvoorbeeld een handmatige knop in het dashboard),
anders `{ "opdrachten": null }`. `override` alleen als die in Homey gezet is.

**`POST /api/v1/stap`**, elk kwartier:
```json
{
  "v": 1, "t": "2026-12-09T09:31:12Z", "kwartier": "2026-12-09T09:30", "koppeling": "homeyscript 1.0",
  "meting": {
    "meter": { "net_w": 812, "afname_kwh": 21400.5, "teruglevering_kwh": 18320.2, "fasen_a": [1.2, 3.1, 2.4] },
    "zon": [ { "naam": "zon-garage", "w": 240 }, { "naam": "zon-huis", "w": 0 } ],
    "accus": [ { "naam": "accu-1", "soc": 41, "w": 0, "noodstroom_w": -48, "temp": 3.3, "stil_s": 12,
                 "geladen_kwh": 30.1, "ontladen_kwh": 25.2, "laatste_opdracht": "VASTHOUDEN" } ]
  },
  "historie": null
}
```
`historie` alleen in het eerste kwartier van elk uur (de laatste dagen aan kwartiermetingen uit Homey), voor herstel
na uitval van de container.

Antwoord `200`:
```json
{
  "v": 1, "gemaakt": "2026-12-09T09:31:12.4Z", "strategie": "maximale_besparing",
  "opdrachten": [
    { "naam": "accu-1", "actie": "LADEN", "vermogen_w": 2500, "geldig_tot": "2026-12-09T09:46:00Z", "reden": "goedkoopste kwartier voor de avondpiek" },
    { "naam": "accu-2", "actie": "VASTHOUDEN", "vermogen_w": 0, "geldig_tot": "2026-12-09T09:46:00Z", "reden": "andere accu regelt" }
  ],
  "plan": [["2026-12-09T09:30", "LADEN", 5000, 40, 0.2834, 610, 0, { "accu-1": "LADEN", "accu-2": "VASTHOUDEN" }]],
  "adviezen": []
}
```
`actie`: `AUTO`, `VASTHOUDEN`, `LADEN`, `ONTLADEN`. Plan-regel: `[tijd, actie, accu W (+ = laden), accu % aan het begin,
koopprijs EUR/kWh, netto vraag W, 1 = voorspelde prijs, actie per accu]`. Index 0 en 4 zijn vast (de Klimaat-Regelaar
leest die). `adviezen` is voor fase 4.

Toegevoegd bij de bouw (0.3.0), zonder iets bestaands te wijzigen: het antwoord heeft ook `waarschuwingen` (lijst met
teksten, bijvoorbeeld "accu-1 laadt niet terwijl dat wel de opdracht was"); `historie` heeft de vorm
`{ "accu_log": [...] }` (de rijen van het script Accu-Logboek); alleen de plan-regel van het lopende kwartier heeft de
actie per accu (index 7). `400` = verzoek klopt niet, `503` = nu geen plan mogelijk (bijvoorbeeld geen prijzen).
Sinds 0.7.0: een advies in `adviezen` is `{ "soort": "voorverwarmen", "apparaat": "verwarming", "graden": 1.0,
"tot": "2026-12-09T09:45:00Z", "reden": "..." }`; de koppeling negeert adviezen waarvan `tot` voorbij is en
onbekende soorten mogen worden overgeslagen. De lijst is leeg zolang de instelling uit staat.
Sinds 0.4.0: het antwoord op `stap` heeft ook `override` (de geldende handmatige override of `null`). Het antwoord op
`status` heeft, als er opdrachten zijn, ook `override` en `strategie`. De opdrachten bij `status` zijn berekend met de
meting van de laatste `stap` (hooguit 20 minuten oud); is die er niet, dan komt de wijziging bij de volgende `stap`.
Een override kent de acties `AUTO`, `VASTHOUDEN` en `LADEN` en duurt hooguit 24 uur. Het dashboard wijzigt via
`GET`/`POST /api/sturing` (wachtwoord, geen onderdeel van het protocol met de koppeling).

Bij een fout een HTTP-foutcode; de koppeling valt dan terug. Versie in het pad (`/api/v1/`) en in `v`; een nieuwe versie
mag de oude niet breken zolang er koppelingen met de oude in omloop zijn. Houd `/api/ingest` werkend tot de overstap.

---

## 8. Kwaliteit

- Leesbaar, kleine functies, type hints. Taal van code en teksten: zie paragraaf 9.
- `unittest` voor planner, strategieën, API, configuratie en tijdzone (zomertijddagen). De workflow
  (`.github/workflows/image.yml`) draait de tests vóór het bouwen van de image.
- Logging naar stdout, zonder geheimen. `/health` meldt ook de leeftijd van het laatste plan en de laatste status van Homey.
- Database: bestaande tabellen niet breken; migraties met een versienummer.
- Werk op een branch per fase en open een pull request; `main` bouwt de image die bij de eigenaar draait.
- README: installeren, setup, overstappen, terugdraaien, omgevingsvariabelen.

## 9. Open beslissingen (eerst voorleggen aan de eigenaar)

1. **Licentie.** Bijvoorbeeld MIT (zo vrij mogelijk) of AGPL-3.0 (aanpassingen die als dienst worden aangeboden moeten
   ook open). Geef de afweging in twee zinnen.
2. **Taal.** Voorstel: code, commentaar en README in het Engels (voor bijdragers), de interface standaard Nederlands met
   Engels als tweede taal. De bestaande code is Nederlands; omzetten gebeurt dan in fase 4.
3. **Projectnaam** en of de repo `accu-dashboard` zo blijft heten.
4. **Wanneer openbaar**: pas na fase 3, of eerder.

## 10. Niet doen

- Geen echte apparaten of Homey benaderen, en `.env` niet lezen. Testen gaat met testgevallen en nagebootste invoer.
- Het protocol niet stilletjes veranderen.
- Geen grote frameworks (Django, FastAPI, React) toevoegen zonder het eerst te vragen.
