// Maakt vaste testgevallen uit de huidige JavaScript-planner (Laadplanner.js):
// alle invoer (tijdstip, Homey-variabelen, apparaatwaarden, antwoorden van de prijs- en weer-API's)
// en de uitkomst (plan per kwartier, opdrachten aan de accu's, verslag).
// Een Python-versie van de planner moet op dezelfde invoer hetzelfde besluiten.
'use strict';
const fs = require('fs');
const path = require('path');
const BRON = process.argv[2];
const UIT = process.argv[3];
// INGEST_UIT=<map>: vang ook het pakket op dat de planner naar het dashboard stuurt (voor de schaduwmodus)
const INGEST_UIT = process.env.INGEST_UIT;
const code = fs.readFileSync(BRON, 'utf8').replace(/const DASHBOARD_URL = '[^']*';/,
  INGEST_UIT ? "const DASHBOARD_URL = 'http://vang/api/ingest';" : "const DASHBOARD_URL = '';");

const V1 = 'homey-id-venus1', V2 = 'homey-id-venus2';
const P1 = 'homey-id-p1', PVG = 'homey-id-pv-garage', PVH = 'homey-id-pv-huis';

// prijscurve in de vorm van een Nederlandse winterdag (marktprijs excl. btw, EUR/kWh)
function frankDag(dag, schaal, piek) {
  const out = [], base = new Date(dag + 'T00:00:00+01:00').getTime();
  for (let q = 0; q < 96; q++) {
    const h = q / 4;
    let m = 0.085 + 0.025 * Math.sin((h - 9) / 24 * 2 * Math.PI);
    if (h >= 7 && h < 9) m += 0.04;
    if (h >= 16.5 && h < 20) m += piek;
    if (h >= 1 && h < 5) m -= 0.03;
    m = Math.round(m * schaal * 100000) / 100000;
    out.push({ from: new Date(base + q * 900000).toISOString(), till: new Date(base + (q + 1) * 900000).toISOString(),
      marketPrice: m, marketPriceTax: Math.round(m * 0.21 * 100000) / 100000, sourcingMarkupPrice: 0.01815, energyTaxPrice: 0.11085 });
  }
  return out;
}
function accuLog(nuMs, rijen) {
  const log = []; let afn = 4200, ter = 3900, i1 = 25, x1 = 20, i2 = 29, x2 = 24, s1 = 40, s2 = 30;
  for (let k = rijen; k > 0; k--) {
    const t = new Date(Math.floor(nuMs / 900000) * 900000 - k * 900000);
    const h = (t.getUTCHours() + 1) % 24;
    const last = (h >= 17 && h < 22 ? 2.4 : h >= 7 && h < 9 ? 2.0 : h >= 9 && h < 17 ? 1.3 : 0.7) * 0.25;
    afn += last;
    log.push([t.toISOString().slice(0, 16), 0.3, Math.round(last * 4000), +afn.toFixed(3), +ter.toFixed(3), s1, 0, +i1.toFixed(3), +x1.toFixed(3), s2, 0, +i2.toFixed(3), +x2.toFixed(3)]);
    if (h === 3) { i1 += 0.6; i2 += 0.6; s1 = Math.min(100, s1 + 11); s2 = Math.min(100, s2 + 11); }
    if (h === 19) { x1 += 0.55; x2 += 0.55; s1 = Math.max(30, s1 - 11); s2 = Math.max(12, s2 - 11); }
  }
  return log;
}

const SCENARIOS = [
  { naam: 'winter_vlak_ochtend', nu: '2026-12-09T08:20:00Z', soc: [27, 12], schaal: 1.0, piek: 0.03, vsp: 0.09, temp: 3.5, p1: 900, i: [1.2, 3.1, 2.4], pv: [0, 120] },
  { naam: 'winter_avondpiek_middag', nu: '2026-12-09T13:40:00Z', soc: [45, 40], schaal: 1.0, piek: 0.14, vsp: 0.10, temp: 4.0, p1: 1200, i: [2, 4, 3], pv: [300, 400] },
  { naam: 'nacht_goedkoop_laden', nu: '2026-12-10T00:05:00Z', soc: [31, 13], schaal: 0.8, piek: 0.16, vsp: 0.08, temp: 3.0, p1: 600, i: [1, 2, 1.5], pv: [0, 0] },
  { naam: 'zekering_krap', nu: '2026-12-10T01:50:00Z', soc: [31, 13], schaal: 0.8, piek: 0.16, vsp: 0.08, temp: 3.0, p1: 4200, i: [19.5, 3, 2], pv: [0, 0] },
  { naam: 'te_koud', nu: '2026-12-10T01:50:00Z', soc: [31, 13], schaal: 0.8, piek: 0.16, vsp: 0.08, temp: 0.4, p1: 600, i: [1, 2, 1.5], pv: [0, 0] },
  { naam: 'accus_vol_avond', nu: '2026-12-09T16:35:00Z', soc: [98, 97], schaal: 1.0, piek: 0.14, vsp: 0.10, temp: 4.0, p1: 2300, i: [5, 4, 3], pv: [0, 0] },
  { naam: 'kleine_vraag_een_accu', nu: '2026-12-09T22:10:00Z', soc: [80, 70], schaal: 1.0, piek: 0.03, vsp: 0.09, temp: 3.5, p1: 350, i: [1, 1, 1], pv: [0, 0] },
  { naam: 'geen_prijsvoorspelling', nu: '2026-12-09T13:40:00Z', soc: [45, 40], schaal: 1.0, piek: 0.14, vsp: null, temp: 4.0, p1: 1200, i: [2, 4, 3], pv: [300, 400] },
  { naam: 'donker_onzin_opwek', nu: '2026-12-09T19:00:00Z', soc: [60, 55], schaal: 1.0, piek: 0.14, vsp: 0.10, temp: 4.0, p1: 2100, i: [4, 3, 3], pv: [0, 3000] },
  { naam: 'config_bijgesteld', nu: '2026-12-09T13:40:00Z', soc: [45, 40], schaal: 1.0, piek: 0.14, vsp: 0.10, temp: 4.0, p1: 1200, i: [2, 4, 3], pv: [300, 400],
    config: { MIN_MARGE: 0.03, SLIJTAGE: 0.03, VERBRUIK_FACTOR: 1.15, PV_SCHAAL: 0.8, dagFactor: { '2026-12-09': 1.2 } } },
];

async function draai(sc) {
  const nuMs = Date.parse(sc.nu);
  const EchteDate = Date;
  class VasteDate extends EchteDate {
    constructor(...a) { super(...(a.length ? a : [nuMs])); }
    static now() { return nuMs; }
  }
  globalThis.Date = VasteDate;

  const store = {
    accu_log: accuLog(nuMs, 960),
    lp_config: sc.config || {},
    laadplan_actie: { [V1]: 'VASTHOUDEN', [V2]: 'VASTHOUDEN' },
  };
  const beginGlobals = JSON.parse(JSON.stringify(store));
  const caps = (o) => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, { value: v }]));
  const apparaten = {
    [V1]: caps({ measure_battery: sc.soc[0], measure_power_ongrid: 0, measure_power_offgrid: -48, measure_temperature: sc.temp, last_message_received: 20, 'meter_power.imported': 30.1, 'meter_power.exported': 25.2 }),
    [V2]: caps({ measure_battery: sc.soc[1], measure_power_ongrid: 0, measure_power_offgrid: 0, measure_temperature: sc.temp + 0.3, last_message_received: 25, 'meter_power.imported': 35.4, 'meter_power.exported': 28.9 }),
    [P1]: caps({ measure_power: sc.p1, 'meter_power.consumed': 21400.5, 'meter_power.returned': 18320.2, 'measure_current.l1': sc.i[0], 'measure_current.l2': sc.i[1], 'measure_current.l3': sc.i[2] }),
    [PVG]: caps({ measure_power: sc.pv[0] }),
    [PVH]: caps({ 'measure_devicecapabilities_number-custom_12.number1': sc.pv[1] }),
  };
  const antwoorden = {};
  const fetch = async (url, opt) => {
    let body;
    if (INGEST_UIT && url.includes('/api/ingest')) {
      fs.mkdirSync(INGEST_UIT, { recursive: true });
      fs.writeFileSync(path.join(INGEST_UIT, sc.naam + '.json'), opt.body);
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    if (url.includes('frankenergie')) {
      const dag = JSON.parse(opt.body).query.match(/date: "([^"]+)"/)[1];
      body = { data: { marketPrices: { electricityPrices: frankDag(dag, sc.schaal, sc.piek) } } };
      antwoorden['frank:' + dag] = body;
    } else if (url.includes('epexpredictor')) {
      if (sc.vsp == null) { antwoorden.epexpredictor = 'FOUT'; throw new Error('niet bereikbaar'); }
      const pr = [], s0 = Math.floor(nuMs / 900000) * 900000;
      for (let k = 0; k < 480; k++) { const tt = s0 + k * 900000, h = new EchteDate(tt).getUTCHours(); pr.push({ startsAt: new EchteDate(tt).toISOString().replace('.000Z', 'Z'), total: Math.round((sc.vsp + 0.03 * Math.sin((h - 14) / 24 * 2 * Math.PI) + (h >= 16 && h < 19 ? 0.05 : 0)) * 10000) / 10000 }); }
      body = { prices: pr, knownUntil: 'x' };
      antwoorden.epexpredictor = body;
    } else if (url.includes('open-meteo')) {
      const time = [], g = [], s = Math.floor(nuMs / 3600000) * 3600000 - 5 * 86400000;
      for (let k = 0; k < 10 * 24; k++) { const t = new EchteDate(s + k * 3600000), h = t.getUTCHours(); time.push(t.toISOString().slice(0, 16)); g.push(h >= 8 && h <= 15 ? Math.round(180 * Math.sin((h - 7.5) / 8.5 * Math.PI) * (0.5 + 0.5 * ((k / 24 | 0) % 2))) : 0); }
      body = { hourly: { time, global_tilted_irradiance: g } };
      antwoorden['open-meteo'] = body;
    } else throw new Error('onverwachte url ' + url);
    return { ok: true, status: 200, json: async () => body };
  };
  const kaarten = [], log = [];
  const Homey = {
    devices: { getDevice: async ({ id }) => ({ capabilitiesObj: apparaten[id] || {} }) },
    flow: { runFlowCardAction: async a => { kaarten.push({ id: a.id.replace('homey:device:', ''), args: a.args }); } },
  };
  const global = { get: k => store[k], set: (k, v) => { store[k] = v; } };
  const console_ = { log: (...a) => log.push(a.join(' ')) };
  const fn = new (Object.getPrototypeOf(async function () {}).constructor)('Homey', 'global', 'fetch', 'console', 'wait', code);
  let resultaat;
  try { resultaat = await fn(Homey, global, fetch, console_, () => Promise.resolve()); }
  finally { globalThis.Date = EchteDate; }
  const plan = store.laadplan;
  return {
    naam: sc.naam,
    beschrijving: 'Gegenereerd uit Laadplanner.js (JavaScript) met vaste invoer. Tijden in UTC.',
    invoer: {
      nu: sc.nu,
      globals: beginGlobals,
      apparaten: Object.fromEntries(Object.entries(apparaten).map(([k, v]) => [k, Object.fromEntries(Object.entries(v).map(([c, w]) => [c, w.value]))])),
      api: antwoorden,
    },
    uitvoer: {
      // regels: [tijd UTC, actie, accu W (+ = laden), accu % aan het begin van het kwartier, koopprijs EUR/kWh, netto vraag W, 1 = voorspelde prijs]
      plan: { actie: plan.actie, eta: plan.eta, pvFactor: plan.pvFactor, regels: plan.regels },
      opdrachten: kaarten,
      laadplan_actie: store.laadplan_actie,
      verslag: log,
      resultaat,
    },
  };
}

(async () => {
  fs.mkdirSync(UIT, { recursive: true });
  for (const sc of SCENARIOS) {
    const f = await draai(sc);
    fs.writeFileSync(path.join(UIT, sc.naam + '.json'), JSON.stringify(f));
    const acties = {};
    for (const r of f.uitvoer.plan.regels) acties[r[1]] = (acties[r[1]] || 0) + 1;
    console.log(sc.naam.padEnd(26), 'nu:', f.uitvoer.plan.actie.padEnd(10), 'opdrachten:', f.uitvoer.opdrachten.filter(k => /marstek/.test(k.id)).map(k => k.id.split(':')[1].replace('marstek_', '') + (k.args.power != null ? ' ' + k.args.power : '')).join(', ').padEnd(40), JSON.stringify(acties));
  }
})().catch(e => { console.error(e); process.exit(1); });
