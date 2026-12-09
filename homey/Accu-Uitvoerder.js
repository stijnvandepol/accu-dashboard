// =====================================================================
// Accu-Uitvoerder
// =====================================================================
// Dunne uitvoerder voor de thuisaccu's. Het rekenwerk gebeurt in de container (accu-dashboard);
// dit script meet, vraagt de container wat er moet gebeuren, controleert dat en voert het uit.
// Elk kwartier gestart door een flow (zoals nu de Laadplanner).
//
//   1. Meten        : P1-meter, accu's en zonnepanelen uitlezen.
//   2. Vragen       : POST naar /api/stap van de container; antwoord = opdracht per accu + plan.
//   3. Controleren  : veiligheidsregels in Homey gaan altijd voor (zekering, Venus1-reserve, kou).
//   4. Uitvoeren    : flowkaarten van de Marstek Venus Connector.
//   5. Terugval     : container onbereikbaar -> het laatst ontvangen plan (max 2 uur oud),
//                     daarna AUTO (nul op de meter) en een melding.
//
// HomeyScript-variabelen
//   laadplan          het plan, zelfde vorm als voorheen (de Klimaat-Regelaar leest dit)
//   laadplan_actie    laatste opdracht per accu
//   laadplan_fout     laatste fout of waarschuwing (ook gemeld op de tijdlijn)
//   uitvoerder_cache  laatste antwoord van de container, voor de terugval
// =====================================================================

// ---------- instellingen ----------
const CONTAINER_URL = '';            // bv. 'http://192.168.1.20:8095'; leeg = altijd terugval (AUTO)
const CONTAINER_TOKEN = '';          // gelijk aan DASHBOARD_TOKEN in .env van de container
const TIMEOUT_MS = 8000;
const CACHE_MAX_MIN = 120;           // zo lang mag het laatst ontvangen plan gebruikt worden

const VENUS1 = 'b403bed7-4a9a-4c3b-9b27-2d405bf13cb5';      // voedt de koelkast via de noodstroomuitgang
const VENUS2 = 'd999a3c8-455a-4b03-a2a4-0af46947ec55';
const P1 = '3c27a341-73ab-4ec3-bc03-31a93fb8a4d6';
const PV_GARAGE = '5d016ed3-b985-47ed-8f59-cd1e4c06365b';   // measure_power in W
const PV_HUIS = '05660e12-019f-46ad-b8f8-e5bb2540d5d6';     // custom number1 in W
const ACCUS = [
  { id: VENUS1, naam: 'Venus1', min: 30 },
  { id: VENUS2, naam: 'Venus2', min: 12 },
];

// veiligheid (geldt altijd, ook als de container iets anders zegt)
const P_MAX_W = 2500;
const LAAD_TEKEN = -1;               // negatief vermogen in de passieve stand = laden (getest 8 dec 2026)
const OPDRACHT_SECONDEN = 960;       // passieve opdracht geldt 16 minuten
const FASE_MAX_A = 25 * 0.9;         // hoofdzekering 3x25 A met 10% marge
const MIN_LAAD_W = 300;
const KOUD_STOP = 1;                 // graden C accutemperatuur
const STIL_ALARM_S = 900;
const ACTIES = ['AUTO', 'VASTHOUDEN', 'LADEN', 'VERKOPEN'];

// ---------- hulpfuncties ----------
const KW = 15 * 60000;
const nu = new Date();
const kwartier = new Date(Math.floor(nu.getTime() / KW) * KW).toISOString().slice(0, 16);
const r = (x, n) => { const f = Math.pow(10, n); return Math.round(x * f) / f; };
const caps = async id => { try { return (await Homey.devices.getDevice({ id })).capabilitiesObj || {}; } catch (e) { return {}; } };
const val = (c, k) => (c[k] && c[k].value != null) ? c[k].value : null;
const opdracht = async (id, naam, args) => {
  const o = { uri: 'homey:device:' + id, id: 'homey:device:' + id + ':' + naam, args: args || {} };
  try { return await Homey.flow.runFlowCardAction(o); }
  catch (e) { await wait(2000); return await Homey.flow.runFlowCardAction(o); }
};
const meld = tekst => {
  global.set('laadplan_fout', new Date().toISOString() + ' ' + tekst);
  let gemeld = global.get('laadplan_melding');
  if (!gemeld || typeof gemeld !== 'object') gemeld = {};
  for (const k of Object.keys(gemeld)) if (Date.now() - gemeld[k] > 6 * 3600000) delete gemeld[k];
  if (gemeld[tekst]) return;
  gemeld[tekst] = Date.now();
  global.set('laadplan_melding', gemeld);
  Homey.flow.runFlowCardAction({ uri: 'homey:manager:notifications', id: 'homey:manager:notifications:create_notification', args: { text: 'Accu-Uitvoerder: ' + tekst } })
    .catch(e => console.log('Melding plaatsen mislukt: ' + e.message));
};

// ---------- 1. meten ----------
const [p1, pvG, pvH] = await Promise.all([P1, PV_GARAGE, PV_HUIS].map(caps));
for (const a of ACCUS) a.caps = await caps(a.id);
const meting = {
  net_w: val(p1, 'measure_power'),
  pv_w: (val(pvG, 'measure_power') || 0) + (val(pvH, 'measure_devicecapabilities_number-custom_12.number1') || 0),
  afn: val(p1, 'meter_power.consumed'), ter: val(p1, 'meter_power.returned'),
  fasen_a: ['l1', 'l2', 'l3'].map(f => val(p1, 'measure_current.' + f)),
  accus: ACCUS.map(a => ({
    id: a.id, naam: a.naam, min: a.min,
    soc: val(a.caps, 'measure_battery'), w: val(a.caps, 'measure_power_ongrid'), noodstroom_w: val(a.caps, 'measure_power_offgrid'),
    temp: val(a.caps, 'measure_temperature'), stil_s: val(a.caps, 'last_message_received'),
    in_kwh: val(a.caps, 'meter_power.imported'), uit_kwh: val(a.caps, 'meter_power.exported'),
  })),
};
let vorige = global.get('laadplan_actie');
if (!vorige || typeof vorige !== 'object') vorige = {};

// ---------- 2. vragen ----------
let antwoord = null, bron = 'container';
if (CONTAINER_URL) {
  try {
    const verzoek = { v: 2, t: nu.toISOString(), kwartier, meting, laatste_opdracht: vorige };
    if (nu.getMinutes() < 15) verzoek.historie = { accu_log: global.get('accu_log') || [] };   // eens per uur, voor het verbruikspatroon
    const res = await Promise.race([
      fetch(CONTAINER_URL.replace(/\/$/, '') + '/api/stap', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + CONTAINER_TOKEN }, body: JSON.stringify(verzoek) }),
      wait(TIMEOUT_MS).then(() => { throw new Error('geen antwoord binnen ' + TIMEOUT_MS / 1000 + ' s'); }),
    ]);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    antwoord = await res.json();
    if (!antwoord || antwoord.v !== 2 || !Array.isArray(antwoord.opdrachten)) throw new Error('onverwacht antwoord');
    global.set('uitvoerder_cache', { t: nu.getTime(), antwoord });
  } catch (e) {
    console.log('Container niet gebruikt: ' + e.message);
    antwoord = null;
  }
}

// terugval: het laatst ontvangen plan voor dit kwartier, anders AUTO
if (!antwoord) {
  const cache = global.get('uitvoerder_cache');
  const regel = cache && cache.antwoord && Array.isArray(cache.antwoord.plan) ? cache.antwoord.plan.find(x => x[0] === kwartier) : null;
  if (cache && regel && nu.getTime() - cache.t < CACHE_MAX_MIN * 60000) {
    bron = 'bewaard plan van ' + new Date(cache.t).toISOString().slice(11, 16) + ' UTC';
    // regel[7] = actie per accu (als de container die meegeeft), anders de gezamenlijke actie
    const perAccu = regel[7] && typeof regel[7] === 'object' ? regel[7] : {};
    antwoord = { opdrachten: ACCUS.map(a => ({ id: a.id, actie: perAccu[a.id] || regel[1], vermogen_w: P_MAX_W, reden: 'bewaard plan' })), plan: cache.antwoord.plan, gemaakt: cache.antwoord.gemaakt };
  } else {
    bron = 'terugval AUTO';
    antwoord = { opdrachten: ACCUS.map(a => ({ id: a.id, actie: 'AUTO', vermogen_w: 0, reden: 'geen plan' })), plan: null };
  }
  if (CONTAINER_URL) meld('container niet bereikbaar, ' + (bron === 'terugval AUTO' ? "accu's op AUTO" : 'verder met het bewaarde plan'));
}

// ---------- 3. controleren en 4. uitvoeren ----------
const iMax = Math.max(...meting.fasen_a.map(x => Math.abs(x || 0)));
const gedaan = [];
await Promise.all(ACCUS.map(async a => {
  try {
    const o = antwoord.opdrachten.find(x => x && x.id === a.id) || { actie: 'AUTO', vermogen_w: 0 };
    let act = ACTIES.includes(o.actie) ? o.actie : 'AUTO';
    let pLaad = Math.max(0, Math.min(P_MAX_W, Number(o.vermogen_w) || P_MAX_W));
    let noot = '';
    const soc = val(a.caps, 'measure_battery'), temp = val(a.caps, 'measure_temperature'), stil = val(a.caps, 'last_message_received');
    const ongrid = val(a.caps, 'measure_power_ongrid') || 0;

    if (stil != null && stil > STIL_ALARM_S) meld(a.naam + ' stuurt geen data meer, controleer wifi en de Marstek-app in Homey');
    // reserve: niet ontladen onder de eigen ondergrens (Venus1 voedt de koelkast)
    if (soc != null && soc <= a.min && (act === 'VERKOPEN' || (act === 'AUTO' && (meting.net_w || 0) > 0))) { act = 'VASTHOUDEN'; noot = ' (reserve ' + a.min + '%)'; }
    if (act === 'LADEN') {
      const ruimte = Math.floor(((FASE_MAX_A - iMax) * 230 + Math.max(0, ongrid)) / 50) * 50;
      pLaad = Math.min(pLaad, ruimte);
      if (temp != null && temp < KOUD_STOP) { act = 'VASTHOUDEN'; noot = ' (te koud: ' + temp + ' C)'; }
      else if (pLaad < MIN_LAAD_W) { act = 'VASTHOUDEN'; noot = ' (geen ruimte op de zekering, ' + r(iMax, 1) + ' A)'; }
      else if (pLaad < P_MAX_W) noot = ' ' + pLaad + ' W';
    }

    if (act === 'LADEN') await opdracht(a.id, 'marstek_passive_mode', { power: LAAD_TEKEN * pLaad, seconds: OPDRACHT_SECONDEN });
    else if (act === 'VERKOPEN') await opdracht(a.id, 'marstek_passive_mode', { power: -LAAD_TEKEN * Math.max(MIN_LAAD_W, Math.min(P_MAX_W, Number(o.vermogen_w) || P_MAX_W)), seconds: OPDRACHT_SECONDEN });
    else if (act === 'VASTHOUDEN') await opdracht(a.id, 'marstek_passive_mode', { power: 0, seconds: OPDRACHT_SECONDEN });
    else if (vorige[a.id] !== 'AUTO' || nu.getMinutes() < 15) await opdracht(a.id, 'marstek_auto_mode', {});   // AUTO elk uur herhalen

    vorige[a.id] = act;
    gedaan.push(a.naam + ' ' + act + noot);
  } catch (e) {
    gedaan.push(a.naam + ' MISLUKT');
    meld(a.naam + ' aansturen mislukt: ' + e.message);
  }
}));
global.set('laadplan_actie', vorige);

// plan bewaren in de oude vorm, zodat de Klimaat-Regelaar het blijft lezen
if (Array.isArray(antwoord.plan)) {
  global.set('laadplan', { gemaakt: antwoord.gemaakt || nu.toISOString(), live: true, actie: (antwoord.plan.find(x => x[0] === kwartier) || [])[1] || null, regels: antwoord.plan, bron });
}

const samenvatting = 'Uitvoerder ' + kwartier + ' UTC | ' + bron + ' | ' + gedaan.join(', ');
console.log(samenvatting);
return samenvatting;
