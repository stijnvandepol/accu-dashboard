// Test van Accu-Uitvoerder.js met een nagebootste Homey en container.
const fs = require('fs');
const code0 = fs.readFileSync(require('path').join(__dirname, '../../homey/Accu-Uitvoerder.js'), 'utf8');
const V1 = 'b403bed7-4a9a-4c3b-9b27-2d405bf13cb5', V2 = 'd999a3c8-455a-4b03-a2a4-0af46947ec55';
async function run(naam, { url = 'http://c', antwoord, faalt, cache, soc = [50, 50], temp = 4, i = [1, 1, 1], net = 800 }) {
  const code = code0.replace("const CONTAINER_URL = '';", `const CONTAINER_URL = '${url}';`);
  const store = cache ? { uitvoerder_cache: cache } : {};
  const caps = o => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, { value: v }]));
  const dev = {
    [V1]: caps({ measure_battery: soc[0], measure_temperature: temp, measure_power_ongrid: 0, last_message_received: 10 }),
    [V2]: caps({ measure_battery: soc[1], measure_temperature: temp, measure_power_ongrid: 0, last_message_received: 10 }),
    '3c27a341-73ab-4ec3-bc03-31a93fb8a4d6': caps({ measure_power: net, 'measure_current.l1': i[0], 'measure_current.l2': i[1], 'measure_current.l3': i[2] }),
  };
  const kaarten = [];
  const Homey = { devices: { getDevice: async ({ id }) => ({ capabilitiesObj: dev[id] || {} }) }, flow: { runFlowCardAction: async a => { kaarten.push(a.id.split(':').pop() + (a.args.power != null ? ' ' + a.args.power : a.args.text ? ' "' + a.args.text + '"' : '')); } } };
  let verzoek = null;
  const fetch = async (u, opt) => { verzoek = JSON.parse(opt.body); if (faalt) throw new Error('ECONNREFUSED'); return { ok: true, status: 200, json: async () => antwoord }; };
  const global = { get: k => store[k], set: (k, v) => { store[k] = v; } };
  const fn = new (Object.getPrototypeOf(async function () {}).constructor)('Homey', 'global', 'fetch', 'console', 'wait', code);
  const res = await fn(Homey, global, fetch, { log: () => {} }, () => Promise.resolve());
  console.log('== ' + naam + '\n   ' + res + '\n   kaarten: ' + kaarten.join(' | ') + (verzoek ? '\n   verzoek: ' + Object.keys(verzoek).join(',') + ' accus=' + verzoek.meting.accus.length : '') + (store.laadplan ? '\n   laadplan.regels: ' + (store.laadplan.regels || []).length : ''));
  return store;
}
(async () => {
  const kw = new Date(Math.floor(Date.now() / 900000) * 900000).toISOString().slice(0, 16);
  const plan = [[kw, 'LADEN', 2500, 40, 0.28, 600, 0, { [V1]: 'LADEN', [V2]: 'AUTO' }]];
  const ok = { v: 2, gemaakt: new Date().toISOString(), opdrachten: [{ id: V1, actie: 'LADEN', vermogen_w: 2500 }, { id: V2, actie: 'AUTO', vermogen_w: 0 }], plan };
  const s = await run('normaal', { antwoord: ok });
  await run('zekering krap', { antwoord: ok, i: [20, 1, 1] });
  await run('te koud', { antwoord: ok, temp: 0.5 });
  await run('Venus1 op reserve, container zegt AUTO', { antwoord: { ...ok, opdrachten: [{ id: V1, actie: 'AUTO' }, { id: V2, actie: 'AUTO' }] }, soc: [30, 50] });
  await run('onzin-actie en te hoog vermogen', { antwoord: { ...ok, opdrachten: [{ id: V1, actie: 'BOEM', vermogen_w: 99999 }, { id: V2, actie: 'LADEN', vermogen_w: 99999 }] } });
  await run('container weg, cache vers', { faalt: true, cache: s.uitvoerder_cache });
  await run('container weg, cache oud', { faalt: true, cache: { ...s.uitvoerder_cache, t: Date.now() - 3 * 3600000 } });
  await run('geen container ingesteld', { url: '' });
  await run('ongeldig antwoord', { antwoord: { hallo: 1 } });
})();
