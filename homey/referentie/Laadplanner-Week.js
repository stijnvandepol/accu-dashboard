// =====================================================================
// Laadplanner-Week
// =====================================================================
// Wekelijkse controle van de Laadplanner. Doet vier dingen:
//   1. Terugblik   : legt per dag de voorspelling naast wat er echt gebeurde (uit 'lp_score').
//   2. Voorspelling: maakt een verwachting per dag voor de komende 7 dagen
//                    (verbruik, opwek, prijs, kosten) op basis van weer en historie.
//   3. Bijstellen  : past instellingen van de Laadplanner aan ('lp_config'), altijd binnen
//                    vaste grenzen en met een maximale stap per week.
//   4. Verslag     : bewaart alles in 'lp_week' en 'lp_week_log' en zet een melding in Homey.
//
// Met een Claude API-sleutel (CLAUDE_API_KEY hieronder) beoordeelt Claude de cijfers
// en stelt de voorspelling en instellingen voor. Zonder sleutel, of als Claude niet bereikbaar is,
// gebruikt het script de eigen berekening (regressie op buitentemperatuur). De Laadplanner zelf
// blijft altijd werken; dit script kan hem alleen bijsturen binnen de grenzen.
//
// Wordt gestart door de Laadplanner (maandag vanaf 5 uur) en kan ook met de hand gedraaid worden.
// =====================================================================

// ---------- instellingen ----------
const CLAUDE_API_KEY = '';              // plak hier je Claude API-sleutel tussen de aanhalingstekens; leeg = eigen berekening
const MODEL = 'claude-sonnet-5-5';
const API_URL = 'https://api.anthropic.com/v1/messages';
const LAT = 52.1, LON = 5.2;            // eigen ligging (in Homey staat de echte waarde)
const STOOKGRENS = 16;                  // graden C: daaronder stijgt het verbruik met de kou (airco)
const MAX_STAP = 0.25;                  // een instelling mag per week hooguit 25% van zijn bereik verschuiven
const DAGFACTOR_MIN = 0.6, DAGFACTOR_MAX = 1.6;

// Instellingen die bijgesteld mogen worden: [minimum, maximum, standaard, uitleg]
const GRENZEN = {
  MIN_MARGE:        [0, 0.10, 0, 'EUR/kWh extra drempel voor laden van het net, bovenop verlies en slijtage; alleen verhogen als het scorelog laat zien dat netladen geld kost'],
  SLIJTAGE:         [0, 0.06, 0.02, 'EUR per ontladen kWh, rem op handelen bij kleine prijsverschillen'],
  LAAG_W:           [100, 500, 250, 'W per accu waaronder het rendement duidelijk slechter is'],
  ETA_LAAG_KORTING: [0, 0.10, 0.05, 'rendementsverlies per richting onder LAAG_W'],
  EEN_ACCU_ONDER_W: [0, 1500, 600, 'W: bij kleinere vraag regelt 1 accu en houdt de andere vast'],
  VERBRUIK_FACTOR:  [0.6, 1.6, 1, 'schaal op de verbruiksvoorspelling (1 = ongewijzigd)'],
  PV_SCHAAL:        [0.5, 1.5, 1, 'schaal op de zonvoorspelling (1 = ongewijzigd)'],
  KOUD_STOP:        [-5, 5, 1, 'graden C accutemperatuur waaronder niet van het net geladen wordt'],
};

// ---------- hulpjes ----------
const nu = new Date();
const DAG_MS = 86400000;
const rond = (x, n) => { const f = Math.pow(10, n); return Math.round(x * f) / f; };
const begrens = (x, min, max) => Math.min(max, Math.max(min, x));
const dagStr = d => d.toLocaleDateString('sv-SE', { timeZone: 'Europe/Amsterdam' });
const isWeekend = dag => { const g = new Date(dag + 'T12:00:00Z').getUTCDay(); return g === 0 || g === 6; };
const weekdag = dag => ['zo', 'ma', 'di', 'wo', 'do', 'vr', 'za'][new Date(dag + 'T12:00:00Z').getUTCDay()];
const som = lijst => lijst.reduce((a, b) => a + b, 0);
const gemiddelde = lijst => lijst.length ? som(lijst) / lijst.length : null;
// melding op de Homey-tijdlijn
const meld = async tekst => {
  try { await Homey.flow.runFlowCardAction({ uri: 'homey:manager:notifications', id: 'homey:manager:notifications:create_notification', args: { text: tekst } }); }
  catch (e) { console.log('Melding plaatsen mislukt: ' + e.message); }
};

const vandaag = dagStr(nu);
const komendeDagen = [];
for (let i = 0; i < 7; i++) komendeDagen.push(dagStr(new Date(nu.getTime() + i * DAG_MS)));

// ---------- 1. gegevens verzamelen ----------
const score = global.get('lp_score') || {};
const configNu = global.get('lp_config') || {};
const vorigeWeek = global.get('lp_week');
const profiel = global.get('lp_profiel') || {};
const laadplan = global.get('laadplan') || {};
const prijsVoorspelling = global.get('lp_voorspel');
const prijzenBekend = global.get('lp_prijzen') || {};

// Weer: daggemiddelde temperatuur en instraling, 14 dagen terug en 7 dagen vooruit
let weer = {};
try {
  const url = 'https://api.open-meteo.com/v1/forecast?latitude=' + LAT + '&longitude=' + LON +
    '&daily=temperature_2m_mean,shortwave_radiation_sum&past_days=14&forecast_days=8&timezone=Europe%2FAmsterdam';
  const j = await (await fetch(url)).json();
  j.daily.time.forEach((dag, i) => { weer[dag] = { temp: j.daily.temperature_2m_mean[i], straling: j.daily.shortwave_radiation_sum[i] }; });
} catch (e) { console.log('Weer ophalen mislukt: ' + e.message + ' (voorspelling zonder temperatuur)'); }

// ---------- 2. terugblik: voorspeld tegenover werkelijk ----------
// Een dag telt als volledig bij minstens 90 gemeten kwartieren.
const historie = Object.keys(score).sort().filter(dag => dag < vandaag).slice(-14).map(dag => {
  const d = score[dag];
  const verbruik = d.afn - d.ter - d.acc + d.pv;   // wat het huis echt gebruikte
  // prijs die een of twee dagen eerder voor deze dag voorspeld was
  const eerder = Object.keys(score).filter(k => k < dag && score[k].vsp && score[k].vsp[dag] && score[k].vsp[dag][3] === 1).sort();
  return {
    dag, weekdag: weekdag(dag), volledig: d.n >= 90, kwartieren: d.n,
    temp: weer[dag] ? weer[dag].temp : null, straling: weer[dag] ? weer[dag].straling : null,
    verbruikVoorspeld: d.vV, verbruik: rond(verbruik, 1),
    opwekVoorspeld: d.vPv, opwek: rond(d.pv, 1),
    prijs: d.p, prijsVoorspeld: eerder.length ? score[eerder[eerder.length - 1]].vsp[dag][0] : null,
    kosten: rond(d.k, 2), kostenZonderAccu: rond(d.kZ, 2), besparing: rond(d.kZ - d.k, 2),
    acties: d.act,
  };
});
const volledig = historie.filter(h => h.volledig);
const afwijking = (veld, veldVoorspeld) => {
  const paren = volledig.filter(h => h[veldVoorspeld] != null && h[veld] > 0.5);
  return paren.length ? rond(gemiddelde(paren.map(h => (h[veldVoorspeld] - h[veld]) / h[veld])) * 100, 0) : null;
};
const terugblik = {
  dagen: volledig.length,
  besparing: rond(som(volledig.map(h => h.besparing)), 2),
  verbruikAfwijkingPct: afwijking('verbruik', 'verbruikVoorspeld'),   // + = te hoog voorspeld
  opwekAfwijkingPct: afwijking('opwek', 'opwekVoorspeld'),
  prijsAfwijkingPct: afwijking('prijs', 'prijsVoorspeld'),
};
// de weekvoorspelling van vorige keer naast de werkelijkheid
if (vorigeWeek && Array.isArray(vorigeWeek.dagen)) {
  terugblik.vorigeWeekvoorspelling = vorigeWeek.dagen.filter(v => score[v.dag] && score[v.dag].n >= 90).map(v => {
    const h = historie.find(x => x.dag === v.dag);
    return h ? { dag: v.dag, verbruikVoorspeld: v.verbruik, verbruik: h.verbruik, opwekVoorspeld: v.opwek, opwek: h.opwek, kostenVoorspeld: v.kosten, kosten: h.kosten } : null;
  }).filter(Boolean);
}

// ---------- 3. eigen weekvoorspelling (ook de terugval als Claude niet beschikbaar is) ----------
// Verbruik: lineair verband met de kou (graaddagen onder de stookgrens), apart niveau voor het weekend.
// Bij minder dan 5 volledige dagen: het uurprofiel van de Laadplanner.
const profielDag = dag => { const p = isWeekend(dag) ? profiel.weekend : profiel.werkdag; return Array.isArray(p) ? som(p) : null; };
const kou = temp => Math.max(0, STOOKGRENS - temp);
let verbruikModel = null;
{
  const punten = volledig.filter(h => h.temp != null && h.verbruik > 1);
  if (punten.length >= 5) {
    const x = punten.map(h => kou(h.temp)), y = punten.map(h => h.verbruik);
    const xg = gemiddelde(x), yg = gemiddelde(y);
    const sxx = som(x.map(v => (v - xg) * (v - xg)));
    const helling = sxx > 1 ? begrens(som(x.map((v, i) => (v - xg) * (y[i] - yg))) / sxx, 0, 5) : 0;
    verbruikModel = { basis: yg - helling * xg, perGraad: helling, punten: punten.length };
  }
}
const verwachtVerbruik = dag => {
  const w = weer[dag];
  if (verbruikModel && w && w.temp != null) return Math.max(2, verbruikModel.basis + verbruikModel.perGraad * kou(w.temp));
  return profielDag(dag);
};
// Opwek: kWh per MJ/m2 instraling uit de historie, anders de zonfactor van de Laadplanner.
let opwekPerMJ = (laadplan.pvFactor || 6.75) / 3.6;
{
  const punten = volledig.filter(h => h.straling > 0.5);
  if (punten.length >= 3) opwekPerMJ = som(punten.map(h => h.opwek)) / som(punten.map(h => h.straling));
}
// Prijs: gemiddelde all-in prijs per dag, bekend (Frank) of voorspeld (EpexPredictor)
const prijsPerDag = {};
for (const dag of Object.keys(prijzenBekend)) {
  const lijst = prijzenBekend[dag] || [];
  if (lijst.length >= 92) prijsPerDag[dag] = { prijs: gemiddelde(lijst.map(x => x.marketPrice + x.marketPriceTax + x.sourcingMarkupPrice + x.energyTaxPrice)), bron: 'bekend' };
}
if (prijsVoorspelling && Array.isArray(prijsVoorspelling.p)) {
  const laatste = (prijzenBekend[vandaag] || []).slice(-1)[0];
  const opslag = laatste ? laatste.sourcingMarkupPrice + laatste.energyTaxPrice : 0.129;
  const perDag = {};
  for (const [t, markt] of prijsVoorspelling.p) { const dag = dagStr(new Date(t)); (perDag[dag] = perDag[dag] || []).push(markt * 1.21 + opslag); }
  for (const dag of Object.keys(perDag)) if (!prijsPerDag[dag] && perDag[dag].length >= 90) prijsPerDag[dag] = { prijs: gemiddelde(perDag[dag]), bron: 'voorspeld' };
}
const prijsRecent = gemiddelde(historie.filter(h => h.prijs != null).slice(-7).map(h => h.prijs));

const eigenVoorspelling = komendeDagen.map(dag => {
  const w = weer[dag] || {};
  const verbruik = verwachtVerbruik(dag);
  const opwek = w.straling != null ? w.straling * opwekPerMJ : null;
  const pr = prijsPerDag[dag] || { prijs: prijsRecent, bron: 'gemiddelde vorige week' };
  const kosten = (verbruik != null && pr.prijs != null) ? Math.max(0, verbruik - (opwek || 0)) * pr.prijs : null;
  return { dag, weekdag: weekdag(dag), temp: w.temp != null ? w.temp : null,
    verbruik: verbruik != null ? rond(verbruik, 1) : null, opwek: opwek != null ? rond(opwek, 1) : null,
    prijs: pr.prijs != null ? rond(pr.prijs, 3) : null, prijsBron: pr.bron, kosten: kosten != null ? rond(kosten, 2) : null };
});

// ---------- 4. Claude laten beoordelen (optioneel) ----------
const instellingenNu = {};
for (const naam of Object.keys(GRENZEN)) instellingenNu[naam] = (typeof configNu[naam] === 'number') ? configNu[naam] : GRENZEN[naam][2];

const OPDRACHT = [
  'Je bent de wekelijkse controleur van een thuisbatterij-planner in een Nederlands huishouden.',
  'Installatie: 2x Marstek Venus E 3.0 (samen 10,2 kWh, 2x 2,5 kW), zonnepanelen, verwarming met airco, dynamisch contract (Frank Energie, kwartierprijzen).',
  'De planner optimaliseert elk kwartier zelf (dynamisch programmeren). Jij stuurt alleen bij via instellingen en een weekvoorspelling.',
  'Je krijgt JSON met: historie per dag (voorspeld en werkelijk), terugblik, de eigen weekvoorspelling van het script, de huidige instellingen en hun grenzen.',
  'Doe het volgende:',
  '1. Beoordeel waar de voorspellingen structureel naast zaten en of de accu geld opleverde.',
  '2. Geef per dag voor de komende 7 dagen je verwachting. Wijk alleen van de eigen voorspelling af als de data daar reden voor geeft.',
  '3. Stel instellingen alleen bij als de data dat onderbouwt. Bij weinig data (minder dan 5 volledige dagen) of twijfel: niets wijzigen. Blijf binnen de grenzen.',
  'Antwoord met uitsluitend geldig JSON, zonder tekst eromheen, in deze vorm:',
  '{"terugblik":"2-4 zinnen","dagen":[{"dag":"JJJJ-MM-DD","verbruik":0,"opwek":0,"kosten":0}],"config":{"NAAM":waarde},"waarom":"1-3 zinnen over de wijzigingen, of waarom er niets wijzigt"}',
  'Getallen: verbruik en opwek in kWh, kosten in EUR. Schrijf in het Nederlands, kort en feitelijk.',
].join('\n');

const vraagClaude = async sleutel => {
  const invoer = { vandaag, historie, terugblik, eigenVoorspelling, verbruikModel, instellingen: instellingenNu,
    grenzen: Object.fromEntries(Object.keys(GRENZEN).map(n => [n, { min: GRENZEN[n][0], max: GRENZEN[n][1], standaard: GRENZEN[n][2], uitleg: GRENZEN[n][3] }])),
    rendementPerRichting: laadplan.eta || null };
  const res = await fetch(API_URL, {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-api-key': sleutel, 'anthropic-version': '2023-06-01' },
    body: JSON.stringify({ model: MODEL, max_tokens: 1500, system: OPDRACHT, messages: [{ role: 'user', content: JSON.stringify(invoer) }] }),
  });
  const j = await res.json();
  if (!res.ok) throw new Error('API ' + res.status + ': ' + ((j.error && j.error.message) || 'onbekende fout'));
  const tekst = (j.content || []).map(c => c.text || '').join('');
  const begin = tekst.indexOf('{'), eind = tekst.lastIndexOf('}');
  if (begin < 0 || eind <= begin) throw new Error('geen JSON in het antwoord');
  return JSON.parse(tekst.slice(begin, eind + 1));
};

let bron = 'eigen berekening', advies = null, claudeFout = null;
const sleutel = CLAUDE_API_KEY || global.get('claude_api_key');
if (sleutel) {
  try { advies = await vraagClaude(sleutel); bron = 'Claude (' + MODEL + ')'; }
  catch (e) { claudeFout = e.message; console.log('Claude niet gebruikt: ' + e.message + ' (eigen berekening gebruikt)'); }
}

// ---------- 5. controleren en vastleggen ----------
// Weekvoorspelling: de waarden van Claude alleen overnemen als ze geldig en plausibel zijn.
const dagen = eigenVoorspelling.map(eigen => {
  const ai = advies && Array.isArray(advies.dagen) ? advies.dagen.find(x => x && x.dag === eigen.dag) : null;
  const geldig = (v, max) => typeof v === 'number' && isFinite(v) && v >= 0 && v <= max;
  return Object.assign({}, eigen, ai ? {
    verbruik: geldig(ai.verbruik, 150) ? rond(ai.verbruik, 1) : eigen.verbruik,
    opwek: geldig(ai.opwek, 80) ? rond(ai.opwek, 1) : eigen.opwek,
    kosten: geldig(ai.kosten, 100) ? rond(ai.kosten, 2) : eigen.kosten,
  } : {});
});

// Instellingen: alleen bekende namen, binnen de grenzen, met een maximale stap per week.
const configNieuw = Object.assign({}, instellingenNu);
const wijzigingen = [];
if (advies && advies.config && typeof advies.config === 'object') {
  for (const naam of Object.keys(GRENZEN)) {
    const gevraagd = Number(advies.config[naam]);
    if (advies.config[naam] == null || !isFinite(gevraagd)) continue;
    const [min, max] = GRENZEN[naam], stap = (max - min) * MAX_STAP, oud = instellingenNu[naam];
    const nieuw = rond(begrens(begrens(gevraagd, oud - stap, oud + stap), min, max), 3);
    if (nieuw !== oud) { configNieuw[naam] = nieuw; wijzigingen.push(naam + ': ' + oud + ' -> ' + nieuw); }
  }
}
// Dagfactor: verwacht verbruik gedeeld door wat de Laadplanner zelf voor die dag zou rekenen
// (uurprofiel x VERBRUIK_FACTOR), zodat de twee niet dubbel tellen.
const dagFactor = {};
for (const d of dagen) {
  const basis = profielDag(d.dag);
  if (basis && d.verbruik != null) dagFactor[d.dag] = rond(begrens(d.verbruik / (basis * configNieuw.VERBRUIK_FACTOR), DAGFACTOR_MIN, DAGFACTOR_MAX), 2);
}
global.set('lp_config', Object.assign({}, configNieuw, { dagFactor, t: nu.getTime(), bron }));

const week = {
  t: nu.getTime(), gemaakt: nu.toISOString(), bron, claudeFout,
  terugblik, terugblikTekst: advies && typeof advies.terugblik === 'string' ? advies.terugblik.slice(0, 800) : null,
  dagen, dagFactor, wijzigingen, waarom: advies && typeof advies.waarom === 'string' ? advies.waarom.slice(0, 600) : null,
  verbruikModel,
};
global.set('lp_week', week);
let logboek = global.get('lp_week_log');
if (!Array.isArray(logboek)) logboek = [];
logboek.push({ gemaakt: week.gemaakt, bron, terugblik, wijzigingen, waarom: week.waarom, config: configNieuw, dagen });
global.set('lp_week_log', logboek.slice(-26));   // een half jaar bewaren

// ---------- 6. verslag ----------
const totaal = veld => { const w = dagen.map(d => d[veld]).filter(v => v != null); return w.length ? rond(som(w), veld === 'kosten' ? 2 : 0) : '?'; };
console.log('WEEKCONTROLE ' + vandaag + ' | bron: ' + bron + (claudeFout ? ' | Claude-fout: ' + claudeFout : ''));
console.log('Terugblik over ' + terugblik.dagen + ' volledige dagen: besparing EUR ' + terugblik.besparing +
  ' | afwijking verbruik ' + terugblik.verbruikAfwijkingPct + '%, opwek ' + terugblik.opwekAfwijkingPct + '%, prijs ' + terugblik.prijsAfwijkingPct + '% (+ = te hoog voorspeld)');
if (week.terugblikTekst) console.log(week.terugblikTekst);
console.log(verbruikModel ? 'Verbruiksmodel: ' + rond(verbruikModel.basis, 1) + ' kWh per dag + ' + rond(verbruikModel.perGraad, 2) + ' kWh per graad onder ' + STOOKGRENS + ' C (' + verbruikModel.punten + ' dagen)'
  : 'Verbruiksmodel: nog te weinig volledige dagen, het uurprofiel van de Laadplanner wordt gebruikt');
console.log('Komende 7 dagen:');
for (const d of dagen) console.log('  ' + d.weekdag + ' ' + d.dag + '  ' + (d.temp != null ? rond(d.temp, 0) + ' C' : '? C') + '  verbruik ' + d.verbruik + ' kWh  opwek ' + d.opwek + ' kWh  prijs ' + d.prijs + ' (' + d.prijsBron + ')  kosten EUR ' + d.kosten + '  dagfactor ' + (dagFactor[d.dag] || 1));
console.log('Totaal: verbruik ' + totaal('verbruik') + ' kWh, opwek ' + totaal('opwek') + ' kWh, kosten EUR ' + totaal('kosten'));
console.log(wijzigingen.length ? 'Instellingen bijgesteld: ' + wijzigingen.join(', ') : 'Instellingen: niets gewijzigd');
if (week.waarom) console.log(week.waarom);

const samenvatting = 'Laadplanner week: verwacht ' + totaal('verbruik') + ' kWh verbruik, ' + totaal('opwek') + ' kWh opwek, EUR ' + totaal('kosten') +
  '. Vorige periode bespaard: EUR ' + terugblik.besparing + '. ' + (wijzigingen.length ? 'Bijgesteld: ' + wijzigingen.join(', ') : 'Niets gewijzigd') + ' (' + bron + ').';
await meld(samenvatting);
return samenvatting;
