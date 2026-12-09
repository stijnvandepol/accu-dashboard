// =====================================================================
// Klimaat-Regelaar
// =====================================================================
// De airco volgt de Nefit-thermostaat en doet het meeste werk; de CV springt bij.
// Wordt elke 5 minuten en bij thermostaat-wijzigingen gestart door flow "Klimaat: airco volgt thermostaat".
//
// Aan en uit (alleen bij verwarmen, buiten < 15 graden)
//   aan  als de thermostaat op de dagstand staat (>= 19) of er zonoverschot is, iemand thuis is
//        en het tussen 06:30 en 22:00 is
//   uit  als de thermostaat op de lage stand staat (nacht of overdag weg) of niemand thuis is
//
// Streeftemperatuur van de airco = thermostaat + een toeslag:
//   basis            +0,5   airco hangt net boven de thermostaat, zodat hij het werk doet
//   te koud          +1,0   als het bij de thermostaat kouder is dan ingesteld
//   zonoverschot     +1,5   alleen als de accu's vol zijn of al voluit laden (accu's eerst)
//   voorverwarmen    +1,0   goedkoop kwartier en binnen 3 uur wordt het minstens 25% duurder;
//                    +1,5   als het minstens 50% duurder wordt (hoe hoger de piek, hoe meer warmte vooruit);
//                           niet als de accu's op dat moment het huis voeden
//   gas goedkoper    -1,5   staat uit (GAS_OVERNAME): stroom is voor ons altijd goedkoper dan gas
//   ochtend          -1,0   06-09 uur: de CV warmt de vloer op
//
// Prijzen komen uit het laadplan van script Laadplanner (Frank-kwartierprijzen, all-in).
// Is er geen vers laadplan, dan regelt de airco zonder prijssturing.
// Koelen in de zomer blijft bij de flows "Airco aan: koelen" en "Airco uit".
// =====================================================================

// ---------- apparaten ----------
const AIRCO_ID = '1a89e8f1-521f-404b-ac01-257f287191ed';
const NEFIT_ID = 'e72e9cf6-9b17-4510-9d9d-e14d74d79b40';
const P1_ID    = '3c27a341-73ab-4ec3-bc03-31a93fb8a4d6';
const ZON = [   // omvormers: [apparaat, capability met het vermogen in W]
  ['5d016ed3-b985-47ed-8f59-cd1e4c06365b', 'measure_power'],
  ['05660e12-019f-46ad-b8f8-e5bb2540d5d6', 'measure_devicecapabilities_number-custom_12.number1'],
];
const ACCUS = [   // min = ondergrens in %, gelijk aan de Laadplanner
  { id: 'b403bed7-4a9a-4c3b-9b27-2d405bf13cb5', min: 30 },   // Venus1
  { id: 'd999a3c8-455a-4b03-a2a4-0af46947ec55', min: 12 },   // Venus2
];

// ---------- instellingen ----------
const BASIS         = 0.5;    // airco net iets boven de thermostaat: airco leidt
const INHAAL        = 1.0;    // extra als het bij de thermostaat te koud is
const OVERSCHOT     = 1.5;    // extra bij zonoverschot
const VOORVERWARMEN = 1.0;    // extra in een goedkoop kwartier voor een duurdere periode
const VOORVERWARMEN_STERK = 1.5;   // idem voor een hoge piek
const OCHTEND       = -1.0;   // 06-09: CV warmt de vloer op
const DUUR          = -1.5;   // stroom duurder dan gas: CV neemt het over
const MIN_T = 16, MAX_T = 22.5;   // comfort in huis 19-22, airco hangt iets warmer in de keuken
const BUITEN_MAX    = 15;     // boven 15 graden buiten niet verwarmen
const NODIG_VANAF   = 19;     // 18 = onze uit-stand, vanaf 19 is warmte nodig
const EXPORT_AAN    = -800;   // W: meer dan 800 W teruglevering = overschot
const EXPORT_UIT    = 300;    // W: overschot-stand blijft tot import > 300 W

// Prijssturing
const PRIJS_STUREN   = true;  // false = airco regelt zonder naar prijzen te kijken
const VOORUIT_UREN   = 12;    // goedkoop = bij het goedkoopste kwart van de komende 12 uur
const STRAKS_UREN    = 3;     // warmte uit de airco blijft maar een paar uur hangen
const MIN_VERSCHIL   = 1.25;  // straks moet minstens 25% duurder zijn, anders kost voorverwarmen meer dan het oplevert
const STERK_VERSCHIL = 1.5;   // vanaf 50% duurder: sterker voorverwarmen
const GAS_OVERNAME   = false; // true = boven GAS_GRENS en met lege accu's neemt de CV het over
const GAS_GRENS      = 0.60;  // EUR/kWh: daarboven is stoken op gas goedkoper (bij COP ~3,5)
const PLAN_MAX_MIN   = 40;    // een laadplan ouder dan dit wordt niet gebruikt
const ACCU_ONTLAADT_W = -300; // samen meer dan 300 W ontladen = de accu's voeden het huis
const ACCU_LEEG_MARGE = 3;    // % boven de ondergrens telt nog als leeg

// ---------- metingen ----------
const [airco, nefit, p1] = await Promise.all([AIRCO_ID, NEFIT_ID, P1_ID].map(id => Homey.devices.getDevice({ id })));
const v = (d, c) => d.capabilitiesObj?.[c]?.value;

const nu        = new Date();
const uur       = Number(nu.toLocaleString('nl-NL', { hour: '2-digit', hour12: false, timeZone: 'Europe/Amsterdam' }));
const aan       = v(airco, 'onoff') === true;
const buiten    = v(airco, 'measure_temperature.outdoor') ?? v(nefit, 'measure_temperature.outdoor');
const nefitSet  = v(nefit, 'target_temperature');
const nefitMeet = v(nefit, 'measure_temperature');
const net       = v(p1, 'measure_power');   // + = afname, - = teruglevering

if (nefitSet == null) return 'Geen thermostaatwaarde, niets gedaan';
if (buiten != null && buiten >= BUITEN_MAX) return 'Buiten ' + buiten + ' graden, geen verwarmingsregeling';

// ---------- zonoverschot ----------
// Met hysterese, zodat de airco niet steeds op en neer gaat.
// Alleen echt zonne-overschot telt, niet teruglevering doordat een accu ontlaadt.
let zon = 0;
for (const [id, cap] of ZON) {
  try { const d = await Homey.devices.getDevice({ id }); zon += Number(d.capabilitiesObj?.[cap]?.value) || 0; } catch (e) { }
}
let overschot = global.get('klimaat_overschot') === true;
if (net != null) {
  if (net <= EXPORT_AAN && zon >= 800) overschot = true;
  else if (net > EXPORT_UIT || zon < 300) overschot = false;
}
global.set('klimaat_overschot', overschot);

// ---------- accu's ----------
// Venus-waarden: positief = laden, negatief = ontladen.
const accuSoc = []; let accuLaad = 0, accuLeeg = true;
for (const a of ACCUS) {
  try {
    const d = await Homey.devices.getDevice({ id: a.id });
    const soc = d.capabilitiesObj?.measure_battery?.value, pw = d.capabilitiesObj?.measure_power_ongrid?.value;
    if (soc != null) { accuSoc.push(soc); if (soc > a.min + ACCU_LEEG_MARGE) accuLeeg = false; }
    if (pw != null) accuLaad += pw;
  } catch (e) { }
}
if (!accuSoc.length) accuLeeg = false;   // onbekend: niet als leeg behandelen
const accuVol      = accuSoc.length > 0 && Math.min(...accuSoc) >= 90;
const accuOpMax    = accuLaad >= 4000;
const accuOntlaadt = accuLaad <= ACCU_ONTLAADT_W;
const accuInfo     = accuSoc.length ? 'accu ' + accuSoc.join('/') + '% ' + (accuLaad >= 0 ? 'laden ' : 'ontladen ') + Math.abs(accuLaad) + ' W' : 'accu onbekend';

// Accu's krijgen voorrang op zonne-overschot: de airco stookt pas extra als ze (bijna) vol zijn
// of al op vol vermogen laden. Stroom in de accu is later overal voor te gebruiken, warmte niet.
if (overschot && accuSoc.length > 0 && !accuVol && !accuOpMax) overschot = false;

// ---------- prijzen uit het laadplan ----------
// regel in het laadplan: [tijd (UTC), actie, vermogen, accu %, prijs, netto vraag, voorspeld]
let prijs = null, voorverwarmen = 0, prijsInfo = 'geen prijssturing';
if (PRIJS_STUREN) {
  const plan = global.get('laadplan');
  const vers = plan && plan.gemaakt && Array.isArray(plan.regels) && nu - new Date(plan.gemaakt) < PLAN_MAX_MIN * 60000;
  const t0 = nu.getTime();
  const komend = vers ? plan.regels.filter(x => { const t = new Date(x[0] + ':00Z').getTime(); return t > t0 - 15 * 60000 && t < t0 + VOORUIT_UREN * 3600000; }).map(x => x[4]) : [];
  if (komend.length >= 8) {
    prijs = komend[0];
    const oplopend = komend.slice().sort((a, b) => a - b);
    const goedkoopTot = oplopend[Math.floor(oplopend.length * 0.25)];
    const piekStraks = Math.max(...komend.slice(1, 1 + STRAKS_UREN * 4));
    // De grens is relatief: op een dure dag telt het goedkoopste kwart van die dag, en een hogere piek geeft meer voorverwarming.
    if (prijs > 0 && prijs <= goedkoopTot && piekStraks >= prijs * MIN_VERSCHIL) voorverwarmen = piekStraks >= prijs * STERK_VERSCHIL ? VOORVERWARMEN_STERK : VOORVERWARMEN;
    else if (prijs <= 0) voorverwarmen = VOORVERWARMEN_STERK;   // gratis of negatieve prijs
    prijsInfo = 'prijs ' + prijs + ', goedkoop tot ' + goedkoopTot + ', piek binnen ' + STRAKS_UREN + ' uur ' + piekStraks;
  } else prijsInfo = 'geen vers laadplan, geen prijssturing';
}

// ---------- aan of uit ----------
const thuis = Object.values(await Homey.users.getUsers()).some(u => u.present);
const dagstand = nefitSet >= NODIG_VANAF;
const nodig = dagstand || overschot;
// De airco-app geeft soms 'Apparaat reageert niet' terwijl de wijziging wel doorkomt; daarom geen harde fout.
const zet = async (capabilityId, value) => {
  try { await Homey.devices.setCapabilityValue({ deviceId: AIRCO_ID, capabilityId, value }); }
  catch (e) { console.log('Melding bij ' + capabilityId + ': ' + (e && (e.message || JSON.stringify(e)))); }
};
if (!nodig || !thuis) {
  const waarom = !thuis ? 'niemand thuis' : 'thermostaat op lage stand (' + nefitSet + ')';
  if (aan) { await zet('onoff', false); console.log('Airco uit: ' + waarom); return 'Airco uitgezet: ' + waarom; }
  return 'Airco blijft uit: ' + waarom;
}
if (!aan) {
  const minNu = Number(nu.toLocaleString('nl-NL', { minute: '2-digit', timeZone: 'Europe/Amsterdam' }));
  const tijd = uur * 60 + minNu;
  if (tijd < 6 * 60 + 30 || tijd >= 22 * 60) return 'Airco blijft uit: nachtrust (22:00-06:30)';
  await zet('onoff', true);
  console.log('Airco aangezet: warmte nodig (thermostaat ' + nefitSet + (overschot ? ', zonoverschot' : '') + ')');
}

// ---------- streeftemperatuur ----------
let offset = BASIS;
const redenen = ['basis +' + BASIS];
if (nefitMeet != null && nefitMeet < nefitSet - 0.3) { offset += INHAAL; redenen.push('te koud bij thermostaat +' + INHAAL); }

if (overschot) {
  offset += OVERSCHOT; redenen.push('zonoverschot +' + OVERSCHOT);
} else if (voorverwarmen && dagstand && !accuOntlaadt) {
  offset += voorverwarmen; redenen.push('goedkoop kwartier, straks duurder +' + voorverwarmen);
} else if (GAS_OVERNAME && prijs != null && prijs >= GAS_GRENS && accuLeeg) {
  offset += DUUR; redenen.push('stroom duurder dan gas en accu leeg ' + DUUR);
} else if (uur >= 6 && uur < 9) {
  offset += OCHTEND; redenen.push('ochtend, CV doet vloer ' + OCHTEND);
}

let doel = Math.round((nefitSet + offset) * 2) / 2;
doel = Math.min(MAX_T, Math.max(MIN_T, doel));

const huidig = v(airco, 'target_temperature');
const stand  = v(airco, 'operating_mode');
if (stand !== 'heat') await zet('operating_mode', 'heat');
if (huidig !== doel)  await zet('target_temperature', doel);

const msg = 'Airco (' + stand + ') ' + huidig + ' -> ' + doel + ' (thermostaat ' + nefitSet + ', gemeten ' + nefitMeet + ', buiten ' + buiten +
  ', net ' + net + ' W, zon ' + zon + ' W, ' + accuInfo + ', ' + prijsInfo + '): ' + redenen.join(', ');
console.log(msg);
return msg;
