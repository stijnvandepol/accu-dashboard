/* Start tab: the guided setup. Four steps, each with a tick when it is done. Loaded by i18n.js before app.js. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const { t } = window.I18N;
  const el = (soort, eigenschappen, ...kinderen) => { const e = Object.assign(document.createElement(soort), eigenschappen || {}); e.append(...kinderen); return e; };
  const haal = async pad => { const r = await fetch(pad, { cache: 'no-store' }); if (!r.ok) throw Object.assign(new Error('HTTP ' + r.status), { status: r.status }); return r.json(); };
  const post = (pad, body) => fetch(pad, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(body) });

  const kopieer = async (tekst, knop) => {
    try { await navigator.clipboard.writeText(tekst); knop.textContent = t('start.gekopieerd'); }
    catch (e) { knop.textContent = t('start.kopieer_mislukt'); }
    setTimeout(() => { knop.textContent = t('start.kopieer'); }, 2500);
  };

  function stap(nr, klaar, titel, ...inhoud) {
    return el('section', { className: 'kaart start-stap' },
      el('div', { className: 'kaart-kop' }, el('h2', { textContent: nr + '. ' + t(titel) }),
        el('span', { className: 'kaart-sub', textContent: klaar ? '✓ ' + t('start.klaar') : t('start.open') })),
      ...inhoud);
  }
  const tekst = (sleutel, vars) => el('p', { className: 'tekst', textContent: t(sleutel, vars) });

  async function laad() {
    const [sturing, status] = await Promise.all([haal('/api/sturing'), haal('/api/status')]);
    const staat = id => (status.controles.find(c => c.id === id) || {}).staat;
    const kaarten = [];

    // 1. password: without it the dashboard cannot change anything and cannot hand out the script
    kaarten.push(stap(1, sturing.kan_wijzigen, 'start.wachtwoord_kop', sturing.kan_wijzigen ? tekst('start.wachtwoord_ok') : tekst('start.wachtwoord_nodig')));

    // 2. the script
    let koppeling = null;
    if (sturing.kan_wijzigen) { try { koppeling = await haal('/api/v1/koppeling'); } catch (e) { koppeling = null; } }
    const gezien = staat('script') === 'ok';
    const inhoud2 = [];
    if (!koppeling) inhoud2.push(tekst('start.script_na_wachtwoord'));
    else {
      const kopieerKnop = el('button', { type: 'button', className: 'knop', textContent: t('start.kopieer') });
      kopieerKnop.addEventListener('click', async () => {
        try { const r = await fetch('/api/v1/script', { cache: 'no-store' }); await kopieer(await r.text(), kopieerKnop); }
        catch (e) { kopieerKnop.textContent = t('start.kopieer_mislukt'); }
      });
      inhoud2.push(
        el('ol', { className: 'start-lijst' },
          ...['start.script_1', 'start.script_2', 'start.script_3', 'start.script_4'].map(k => el('li', { textContent: t(k) }))),
        el('p', { className: 'knoppen' }, kopieerKnop,
          el('a', { className: 'knop', href: '/api/v1/script', download: 'Accu-Uitvoerder.js', textContent: t('start.download') })),
        el('p', { className: 'kaart-sub', textContent: t('start.adres', { url: koppeling.url || t('start.adres_onbekend') }) }),
        tekst(gezien ? 'start.script_gezien' : 'start.script_niet_gezien'));
    }
    kaarten.push(stap(2, gezien, 'start.script_kop', ...inhoud2));

    // 3. the profile
    kaarten.push(stap(3, staat('profiel') === 'ok', 'start.profiel_kop', tekst('start.profiel_tekst'),
      el('p', { className: 'knoppen' }, el('a', { className: 'knop knop-hoofd', href: '#instellingen', textContent: t('start.naar_instellingen') }))));

    // 4. trial or live
    const live = sturing.sturen !== false;
    const kiesLive = el('button', { type: 'button', className: 'knop' + (live ? ' knop-hoofd' : ''), textContent: t('start.zet_live'), disabled: live || !sturing.kan_wijzigen });
    const kiesProef = el('button', { type: 'button', className: 'knop' + (live ? '' : ' knop-hoofd'), textContent: t('start.zet_proef'), disabled: !live || !sturing.kan_wijzigen });
    const zet = async waarde => { const r = await post('/api/sturing', { sturen: waarde }); if (r.ok) laad(); };
    kiesLive.addEventListener('click', () => zet(true));
    kiesProef.addEventListener('click', () => zet(false));
    kaarten.push(stap(4, live && gezien, 'start.sturen_kop', tekst('start.sturen_tekst'),
      tekst(live ? 'start.sturen_live' : 'start.sturen_proef'),
      el('p', { className: 'knoppen' }, kiesProef, kiesLive),
      el('p', { className: 'kaart-sub', textContent: t('start.sturen_noot') })));

    $('start-stappen').replaceChildren(...kaarten);
    $('start-sub').textContent = t('start.sub');
  }
  window.Start = { laad };
})();
