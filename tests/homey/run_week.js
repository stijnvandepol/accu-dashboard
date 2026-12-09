// Runs the reference weekly review (homey/referentie/Laadplanner-Week.js) on canned input, so the Python
// port can be compared with it. Input on stdin: { nu, globals, weer, claude }. `weer` is the Open-Meteo
// answer; `claude` is the text Claude would answer (null = no key). Output: the Homey variables afterwards.
'use strict';
const fs = require('fs');
const path = require('path');

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const code = fs.readFileSync(path.join(__dirname, '..', '..', 'homey', 'referentie', 'Laadplanner-Week.js'), 'utf8');
const nowMs = Date.parse(input.nu);
const RealDate = Date;
class FixedDate extends RealDate {
  constructor(...a) { super(...(a.length ? a : [nowMs])); }
  static now() { return nowMs; }
}
globalThis.Date = FixedDate;

const store = { ...input.globals };
if (input.claude != null) store.claude_api_key = 'test';
const fetch = async url => {
  if (url.includes('open-meteo')) {
    if (!input.weer) throw new Error('niet bereikbaar');
    return { ok: true, json: async () => input.weer };
  }
  if (url.includes('anthropic')) return { ok: true, json: async () => ({ content: [{ type: 'text', text: input.claude }] }) };
  throw new Error('onverwachte url ' + url);
};
const Homey = { flow: { runFlowCardAction: async () => {} } };
const global = { get: k => store[k], set: (k, v) => { store[k] = v; } };
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction('Homey', 'global', 'fetch', 'console', code)(Homey, global, fetch, { log() {} })
  .then(summary => { process.stdout.write(JSON.stringify({ globals: store, summary })); })
  .catch(e => { console.error(e); process.exit(1); });
