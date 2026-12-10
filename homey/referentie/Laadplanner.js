// =====================================================================
// Laadplanner
// =====================================================================
// Maakt elk kwartier een laadplan voor de thuisaccu's en voert het lopende kwartier uit.
//
// Invoer
//   - Prijzen     : kwartierprijzen van Frank Energie (vandaag en morgen), daarna voorspelde
//                   marktprijzen van EpexPredictor tot VOORSPEL_UREN vooruit.
//   - Zon         : instraling op het dakvlak van Open-Meteo, geschaald met de gemeten opwek.
//   - Verbruik    : uurprofiel voor werkdag en weekend, geleerd uit 'accu_log' (script Accu-Logboek).
//   - Rendement   : geleerd uit de laad- en ontlaadtellers van de accu's.
//
// Keuze per kwartier
//   AUTO        accu regelt zelf nul op de meter
//   LADEN       laden van het net op vol vermogen (begrensd door zekering en temperatuur)
//   VASTHOUDEN  niets doen, inhoud bewaren
//   VERKOPEN    ontladen naar het net (alleen als VERKOPEN = true)
//   De planner kiest de goedkoopste route over de hele periode (dynamisch programmeren).
//   Gestuurd wordt alleen op het lopende kwartier, en dat is altijd een echte prijs.
//
// Veiligheid
//   - Elke fout in de planner zet de accu's terug op AUTO (functie terugval).
//   - Laden wordt begrensd op de ruimte die de drukste fase nog heeft (FASE_MAX_A).
//   - Venus1 voedt de koelkast via de noodstroomuitgang en houdt daarom een hogere ondergrens.
//
// HomeyScript-variabelen
//   laadplan         het plan (per kwartier: tijd, actie, vermogen, accu %, prijs, netto vraag, voorspeld j/n)
//   laadplan_actie   laatste opdracht per accu
//   laadplan_fout    laatste fout of waarschuwing (wordt ook gemeld op de Homey-tijdlijn)
//   lp_log           eigen meetlog per kwartier (voor de zon-kalibratie)
//   lp_score         scorelog per dag: voorspeld en werkelijk (voor script Laadplanner-Week)
//   lp_config        bijgestelde instellingen, geschreven door Laadplanner-Week
//   lp_prijzen, lp_voorspel, lp_gti, lp_profiel, lp_score_vorig   tussenopslag
//
// Dashboard
//   Elk kwartier gaan meting, plan en scorelog naar het accu-dashboard (DASHBOARD_URL), eens per uur ook de historie.
// =====================================================================


// ---------------------------------------------------------------------
// Instellingen
// ---------------------------------------------------------------------

// Waarden uit 'lp_config' gaan voor op de standaard, maar blijven altijd binnen min en max.
const CFG = global.get('lp_config') || {};
const inst = (naam, standaard, min, max) => {
  const v = Number(CFG[naam]);
  return (CFG[naam] != null && isFinite(v)) ? Math.min(max, Math.max(min, v)) : standaard;
};

// Bediening
const LIVE = true;             // false = alleen plannen en loggen, de accu's worden niet aangestuurd
const STUUR_VENUS1 = true;     // false = Venus1 niet aansturen
const WEEK_SCRIPT = 'homey-id-week-script';   // id van script Laadplanner-Week; leeg = niet automatisch starten
const DASHBOARD_URL = '';      // bv. 'http://192.168.1.20:8095/api/ingest'; leeg = niets naar het dashboard sturen
const DASHBOARD_TOKEN = '';   // moet gelijk zijn aan DASHBOARD_TOKEN in de .env van het dashboard

// Apparaten
const VENUS1 = 'homey-id-venus1';      // voedt de koelkast via de noodstroomuitgang
const VENUS2 = 'homey-id-venus2';
const P1 = 'homey-id-p1';          // Slimme Meter (HomeWizard)
const PV_GARAGE = 'homey-id-pv-garage';   // measure_power in W
const PV_HUIS = 'homey-id-pv-huis';     // custom number1 in W (Delta-omvormer)

// naam = voor in de logboeken en meldingen; logisch = de naam die het dashboard en de container kennen (profiel).
// min = ondergrens in %. Venus1 houdt 30% over als reserve voor de noodstroom (koelkast).
const ACCUS = [
  { id: VENUS2, naam: 'Venus2', logisch: 'accu-2', min: 12, stuur: true },
  { id: VENUS1, naam: 'Venus1', logisch: 'accu-1', min: 30, stuur: STUUR_VENUS1 },
];

// Accu
const CAP_KWH = 5.12;          // capaciteit per accu
const SOC_MAX = 100;           // % bovengrens
const P_MAX_W = 2500;          // max laad- en ontlaadvermogen per accu
const LAAD_TEKEN = -1;         // getest op 8 dec 2026: negatief vermogen in de passieve stand = laden
const OPDRACHT_SECONDEN = 960; // een passieve opdracht geldt 16 minuten, daarna valt de accu zelf terug
const STIL_ALARM_S = 900;      // melding als een accu zo lang geen data stuurt
let ETA_LADEN = 0.94;          // rendement per richting, startwaarde; wordt geleerd uit de tellers
let ETA_ONTLADEN = 0.94;
const LAAG_W = inst('LAAG_W', 250, 100, 500);                        // onder dit vermogen per accu is het rendement slechter
const ETA_LAAG_KORTING = inst('ETA_LAAG_KORTING', 0.05, 0, 0.10);    // per richting, ca. 10 procentpunt heen en terug
const EEN_ACCU_ONDER_W = inst('EEN_ACCU_ONDER_W', 600, 0, 1500);     // bij een kleinere vraag regelt 1 accu
const KOUD_STOP = inst('KOUD_STOP', 1, -5, 5);                       // graden C: daaronder niet van het net laden

// Geld
// Laden van het net loont als de piek hoger is dan laadprijs / rendement + SLIJTAGE + MIN_MARGE.
// SLIJTAGE: aanschaf ca. EUR 1.100 per accu over 6000 cycli bij 90% = 4 ct per ontladen kWh als de cycli opraken.
//   Bij een cyclus per dag is de accu na 15 jaar op leeftijd voordat de cycli op zijn; een extra cyclus kost dus minder. Daarom 2 ct.
// MIN_MARGE: extra drempel bovenop verlies en slijtage. Staat op 0: het plan wordt elk kwartier herrekend,
//   en de wekelijkse controle zet hem hoger als uit het scorelog blijkt dat laden van het net geld kost.
const MIN_MARGE = inst('MIN_MARGE', 0, 0, 0.10);      // EUR per geladen kWh
const SLIJTAGE = inst('SLIJTAGE', 0.02, 0, 0.06);     // EUR per ontladen kWh
const VERKOPEN = false;                               // true = accu mag ook naar het net ontladen
const BTW = 0.21;
const TERUGLEVER_OPSLAG = 0.0182;                              // EUR/kWh bovenop de marktprijs (Frank, vanaf 2027)
const SALDEREN_TOT = new Date('2027-01-01T00:00:00+01:00');    // tot dan telt teruglevering als afnameprijs

// Aansluiting
const FASE_MAX_A = 25 * 0.9;   // hoofdzekering 3x25 A met 10% marge
const MIN_LAAD_W = 300;        // is er minder ruimte op de zekering, dan niet laden

// Voorspellen
const VOORSPEL_UREN = 72;                   // zo ver vooruit plannen
const LAT = 52.1, LON = 5.2;                // eigen ligging (in Homey staat de echte waarde)
const DAK_HELLING = 30, DAK_AZIMUT = -30;   // 0 = zuid, -90 = oost
const PV_FACTOR_START = 6.75;               // W opwek per W/m2 instraling; wordt bijgesteld uit lp_log
const VERBRUIK_STANDAARD_W = 350;           // als er voor een uur nog geen meetdata is
const VERBRUIK_FACTOR = inst('VERBRUIK_FACTOR', 1, 0.6, 1.6);   // schaal op de verbruiksvoorspelling
const PV_SCHAAL = inst('PV_SCHAAL', 1, 0.5, 1.5);               // schaal op de zonvoorspelling
// factor per dag uit de weekvoorspelling (koude dag = meer airco)
const dagF = dag => {
  const f = CFG.dagFactor && Number(CFG.dagFactor[dag]);
  return (f && isFinite(f)) ? Math.min(1.6, Math.max(0.6, f)) : 1;
};

// Rekenrooster
const NIVEAUS = 80;            // aantal energieniveaus in de optimalisatie
const SCORE_DAGEN = 60;        // zoveel dagen blijft het scorelog bewaard
const LOG_REGELS = 960;        // 10 dagen eigen meetlog


// ---------------------------------------------------------------------
// Hulpfuncties
// ---------------------------------------------------------------------
const KW = 15 * 60000;   // een kwartier in ms
const UUR = 3600000;
const nu = new Date();
const kwStart = new Date(Math.floor(nu.getTime() / KW) * KW);
const TZ = { timeZone: 'Europe/Amsterdam' };
const dagStr = d => d.toLocaleDateString('sv-SE', TZ);
const lokUur = d => Number(d.toLocaleString('sv-SE', TZ).slice(11, 13));
const lokTijd = d => d.toLocaleString('nl-NL', { timeZone: 'Europe/Amsterdam', weekday: 'short', hour: '2-digit', minute: '2-digit' });
const isWeekend = d => { const g = new Date(dagStr(d) + 'T12:00:00Z').getUTCDay(); return (g === 0 || g === 6) ? 1 : 0; };
const r = (x, n) => { const f = Math.pow(10, n); return Math.round(x * f) / f; };
const allIn = x => x.marketPrice + x.marketPriceTax + x.sourcingMarkupPrice + x.energyTaxPrice;   // Frank-prijs incl. alles

const caps = async id => { try { return (await Homey.devices.getDevice({ id })).capabilitiesObj || {}; } catch (e) { return {}; } };
const val = (c, k) => (c[k] && c[k].value != null) ? c[k].value : null;
// Flowkaart van een apparaat uitvoeren. Bij een storing in de verbinding een keer opnieuw proberen.
const kaart = async (id, naam, args) => {
  const opdracht = { uri: 'homey:device:' + id, id: 'homey:device:' + id + ':' + naam, args: args || {} };
  try { return await Homey.flow.runFlowCardAction(opdracht); }
  catch (e) { await wait(2000); return await Homey.flow.runFlowCardAction(opdracht); }
};
// Fout of waarschuwing vastleggen en melden op de Homey-tijdlijn (dezelfde melding hooguit eens per 6 uur).
const meldFout = tekst => {
  global.set('laadplan_fout', new Date().toISOString() + ' ' + tekst);
  let gemeld = global.get('laadplan_melding');
  if (!gemeld || typeof gemeld !== 'object') gemeld = {};
  for (const k of Object.keys(gemeld)) if (Date.now() - gemeld[k] > 6 * UUR) delete gemeld[k];
  if (gemeld[tekst]) return;
  gemeld[tekst] = Date.now();
  global.set('laadplan_melding', gemeld);
  Homey.flow.runFlowCardAction({ uri: 'homey:manager:notifications', id: 'homey:manager:notifications:create_notification', args: { text: 'Laadplanner: ' + tekst } })
    .catch(e => console.log('Melding plaatsen mislukt: ' + e.message));
};

const actief = ACCUS.filter(a => a.stuur);

// Terugval: als er geen plan gemaakt kan worden gaan de accu's naar AUTO (nul op de meter).
const terugval = async reden => {
  let m = 'TERUGVAL: ' + reden;
  if (LIVE) {
    try {
      await Promise.all(actief.map(a => kaart(a.id, 'marstek_auto_mode', {})));
      global.set('laadplan_actie', {});
      m += ' -> ' + actief.map(a => a.naam).join(' en ') + ' op AUTO gezet';
    } catch (e) { m += ' -> AUTO zetten mislukt: ' + e.message; }
  }
  meldFout(m);
  console.log(m);
  return m;
};

try {

// ---------------------------------------------------------------------
// 1. Prijzen
// ---------------------------------------------------------------------
const haalPrijzen = async dag => {
  const query = 'query { marketPrices(date: "' + dag + '", resolution: PT15M) { electricityPrices { from till marketPrice marketPriceTax sourcingMarkupPrice energyTaxPrice } } }';
  const res = await fetch('https://graphql.frankenergie.nl/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query }) });
  const j = await res.json();
  return (j.data && j.data.marketPrices && j.data.marketPrices.electricityPrices) || [];
};

// Prijzen van een hele dag staan vast en worden bewaard. Morgen is er pas na 13 uur.
let ruw = [];
let pc = global.get('lp_prijzen');
if (!pc || typeof pc !== 'object') pc = {};
const vandaag = dagStr(nu), morgen = dagStr(new Date(nu.getTime() + 86400000));
for (const dag of [vandaag, morgen]) {
  let lijst = pc[dag];
  if (!Array.isArray(lijst) || lijst.length < 92) {
    if (dag === morgen && lokUur(nu) < 13) continue;
    try {
      const nieuw = await haalPrijzen(dag);
      if (nieuw.length) { lijst = nieuw; pc[dag] = nieuw; }
    } catch (e) { console.log('Prijzen ophalen mislukt voor ' + dag + ': ' + e.message); }
  }
  if (Array.isArray(lijst)) ruw = ruw.concat(lijst);
}
for (const k of Object.keys(pc)) if (k < vandaag) delete pc[k];
global.set('lp_prijzen', pc);

// koop = wat afnemen kost, verkoop = wat terugleveren oplevert
const prijsMap = {};
for (const x of ruw) {
  const koop = allIn(x);
  const verkoop = (new Date(x.from) < SALDEREN_TOT) ? koop : x.marketPrice + TERUGLEVER_OPSLAG;
  prijsMap[new Date(x.from).getTime()] = [koop, verkoop];
}

// Aaneengesloten kwartieren vanaf nu. Een slot is een kwartier in het plan.
const slots = [];
for (let t = kwStart.getTime(); prijsMap[t]; t += KW) slots.push({ t, koop: prijsMap[t][0], verkoop: prijsMap[t][1] });
if (slots.length < 4) return await terugval('geen prijzen beschikbaar');
const nBekend = slots.length;

// Daarna voorspelde marktprijzen (EpexPredictor, per kwartier, een uur bewaard).
// De voorspelling bepaalt alleen hoeveel de stroom in de accu later waard is.
let vs = global.get('lp_voorspel');
if (!vs || !vs.t || nu.getTime() - vs.t > UUR) {
  try {
    const j = await (await fetch('https://epexpredictor.batzill.com/prices?region=NL&unit=EUR_PER_KWH&timezone=UTC&hours=120')).json();
    if (j && Array.isArray(j.prices) && j.prices.length) {
      vs = { t: nu.getTime(), p: j.prices.map(x => [new Date(x.startsAt).getTime(), x.total]) };
      global.set('lp_voorspel', vs);
    }
  } catch (e) { console.log('Prijsvoorspelling ophalen mislukt: ' + e.message + ' (er wordt alleen met bekende prijzen gerekend)'); }
}
if (vs && Array.isArray(vs.p) && nu.getTime() - vs.t < 12 * UUR) {
  const laatste = ruw[ruw.length - 1];
  const opslag = laatste.sourcingMarkupPrice + laatste.energyTaxPrice;   // opslag en belasting van Frank, incl. btw
  const markt = {};
  for (const x of vs.p) markt[x[0]] = x[1];
  const eindT = kwStart.getTime() + VOORSPEL_UREN * UUR;
  for (let t = slots[nBekend - 1].t + KW; t < eindT && markt[t] != null; t += KW) {
    const koop = markt[t] * (1 + BTW) + opslag;
    slots.push({ t, koop, verkoop: t < SALDEREN_TOT.getTime() ? koop : markt[t] + TERUGLEVER_OPSLAG, vsp: 1 });
  }
}
const N = slots.length;


// ---------------------------------------------------------------------
// 2. Metingen van dit moment
// ---------------------------------------------------------------------
const [p1, pvG, pvH] = await Promise.all([P1, PV_GARAGE, PV_HUIS].map(caps));
for (const a of ACCUS) { a.caps = await caps(a.id); a.soc = val(a.caps, 'measure_battery'); }
const mee = actief.filter(a => a.soc != null);   // accu's die in het plan meedoen
if (!mee.length) return await terugval('accuniveau onbekend, geen verbinding met de accu');

const CAP_TOT = CAP_KWH * mee.length;
const soc = r(mee.reduce((x, a) => x + a.soc, 0) / mee.length, 0);
const p1W = val(p1, 'measure_power');
const pvW = (val(pvG, 'measure_power') || 0) + (val(pvH, 'measure_devicecapabilities_number-custom_12.number1') || 0);

// eigen meetlog, een regel per kwartier: [tijd, net W, opwek W, accu %]
let lpLog = global.get('lp_log');
if (!Array.isArray(lpLog)) lpLog = [];
const lpTijd = kwStart.toISOString().slice(0, 16);
if (lpLog.length && lpLog[lpLog.length - 1][0] === lpTijd) lpLog.pop();
lpLog.push([lpTijd, p1W, pvW, soc]);
if (lpLog.length > LOG_REGELS) lpLog = lpLog.slice(-LOG_REGELS);
global.set('lp_log', lpLog);


// ---------------------------------------------------------------------
// 3. Zonvoorspelling
// ---------------------------------------------------------------------
// Open-Meteo geeft per uur de gemiddelde instraling op het dakvlak over het voorgaande uur (W/m2, UTC).
let gti = {};   // begin van het uur (ms) -> W/m2
const gtiCache = global.get('lp_gti');   // 3 uur bewaard
if (gtiCache && gtiCache.v === 2 && gtiCache.t && nu.getTime() - gtiCache.t < 3 * UUR) {
  gti = gtiCache.d;
} else {
  try {
    const url = 'https://api.open-meteo.com/v1/forecast?latitude=' + LAT + '&longitude=' + LON +
      '&hourly=global_tilted_irradiance&tilt=' + DAK_HELLING + '&azimuth=' + DAK_AZIMUT + '&past_days=5&forecast_days=5&timezone=UTC';
    const j = await (await fetch(url)).json();
    const tijden = j.hourly.time, w = j.hourly.global_tilted_irradiance;
    for (let i = 0; i < tijden.length; i++) gti[new Date(tijden[i] + ':00Z').getTime() - UUR] = w[i] || 0;
    global.set('lp_gti', { t: nu.getTime(), v: 2, d: gti });
  } catch (e) {
    if (gtiCache) gti = gtiCache.d;
    console.log('Zonvoorspelling ophalen mislukt: ' + e.message + (gtiCache ? ' (oude voorspelling gebruikt)' : ' (er wordt zonder zon gerekend)'));
  }
}
const gtiOp = t => { const g = gti[Math.floor(t / UUR) * UUR]; return g == null ? 0 : g; };

// Kalibratie: gemeten opwek tegenover instraling uit het eigen log.
let pvFactor = PV_FACTOR_START, somPv = 0, somGti = 0, nKal = 0;
for (const rij of lpLog) {
  const g = gtiOp(new Date(rij[0] + ':00Z').getTime());
  if (g > 50 && rij[2] != null) { somPv += rij[2]; somGti += g; nKal++; }
}
if (nKal >= 12 && somGti > 0) pvFactor = Math.min(12, Math.max(2, somPv / somGti));
const pvKwh = t => gtiOp(t) * pvFactor / 1000 * 0.25;   // kWh per kwartier

// Gemeten opwek van dit moment. De uitlezing van de omvormer in huis geeft in het donker soms
// onzinwaarden (duizenden watt midden in de nacht), dus zonder instraling telt de meting als 0.
const DONKER_W_M2 = 5;
const pvNu = (Object.keys(gti).length && gtiOp(nu.getTime()) < DONKER_W_M2) ? 0 : pvW;
if (pvNu !== pvW && pvW > 100) console.log('Gemeten opwek ' + pvW + ' W genegeerd: het is donker');


// ---------------------------------------------------------------------
// 4. Rendement en verbruikspatroon uit accu_log
// ---------------------------------------------------------------------
// rij: [tijd, prijs, netW, afname kWh, teruglevering kWh,
//       v1 %, v1 W, v1 geladen, v1 ontladen, v2 %, v2 W, v2 geladen, v2 ontladen]
const alog = global.get('accu_log') || [];

// Rendement: geladen x eta = ontladen / eta + verandering van de inhoud
let rteTekst = 'startwaarde';
{
  let gel = 0, ontl = 0, dE = 0;
  for (const [cs, cg, co] of [[5, 7, 8], [9, 11, 12]]) {
    const rijen = alog.filter(x => x[cs] != null && x[cg] != null && x[co] != null);
    if (rijen.length < 2) continue;
    const a = rijen[0], b = rijen[rijen.length - 1];
    if (b[cg] < a[cg] || b[co] < a[co]) continue;   // teller is teruggezet
    gel += b[cg] - a[cg];
    ontl += b[co] - a[co];
    dE += (b[cs] - a[cs]) / 100 * CAP_KWH;
  }
  if (gel > 15 && ontl > 5) {
    const eta = Math.min(0.97, Math.max(0.86, (dE + Math.sqrt(dE * dE + 4 * gel * ontl)) / (2 * gel)));
    ETA_LADEN = eta;
    ETA_ONTLADEN = eta;
    rteTekst = 'geleerd uit ' + r(gel, 0) + ' kWh geladen';
  }
}

// Verbruik per uur van de dag (kW), apart voor werkdag (0) en weekend (1).
// Bruto verbruik = wat van het net kwam + wat uit de accu's kwam + de geschatte opwek.
const som = new Array(24).fill(0), cnt = new Array(24).fill(0);
const somD = [new Array(24).fill(0), new Array(24).fill(0)], cntD = [new Array(24).fill(0), new Array(24).fill(0)];
for (let i = 1; i < alog.length; i++) {
  const a = alog[i - 1], b = alog[i];
  const ta = new Date(a[0] + ':00Z').getTime(), tb = new Date(b[0] + ':00Z').getTime();
  const dtU = (tb - ta) / UUR;
  if (dtU < 0.15 || dtU > 0.4) continue;
  let ok = true;
  for (const k of [3, 4, 7, 8, 11, 12]) if (a[k] == null || b[k] == null) ok = false;
  if (!ok) continue;
  const net = (b[3] - a[3]) - (b[4] - a[4]);
  const accuUit = (b[8] - a[8]) - (b[7] - a[7]) + (b[12] - a[12]) - (b[11] - a[11]);
  const bruto = net + accuUit + gtiOp(ta) * pvFactor / 1000 * dtU;
  if (bruto < -0.5 || bruto > 5) continue;   // meetfout overslaan
  const u = lokUur(new Date(ta)), wk = isWeekend(new Date(ta));
  som[u] += Math.max(0, bruto) / dtU; cnt[u]++;
  somD[wk][u] += Math.max(0, bruto) / dtU; cntD[wk][u]++;
}
// bij te weinig meetdata voor werkdag of weekend: alle dagen samen, anders de standaardwaarde
const verbruikKw = (u, wk) =>
  cntD[wk][u] >= 4 ? somD[wk][u] / cntD[wk][u] :
  cnt[u] >= 3 ? som[u] / cnt[u] :
  VERBRUIK_STANDAARD_W / 1000;

// Netto vraag per kwartier (kWh): verbruik min opwek. Negatief = overschot.
for (const s of slots) {
  const d = new Date(s.t);
  s.verbruik = verbruikKw(lokUur(d), isWeekend(d)) * 0.25 * VERBRUIK_FACTOR * dagF(dagStr(d));
  s.pv = pvKwh(s.t) * PV_SCHAAL;
  s.net = s.verbruik - s.pv;
}
// het lopende kwartier: de gemeten opwek weegt zwaarder dan de voorspelling
if (p1W != null) {
  slots[0].pv = Math.max(slots[0].pv, pvNu / 1000 * 0.25);
  slots[0].net = slots[0].verbruik - slots[0].pv;
}


// ---------------------------------------------------------------------
// 5. Optimalisatie
// ---------------------------------------------------------------------
const E_MIN = mee.reduce((x, a) => x + CAP_KWH * a.min / 100, 0);
const E_MAX = CAP_TOT * SOC_MAX / 100;
const STAP = (E_MAX - E_MIN) / NIVEAUS;
const P_KW = mee.length * P_MAX_W / 1000 * 0.25;   // max kWh per kwartier, alle accu's samen
const ACTIES = ['AUTO', 'VASTHOUDEN', 'LADEN'].concat(VERKOPEN ? ['VERKOPEN'] : []);
const kosten = (s, grid) => grid >= 0 ? grid * s.koop : grid * s.verkoop;

// Rekent een kwartier door. Geeft [nieuwe energie, kosten, vermogen accu in W (+ = laden), rekenstraf].
// De rekenstraf (marge op laden van het net) telt mee in de keuze, niet in de getoonde kosten.
const stap = (s, e, actie) => {
  let grid = s.net, e2 = e, ontl = 0, pW = 0, straf = 0;
  if (actie === 'AUTO') {
    // bij een kleine vraag regelt 1 accu; onder LAAG_W per accu is het rendement slechter
    const w = Math.abs(s.net) * 4000;
    const perAccu = w / (w < EEN_ACCU_ONDER_W ? 1 : mee.length);
    const kort = perAccu < LAAG_W ? ETA_LAAG_KORTING : 0;
    const eO = ETA_ONTLADEN - kort, eL = ETA_LADEN - kort;
    if (s.net > 0) {
      ontl = Math.min(s.net, P_KW, (e - E_MIN) * eO);
      e2 = e - ontl / eO; grid = s.net - ontl; pW = -ontl * 4000;
    } else {
      const c = Math.min(-s.net, P_KW, (E_MAX - e) / eL);
      e2 = e + c * eL; grid = s.net + c; pW = c * 4000;
    }
  } else if (actie === 'LADEN') {
    const c = Math.min(P_KW, (E_MAX - e) / ETA_LADEN);
    e2 = e + c * ETA_LADEN; grid = s.net + c; pW = c * 4000;
    straf = MIN_MARGE * Math.max(0, Math.min(c, grid));   // alleen het deel dat echt van het net komt
  } else if (actie === 'VERKOPEN') {
    ontl = Math.min(P_KW, (e - E_MIN) * ETA_ONTLADEN);
    e2 = e - ontl / ETA_ONTLADEN; grid = s.net - ontl; pW = -ontl * 4000;
  }
  return [Math.min(E_MAX, Math.max(E_MIN, e2)), kosten(s, grid) + SLIJTAGE * ontl + straf, pW, straf];
};

// Restwaarde: wat er aan het eind nog in de accu zit, is de laagste afnameprijs waard.
// Zo laadt hij niet op de gok aan het eind van de periode.
const eindPrijs = Math.min(...slots.map(s => s.koop));
const restwaarde = e => (e - E_MIN) * ETA_ONTLADEN * eindPrijs;
const interp = (W, e) => {
  const x = (e - E_MIN) / STAP, i = Math.min(NIVEAUS - 1, Math.max(0, Math.floor(x))), f = x - i;
  return W[i] * (1 - f) + W[i + 1] * f;
};

// Achteruit: tabellen[t][niveau] = laagste kosten vanaf kwartier t bij die accu-inhoud.
const tabellen = new Array(N + 1);
tabellen[N] = new Array(NIVEAUS + 1);
for (let l = 0; l <= NIVEAUS; l++) tabellen[N][l] = -restwaarde(E_MIN + l * STAP);
for (let t = N - 1; t >= 0; t--) {
  const W = new Array(NIVEAUS + 1);
  for (let l = 0; l <= NIVEAUS; l++) {
    const e = E_MIN + l * STAP;
    let best = Infinity;
    for (const a of ACTIES) {
      const st = stap(slots[t], e, a);
      const k = st[1] + interp(tabellen[t + 1], st[0]);
      if (k < best - 1e-9) best = k;
    }
    W[l] = best;
  }
  tabellen[t] = W;
}

// Vooruit: vanaf de huidige inhoud per kwartier de beste actie kiezen.
let e = Math.min(E_MAX, Math.max(E_MIN, mee.reduce((x, a) => x + CAP_KWH * Math.max(a.min, a.soc) / 100, 0)));
const regels = [];
let kPlan = 0, kZonder = 0, kAuto = 0, eAuto = e;
for (let t = 0; t < N; t++) {
  const s = slots[t];
  let best = Infinity, keuze = null, uit = null;
  for (const a of ACTIES) {
    const st = stap(s, e, a);
    const k = st[1] + interp(tabellen[t + 1], st[0]);
    if (k < best - 1e-9) { best = k; keuze = a; uit = st; }
  }
  if (keuze === 'LADEN' && uit[2] < 50) keuze = 'VASTHOUDEN';   // accu is al vol
  regels.push([new Date(s.t).toISOString().slice(0, 16), keuze, Math.round(uit[2]), r(e / CAP_TOT * 100, 0), r(s.koop, 4), Math.round(s.net * 4000), s.vsp ? 1 : 0]);
  kPlan += uit[1] - uit[3];
  e = uit[0];
  // ter vergelijking: zonder accu, en met de accu's altijd op AUTO
  kZonder += kosten(s, s.net);
  const sa = stap(s, eAuto, 'AUTO');
  kAuto += sa[1];
  eAuto = sa[0];
}
kPlan -= restwaarde(e);
kAuto -= restwaarde(eAuto);


// ---------------------------------------------------------------------
// 6. Uitvoeren
// ---------------------------------------------------------------------
const actieNu = regels[0][1];
let vorige = global.get('laadplan_actie');
if (!vorige || typeof vorige !== 'object') vorige = {};
global.set('laadplan', { gemaakt: nu.toISOString(), live: LIVE, actie: actieNu, soc, pvFactor: r(pvFactor, 2), eta: r(ETA_LADEN, 3), regels });

let uitvoer = 'proefstand: niks aangestuurd';
if (LIVE) {
  try {
    const gedaan = [];
    const ongrid = a => val(a.caps, 'measure_power_ongrid') || 0;   // + = laden
    // wat het huis nu vraagt zonder de accu's (W, + = vraag, - = overschot)
    const vraagNu = p1W == null ? slots[0].net * 4000 : p1W - mee.reduce((x, a) => x + ongrid(a), 0);

    // Zekeringbewaking: de hoogste fasestroom van de P1 bepaalt hoeveel er nog bij mag.
    const iMax = Math.max(...['l1', 'l2', 'l3'].map(f => Math.abs(val(p1, 'measure_current.' + f) || 0)));
    const ruimteW = a => Math.floor(((FASE_MAX_A - iMax) * 230 + Math.max(0, ongrid(a))) / 50) * 50;

    // Bij een kleine vraag of klein overschot: 1 accu op AUTO (beter rendement, geen tegenwerken).
    // Bij vraag de accu met de meeste ruimte boven zijn ondergrens, bij overschot de leegste.
    let solo = null;
    if (actieNu === 'AUTO' && mee.length > 1 && Math.abs(vraagNu) < EEN_ACCU_ONDER_W) {
      const kan = vraagNu > 0 ? mee.filter(a => a.soc > a.min + 1) : mee.filter(a => a.soc < SOC_MAX);
      if (kan.length) solo = kan.reduce((x, a) => (vraagNu > 0 ? (a.soc - a.min > x.soc - x.min) : (a.soc < x.soc)) ? a : x);
    }

    // Controle op de vorige opdracht: reageert de accu en komt er nog data binnen?
    for (const a of mee) {
      const stil = val(a.caps, 'last_message_received');   // seconden sinds het laatste bericht van de accu
      if (stil != null && stil > STIL_ALARM_S) meldFout(a.naam + ' stuurt geen data meer, controleer wifi en de Marstek-app in Homey');
      else if (vorige[a.id] === 'LADEN' && a.soc < 97 && ongrid(a) < 200) meldFout(a.naam + ' laadt niet terwijl dat wel de opdracht was');
    }

    // Elke accu apart: een storing bij de ene houdt de andere niet tegen.
    await Promise.all(mee.map(async a => {
     try {
      let act = actieNu, pLaad = P_MAX_W, noot = '';

      // onder de eigen ondergrens niet verder ontladen (reserve voor de noodstroom van Venus1)
      if (a.min > 12 && a.soc <= a.min && (act === 'VERKOPEN' || (act === 'AUTO' && slots[0].net > 0))) act = 'VASTHOUDEN';
      if (act === 'AUTO' && solo && solo !== a) { act = 'VASTHOUDEN'; noot = ' (andere accu regelt)'; }
      if (act === 'LADEN') {
        const temp = val(a.caps, 'measure_temperature');
        pLaad = Math.min(P_MAX_W, ruimteW(a));
        if (temp != null && temp < KOUD_STOP) { act = 'VASTHOUDEN'; noot = ' (te koud om te laden: ' + temp + ' C)'; }
        else if (pLaad < MIN_LAAD_W) { act = 'VASTHOUDEN'; noot = ' (geen ruimte op de zekering, ' + r(iMax, 1) + ' A)'; }
        else if (pLaad < P_MAX_W) noot = ' ' + pLaad + ' W (zekering, ' + r(iMax, 1) + ' A)';
      }

      if (act === 'LADEN') await kaart(a.id, 'marstek_passive_mode', { power: LAAD_TEKEN * pLaad, seconds: OPDRACHT_SECONDEN });
      else if (act === 'VERKOPEN') await kaart(a.id, 'marstek_passive_mode', { power: -LAAD_TEKEN * P_MAX_W, seconds: OPDRACHT_SECONDEN });
      else if (act === 'VASTHOUDEN') await kaart(a.id, 'marstek_passive_mode', { power: 0, seconds: OPDRACHT_SECONDEN });
      else if (vorige[a.id] !== 'AUTO' || nu.getMinutes() < 15) await kaart(a.id, 'marstek_auto_mode', {});   // AUTO elk uur herhalen

      vorige[a.id] = act;
      gedaan.push(a.naam + ' ' + act + noot);
     } catch (err) {
      gedaan.push(a.naam + ' MISLUKT');
      meldFout(a.naam + ' aansturen mislukt: ' + err.message);
     }
    }));
    global.set('laadplan_actie', vorige);
    uitvoer = 'aangestuurd: ' + gedaan.join(', ');
  } catch (err) {
    uitvoer = 'AANSTUREN MISLUKT: ' + err.message;
    meldFout(uitvoer);
  }
}

// Bewaking: als Venus1 niet meedoet mag hij niet ontladen terwijl Venus2 van het net laadt.
const v1 = ACCUS.find(a => a.id === VENUS1);
const v1W = val(v1.caps, 'measure_power_ongrid');
if (!v1.stuur && actieNu === 'LADEN' && v1W != null && v1W < -200) {
  const w = 'LET OP: Venus1 ontlaadt ' + Math.round(-v1W) + ' W terwijl Venus2 laadt';
  console.log(w);
  meldFout(w);
}


// ---------------------------------------------------------------------
// 7. Scorelog per dag (voor de wekelijkse controle)
// ---------------------------------------------------------------------
// Velden per dag:
//   vanaf  tijd van de eerste meting     n    aantal gemeten kwartieren
//   vV     voorspeld verbruik (kWh)      vPv  voorspelde opwek (kWh)
//   afn    van het net (kWh)             ter  naar het net (kWh)
//   acc    netto in de accu's geladen    pv   opwek (kWh)
//   k      kosten (EUR)                  kZ   kosten als er geen accu's waren (EUR)
//   p      gemiddelde prijs              act  aantal kwartieren per actie
//   vsp    voorspelling voor latere dagen: [gemiddelde prijs, verbruik, opwek, 1 = prijs voorspeld]
try {
  let score = global.get('lp_score');
  if (!score || typeof score !== 'object') score = {};
  const afn = val(p1, 'meter_power.consumed'), ter = val(p1, 'meter_power.returned');
  const accuNet = ACCUS.reduce((x, a) => x + (val(a.caps, 'meter_power.imported') || 0) - (val(a.caps, 'meter_power.exported') || 0), 0);

  let d = score[vandaag];
  if (!d) {
    // eerste run van de dag: de voorspelling vastleggen
    const perDag = {};
    for (const s of slots) {
      const k = dagStr(new Date(s.t));
      const x = perDag[k] = perDag[k] || { v: 0, pv: 0, p: 0, n: 0, vsp: 0 };
      x.v += s.verbruik; x.pv += s.pv; x.p += s.koop; x.n++; x.vsp += s.vsp ? 1 : 0;
    }
    const pd = pc[vandaag] || [];
    d = score[vandaag] = {
      vanaf: lokTijd(nu).slice(-5), vV: r(perDag[vandaag].v, 1), vPv: r(perDag[vandaag].pv, 1),
      n: 0, pv: 0, afn: 0, ter: 0, acc: 0, k: 0, kZ: 0, act: {}, vsp: {},
      p: pd.length ? r(pd.reduce((x, y) => x + allIn(y), 0) / pd.length, 4) : null,
    };
    for (const k of Object.keys(perDag)) {
      if (k !== vandaag && perDag[k].n >= 90) d.vsp[k] = [r(perDag[k].p / perDag[k].n, 4), r(perDag[k].v, 1), r(perDag[k].pv, 1), perDag[k].vsp ? 1 : 0];
    }
  }

  // een keer per kwartier bijwerken met het verschil in tellerstanden sinds de vorige run
  const vg = global.get('lp_score_vorig');
  if (!vg || vg.kw !== lpTijd) {
    if (vg && afn != null && ter != null && vg.afn != null && vg.ter != null && nu.getTime() - vg.t < 40 * 60000) {
      const dA = afn - vg.afn, dT = ter - vg.ter, dAcc = accuNet - vg.acc;
      if (dA >= 0 && dT >= 0 && dA < 5 && dT < 5 && Math.abs(dAcc) < 3) {
        const zonder = dA - dT - dAcc;   // wat het net had geleverd zonder accu's
        d.afn = r(d.afn + dA, 3);
        d.ter = r(d.ter + dT, 3);
        d.acc = r(d.acc + dAcc, 3);
        d.k = r(d.k + dA * vg.koop - dT * vg.verkoop, 4);
        d.kZ = r(d.kZ + (zonder >= 0 ? zonder * vg.koop : zonder * vg.verkoop), 4);
        d.n++;
      }
    }
    d.pv = r(d.pv + pvNu / 1000 * 0.25, 3);
    d.act[actieNu] = (d.act[actieNu] || 0) + 1;
    global.set('lp_score_vorig', { t: nu.getTime(), kw: lpTijd, afn, ter, acc: accuNet, koop: slots[0].koop, verkoop: slots[0].verkoop });
  }

  const dagen = Object.keys(score).sort();
  while (dagen.length > SCORE_DAGEN) delete score[dagen.shift()];
  global.set('lp_score', score);
} catch (e) { console.log('Scorelog bijwerken mislukt: ' + e.message); }


// ---------------------------------------------------------------------
// 8. Wekelijkse controle starten
// ---------------------------------------------------------------------
// Maandag vanaf 5 uur, of als er nog geen weekvoorspelling is. Hooguit een poging per 6 uur.
try {
  const wk = global.get('lp_week'), poging = global.get('lp_week_poging') || 0;
  const maandag = new Date(vandaag + 'T12:00:00Z').getUTCDay() === 1;
  const oud = !wk || !wk.t || nu.getTime() - wk.t > 7.5 * 86400000 || (maandag && lokUur(nu) >= 5 && nu.getTime() - wk.t > 86400000);
  if (WEEK_SCRIPT && oud && nu.getTime() - poging > 6 * UUR) {
    global.set('lp_week_poging', nu.getTime());
    Homey.flow.runFlowCardAction({ uri: 'homey:app:com.athom.homeyscript', id: 'homey:app:com.athom.homeyscript:run', args: { script: { id: WEEK_SCRIPT, name: 'Laadplanner-Week' } } })
      .catch(e => meldFout('wekelijkse controle starten mislukt: ' + e.message));
    console.log('Wekelijkse controle gestart');
  }
} catch (e) { console.log('Wekelijkse controle starten mislukt: ' + e.message); }


// ---------------------------------------------------------------------
// 9. Verslag
// ---------------------------------------------------------------------
// opeenvolgende kwartieren met dezelfde actie samenvoegen tot een blok
const blokken = [];
for (const x of regels) {
  const l = blokken[blokken.length - 1];
  if (l && l.actie === x[1]) { l.tot = x[0]; l.minP = Math.min(l.minP, x[4]); l.maxP = Math.max(l.maxP, x[4]); }
  else blokken.push({ actie: x[1], van: x[0], tot: x[0], minP: x[4], maxP: x[4], socStart: x[3] });
}
const profielUren = wk => som.map((x, u) => verbruikKw(u, wk));
const bijgesteld = Object.keys(CFG).filter(k => typeof CFG[k] === 'number' && k !== 't');

console.log('LAADPLAN ' + lokTijd(nu) + ' | ' + mee.map(a => a.naam + ' ' + a.soc + '%').join(', ') + ' | ' + (LIVE ? 'LIVE' : 'PROEF') + ' | ' + uitvoer);
console.log('Rendement per richting: ' + r(ETA_LADEN, 3) + ' (' + rteTekst + '), heen en terug ' + r(ETA_LADEN * ETA_ONTLADEN * 100, 0) + '%');
if (Object.keys(CFG).length) console.log('Bijgestelde instellingen (lp_config): ' + bijgesteld.map(k => k + '=' + CFG[k]).join(', ') + (CFG.dagFactor ? ' | dagfactor vandaag ' + dagF(vandaag) : ''));
console.log('Laden van het net loont vanaf: laadprijs x ' + r(1 / (ETA_LADEN * ETA_ONTLADEN), 2) + ' + ' + r((SLIJTAGE + MIN_MARGE) * 100, 1) + ' ct (bij 30 ct laden is dat een piek boven ' + r((0.30 / (ETA_LADEN * ETA_ONTLADEN) + SLIJTAGE + MIN_MARGE) * 100, 0) + ' ct)');
console.log('Zon: factor ' + r(pvFactor, 2) + ' W per W/m2 (' + nKal + ' meetpunten), verbruiksprofiel uit ' + cnt.reduce((a, b) => a + b, 0) + ' kwartieren');
console.log('Verbruik werkdag per uur (kW, 0-23u): ' + profielUren(0).map(x => r(x, 1)).join(' '));
console.log('Verbruik weekend per uur (kW, 0-23u): ' + profielUren(1).map(x => r(x, 1)).join(' '));
global.set('lp_profiel', { werkdag: profielUren(0).map(x => r(x, 2)), weekend: profielUren(1).map(x => r(x, 2)) });
console.log('Prijzen bekend tot ' + lokTijd(new Date(slots[nBekend - 1].t + KW)) + (N > nBekend ? ', daarna voorspeld tot ' + lokTijd(new Date(slots[N - 1].t + KW)) : ', geen voorspelling beschikbaar'));
console.log('Verwachte opwek: ' + r(slots.reduce((x, s) => x + s.pv, 0), 1) + ' kWh, verwacht verbruik: ' + r(slots.reduce((x, s) => x + s.verbruik, 0), 1) + ' kWh over ' + r(N / 4, 1) + ' uur');
for (const b of blokken) {
  const eind = new Date(new Date(b.tot + ':00Z').getTime() + KW);
  console.log(lokTijd(new Date(b.van + ':00Z')) + ' - ' + lokTijd(eind).slice(-5) + '  ' + (b.actie + '          ').slice(0, 10) +
    '  prijs ' + r(b.minP, 2).toFixed(2) + '-' + r(b.maxP, 2).toFixed(2) + '  accu vanaf ' + b.socStart + '%');
}
console.log('Verwachte kosten tot ' + lokTijd(new Date(slots[N - 1].t + KW)) + ': zonder accu EUR ' + r(kZonder, 2) +
  ' | alleen AUTO EUR ' + r(kAuto, 2) + ' | dit plan EUR ' + r(kPlan, 2));


// ---------------------------------------------------------------------
// 10. Naar het dashboard
// ---------------------------------------------------------------------
// Een storing hier heeft geen invloed op de sturing: die is dan al gedaan.
if (DASHBOARD_URL) {
  try {
    const teller = (c, k) => val(c, k);
    const accuV1 = ACCUS.find(a => a.id === VENUS1), accuV2 = ACCUS.find(a => a.id === VENUS2);
    const temps = ACCUS.map(a => val(a.caps, 'measure_temperature')).filter(x => x != null);
    const pakket = {
      v: 1,
      meting: {
        t: lpTijd, prijs: r(slots[0].koop, 4), net_w: p1W, pv_w: pvNu, actie: actieNu,
        soc1: accuV1.soc, soc2: accuV2.soc,
        w1: val(accuV1.caps, 'measure_power_ongrid'), w2: val(accuV2.caps, 'measure_power_ongrid'),
        afn: teller(p1, 'meter_power.consumed'), ter: teller(p1, 'meter_power.returned'),
        in1: teller(accuV1.caps, 'meter_power.imported'), uit1: teller(accuV1.caps, 'meter_power.exported'),
        in2: teller(accuV2.caps, 'meter_power.imported'), uit2: teller(accuV2.caps, 'meter_power.exported'),
        temp: temps.length ? Math.min(...temps) : null,
      },
      // per kwartier: [tijd, actie, accu W, accu %, prijs, verbruik W, opwek W, 1 = prijs voorspeld]
      plan: {
        gemaakt: nu.toISOString(), nBekend,
        kosten: { zonder: r(kZonder, 2), auto: r(kAuto, 2), plan: r(kPlan, 2) },
        slots: regels.map((x, i) => [x[0], x[1], x[2], x[3], x[4], Math.round(slots[i].verbruik * 4000), Math.round(slots[i].pv * 4000), x[6]]),
      },
      status: {
        t: nu.toISOString(), live: LIVE, actie: actieNu, uitvoer,
        accus: ACCUS.map(a => ({ naam: a.logisch, min: a.min, soc: a.soc, w: val(a.caps, 'measure_power_ongrid'), noodstroom_w: val(a.caps, 'measure_power_offgrid'),
          temp: val(a.caps, 'measure_temperature'), opdracht: vorige[a.id] || null, stil_s: val(a.caps, 'last_message_received') })),
        net_w: p1W, pv_w: pvNu, prijs: r(slots[0].koop, 4),
        fasen_a: ['l1', 'l2', 'l3'].map(f => val(p1, 'measure_current.' + f)),
      },
      model: { eta: r(ETA_LADEN, 3), eta_tekst: rteTekst, pvFactor: r(pvFactor, 2), nKal, cap_kwh: CAP_KWH,
        drempel: { factor: r(1 / (ETA_LADEN * ETA_ONTLADEN), 3), slijtage: SLIJTAGE, marge: MIN_MARGE } },
      profiel: { werkdag: profielUren(0).map(x => r(x, 3)), weekend: profielUren(1).map(x => r(x, 3)) },
      config: CFG,
      score: global.get('lp_score') || {},
      week: global.get('lp_week') || null,
      week_log: global.get('lp_week_log') || [],
      fout: global.get('laadplan_fout') || null,
    };
    if (nu.getMinutes() < 15) pakket.historie = { accu_log: alog, lp_log: lpLog };   // eens per uur
    const antwoord = await Promise.race([
      fetch(DASHBOARD_URL, { method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + DASHBOARD_TOKEN }, body: JSON.stringify(pakket) }),
      wait(5000).then(() => { throw new Error('geen antwoord binnen 5 seconden'); }),
    ]);
    if (!antwoord.ok) throw new Error('HTTP ' + antwoord.status);
    global.set('laadplan_fout', '');   // geslaagd: de fout van een eerdere run (of van deze, die zojuist is meegestuurd) is afgehandeld
  } catch (e) {
    console.log('Dashboard bijwerken mislukt: ' + e.message);
    meldFout('dashboard niet bereikbaar, controleer of de container draait');
  }
}

return 'Nu: ' + actieNu + ' | ' + uitvoer + ' | plan bespaart EUR ' + r(kZonder - kPlan, 2) + ' t.o.v. geen accu en EUR ' + r(kAuto - kPlan, 2) + ' t.o.v. alleen AUTO';

} catch (err) {
  return await terugval('fout in de planner: ' + err.message);
}
