// Runs homey/Accu-Uitvoerder.js outside Homey: fake devices, variables, flow cards and clock.
const fs = require('fs');
const path = require('path');

const SCRIPT = fs.readFileSync(path.join(__dirname, '../../homey/Accu-Uitvoerder.js'), 'utf8');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

// devices: { id: { capability: value } }; failing: device ids whose flow cards throw; returns { summary, cards, store, request }
async function runLink({ url = 'http://container', devices, store = {}, fetch, nowMs = Date.now(), live = true, failing = [], args = [] }) {
  const code = SCRIPT.replace("const CONTAINER_URL = '';", `const CONTAINER_URL = '${url}';`)
    .replace("const CONTAINER_TOKEN = '';", "const CONTAINER_TOKEN = 'test';")
    .replace('const LIVE = false;', `const LIVE = ${live};`);
  class FakeDate extends Date {
    constructor(...args) { if (args.length) super(...args); else super(nowMs); }
    static now() { return nowMs; }
  }
  const cards = [];
  const asCaps = o => Object.fromEntries(Object.entries(o || {}).map(([k, v]) => [k, { value: v }]));
  const Homey = {
    devices: { getDevice: async ({ id }) => ({ capabilitiesObj: asCaps(devices[id]) }) },
    flow: { runFlowCardAction: async a => { if (failing.some(id => a.id.includes(id))) throw new Error('apparaat reageert niet'); cards.push({ id: a.id.replace('homey:device:', ''), args: a.args }); } },
  };
  const global = { get: k => store[k], set: (k, v) => { store[k] = v; } };
  let request = null;
  const spy = async (u, options) => { request = { url: u, body: JSON.parse(options.body), headers: options.headers }; return fetch(u, options); };
  // short waits (retries) pass at once; the long one is the request timeout and must not win the race
  const wait = ms => (ms >= 5000 ? new Promise(resolve => { const t = setTimeout(resolve, ms); t.unref(); }) : Promise.resolve());
  const fn = new AsyncFunction('Homey', 'global', 'fetch', 'console', 'wait', 'Date', 'args', code);
  const summary = await fn(Homey, global, spy, { log: m => { if (process.env.DEBUG) console.log('   log: ' + m); } }, wait, FakeDate, args);
  return { summary, cards, store, request };
}

module.exports = { runLink };
