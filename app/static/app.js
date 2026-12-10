/* Accu-dashboard: haalt de gegevens op bij de server en vult de vier weergaven. */
(function () {
  'use strict';
  const G = window.Grafiek;
  const $ = id => document.getElementById(id);
  const KW = 900000;
  const nl = (v, d) => Number(v).toLocaleString('nl-NL', { minimumFractionDigits: d, maximumFractionDigits: d });
  const ct = v => v == null ? '-' : nl(v * 100, 1) + ' ct';
  const eur = v => v == null ? '-' : '€ ' + nl(v, 2);
  const kwh = (v, d = 1) => v == null ? '-' : nl(v, d) + ' kWh';
  const kw = v => v == null ? '-' : nl(v, 2) + ' kW';
  const watt = v => v == null ? '-' : nl(Math.round(v), 0) + ' W';
  const pct = v => v == null ? '-' : nl(v, 0) + '%';
  const tijdVan = s => Date.parse(s + (s.length === 16 ? ':00Z' : ''));
  const fTijd = new Intl.DateTimeFormat('nl-NL', { timeZone: 'Europe/Amsterdam', hour: '2-digit', minute: '2-digit' });
  const fDatumLang = new Intl.DateTimeFormat('nl-NL', { timeZone: 'Europe/Amsterdam', weekday: 'long', day: 'numeric', month: 'long' });
  const vandaagLokaal = () => new Date().toLocaleDateString('sv-SE', { timeZone: 'Europe/Amsterdam' });

  const ACTIES = {
    kleuren: { LADEN: 'var(--s1)', AUTO: 'var(--s2)', VASTHOUDEN: 'var(--neutraal)', VERKOPEN: 'var(--s3)' },
    labels: { LADEN: 'laden van het net', AUTO: 'huis voeden / zon opslaan', VASTHOUDEN: 'vasthouden', VERKOPEN: 'verkopen' },
  };
  const bandVoor = waarden => {
    const aanwezig = new Set(waarden.filter(Boolean));
    const kleuren = {}, labels = {};
    for (const k of Object.keys(ACTIES.kleuren)) if (aanwezig.has(k)) { kleuren[k] = ACTIES.kleuren[k]; labels[k] = ACTIES.labels[k]; }
    return { waarden, kleuren, labels };
  };

  async function haal(pad) {
    const r = await fetch(pad, { cache: 'no-store' });
    if (!r.ok) throw new Error('server gaf ' + r.status);
    return r.json();
  }

  // ---------- tegels ----------
  function tegels(houder, lijst) {
    houder.replaceChildren();
    for (const t of lijst) {
      const d = document.createElement('div');
      d.className = 'tegel';
      const l = document.createElement('div'); l.className = 'tegel-label';
      if (t.kleur) { const s = document.createElement('span'); s.className = 'sleutel'; s.style.background = t.kleur; l.appendChild(s); }
      l.appendChild(document.createTextNode(t.label));
      const w = document.createElement('div'); w.className = 'tegel-waarde'; w.textContent = t.waarde;
      d.append(l, w);
      if (t.delta) { const x = document.createElement('div'); x.className = 'tegel-delta ' + (t.richting || ''); x.textContent = t.delta; d.appendChild(x); }
      houder.appendChild(d);
    }
  }

  // ---------- status en meldingen ----------
  function zetStatus(nu) {
    const s = $('status');
    s.replaceChildren();
    const punt = document.createElement('span'); punt.className = 'punt';
    const laatst = nu.laatste_ontvangst ? Date.parse(nu.laatste_ontvangst) : null;
    const oud = !laatst || Date.now() - laatst > 40 * 60000;
    punt.style.background = oud ? 'var(--waarschuwing)' : 'var(--goed)';
    s.appendChild(punt);
    s.appendChild(document.createTextNode(laatst
      ? 'bijgewerkt ' + fTijd.format(new Date(laatst)) + (nu.status && nu.status.live === false ? ' · proefstand' : ' · live')
      : 'nog geen gegevens van Homey'));

    const m = $('melding');
    m.replaceChildren();
    const regels = [];
    if (oud) regels.push(['!', 'var(--waarschuwing)', laatst
      ? 'Al ' + Math.round((Date.now() - laatst) / 60000) + ' minuten geen gegevens van Homey. Controleer of de Laadplanner draait en DASHBOARD_URL klopt.'
      : 'Nog niets ontvangen. Vul DASHBOARD_URL in de Laadplanner in en wacht op het volgende kwartier.']);
    if (nu.fout && typeof nu.fout === 'string') {
      const t = Date.parse(nu.fout.slice(0, 24));
      if (!isNaN(t) && Date.now() - t < 6 * 3600000) regels.push(['!', 'var(--kritiek)', 'Laadplanner ' + fTijd.format(new Date(t)) + ': ' + nu.fout.slice(25)]);
    }
    m.hidden = !regels.length;
    for (const [icoon, kleur, tekst] of regels) {
      const rij = document.createElement('div'); rij.style.display = 'flex'; rij.style.gap = '10px';
      const i = document.createElement('span'); i.className = 'icoon'; i.style.background = kleur; i.textContent = icoon;
      const t = document.createElement('span'); t.textContent = tekst;
      rij.append(i, t); m.appendChild(rij);
    }
  }

  // ---------- NU ----------
  async function laadNu() {
    const d = await haal('/api/nu');
    zetStatus(d);
    const st = d.status || {}, plan = d.plan, accus = (st.accus || []).slice().sort((a, b) => String(a.naam).localeCompare(String(b.naam)));
    const capVan = a => (d.capaciteiten && d.capaciteiten[a.naam]) || 5.12;   // capaciteit staat in het profiel

    // hero: beide accu's samen
    const socs = accus.filter(a => a.soc != null);
    if (socs.length) {
      const gem = socs.reduce((x, a) => x + a.soc, 0) / socs.length;
      $('hero-soc').textContent = pct(gem);
      const inhoud = socs.reduce((x, a) => x + a.soc / 100 * capVan(a), 0);
      $('hero-sub').textContent = kwh(inhoud) + ' van ' + kwh(socs.reduce((x, a) => x + capVan(a), 0)) + ' · ' + socs.map(a => a.naam + ' ' + pct(a.soc)).join(' · ');
      const meter = document.createElement('div'); meter.className = 'meter';
      const vul = document.createElement('span'); vul.style.width = Math.max(1, gem) + '%'; vul.style.background = 'var(--s1)';
      meter.appendChild(vul); $('hero-sub').appendChild(meter);
    } else { $('hero-soc').textContent = '-'; $('hero-sub').textContent = 'accuniveau onbekend'; }

    const sv = d.score_vandaag;
    const lijst = accus.map(a => ({
      label: a.naam + ' doet nu',
      waarde: a.opdracht ? ({ LADEN: 'laden', AUTO: 'auto', VASTHOUDEN: 'vasthouden', VERKOPEN: 'verkopen' }[a.opdracht] || a.opdracht) : '-',
      kleur: ACTIES.kleuren[a.opdracht],
      delta: (a.w != null ? (a.w > 20 ? 'laadt ' + watt(a.w) : a.w < -20 ? 'levert ' + watt(-a.w) : 'staat stil') : '') +
        (a.noodstroom_w ? ' · noodstroom ' + watt(Math.abs(a.noodstroom_w)) : ''),
    }));
    lijst.push({ label: 'Prijs nu', waarde: ct(st.prijs), delta: 'per kWh, alles inbegrepen' });
    lijst.push({ label: 'Huis van het net', waarde: watt(st.net_w), delta: st.net_w < 0 ? 'levert terug' : '' });
    lijst.push({ label: 'Zon nu', waarde: watt(st.pv_w) });
    if (sv) lijst.push({ label: 'Kosten vandaag', waarde: eur(sv.k), delta: (sv.kZ - sv.k >= 0 ? 'accu bespaarde ' : 'accu kostte ') + eur(Math.abs(sv.kZ - sv.k)), richting: sv.kZ - sv.k >= 0 ? 'goed' : 'slecht' });
    if (plan && plan.kosten) lijst.push({ label: 'Plan levert op', waarde: eur(plan.kosten.zonder - plan.kosten.plan), delta: 'tot ' + G.fDagUur.format(new Date(tijdVan(plan.slots[plan.slots.length - 1][0]) + KW)) });
    tegels($('tegels-nu'), lijst);

    if (!plan || !plan.slots || !plan.slots.length) {
      for (const id of ['g-plan-prijs', 'g-plan-soc', 'g-plan-energie']) G.lijn($(id), { tijden: [], series: [], leeg: 'Nog geen plan ontvangen' });
      return;
    }
    const S = plan.slots;
    const T = S.map(s => tijdVan(s[0]));
    const vspVanaf = S.findIndex(s => s[7]);
    const scheiding = vspVanaf > 0 ? { t: T[vspVanaf], label: 'voorspelde prijzen' } : null;
    $('plan-sub').textContent = 'gemaakt ' + fTijd.format(new Date(plan.gemaakt)) + ' · ' + Math.round(S.length / 4) + ' uur vooruit';
    G.lijn($('g-plan-prijs'), {
      titel: 'Prijs en plan', tijden: T, groep: 'nu', nu: Date.now(), scheiding,
      series: [{ naam: 'prijs', kleur: 'var(--s1)', waarden: S.map(s => s[4]), trap: true }],
      band: bandVoor(S.map(s => s[1])), fmt: ct, asFmt: v => nl(v * 100, 0) + ' ct', hoogte: 220,
    });

    // gemeten (afgelopen 12 uur) en gepland op een tijdlijn
    const recent = (d.recent || []).filter(r => tijdVan(r.t) < T[0]);
    const TR = recent.map(r => tijdVan(r.t)).concat(T);
    const gemeten = recent.map(r => {
      const w = Object.values(r.accus || {}).map(a => a.soc).filter(v => v != null);
      return w.length ? w.reduce((a, b) => a + b, 0) / w.length : null;
    }).concat(T.map(() => null));
    const gepland = recent.map(() => null).concat(S.map(s => s[3]));
    if (recent.length) gemeten[recent.length] = gepland[recent.length];   // aansluiten
    G.lijn($('g-plan-soc'), {
      titel: 'Accu-inhoud', tijden: TR, groep: 'nu', nu: Date.now(), yMin: 0, yMax: 100,
      series: [
        { naam: 'gemeten', kleur: 'var(--s2)', waarden: gemeten },
        { naam: 'gepland', kleur: 'var(--s1)', waarden: gepland, vlak: true, lijn: true },
      ], fmt: pct, hoogte: 190,
    });
    G.lijn($('g-plan-energie'), {
      titel: 'Verbruik en zon', tijden: T, groep: 'nu', nu: Date.now(),
      series: [
        { naam: 'verbruik', kleur: 'var(--s1)', waarden: S.map(s => s[5] / 1000) },
        { naam: 'zon', kleur: 'var(--s2)', waarden: S.map(s => s[6] / 1000), vlak: true, lijn: true },
      ], fmt: kw, asFmt: v => nl(v, 1), hoogte: 190,
    });
  }

  // ---------- DAG ----------
  let dagGekozen = vandaagLokaal();
  async function laadDag() {
    const d = await haal('/api/dag?d=' + encodeURIComponent(dagGekozen));
    dagGekozen = d.dag;
    $('dag-datum').value = d.dag;
    $('dag-datum').max = vandaagLokaal();
    $('dag-vooruit').disabled = d.dag >= vandaagLokaal();
    $('dag-terug').disabled = !!d.eerste_dag && d.dag <= d.eerste_dag;
    $('dag-bron').textContent = fDatumLang.format(new Date(d.dag + 'T12:00:00Z')) +
      (d.voorspelling_van ? (d.voorspelling_van === d.dag ? ' · voorspelling van begin van de dag' : ' · voorspelling van de dag ervoor') : ' · geen voorspelling bewaard') + (d.leeg ? ' · geen gegevens voor deze dag' : '');

    const T = [];
    for (let t = tijdVan(d.van); t < tijdVan(d.tot); t += KW) T.push(t);
    const iso = t => new Date(t).toISOString().slice(0, 16);
    const M = {}, V = {};
    for (const r of d.metingen) M[r.t] = r;
    for (const r of d.voorspelling) V[r.t] = r;
    const m = (t, k) => M[iso(t)] ? M[iso(t)][k] : null;
    const v = (t, k) => V[iso(t)] ? V[iso(t)][k] : null;

    const verbruikW = T.map(t => m(t, 'verbruik_w'));
    const verbruikV = T.map(t => v(t, 'verbruik_w'));
    const sc = d.score;
    // werkelijk en voorspeld over dezelfde kwartieren; de voorspelling voor de hele dag staat er apart naast
    const vg = d.vergelijking || { verbruik: {}, opwek: {} };
    const deel = x => x.voorspeld == null ? '' : 'voorspeld ' + kwh(x.voorspeld) + ' over dezelfde ' + x.kwartieren + ' kwartieren' +
      (x.afwijking_pct != null ? ' (' + (x.afwijking_pct > 0 ? '+' : '') + nl(x.afwijking_pct, 0) + '%)' : '') +
      (x.voorspeld_dag != null && x.kwartieren < T.length ? ' · hele dag ' + kwh(x.voorspeld_dag) : '');
    const lijst = [
      { label: 'Verbruik', waarde: kwh(vg.verbruik.werkelijk), delta: deel(vg.verbruik) },
      { label: 'Opwek', waarde: kwh(vg.opwek.werkelijk), delta: deel(vg.opwek) },
    ];
    if (sc) {
      lijst.push({ label: 'Kosten', waarde: eur(sc.k), delta: 'zonder accu ' + eur(sc.kZ) });
      lijst.push({ label: 'Accu bespaarde', waarde: eur(sc.kZ - sc.k), richting: sc.kZ - sc.k >= 0 ? 'goed' : 'slecht', delta: sc.kZ - sc.k >= 0 ? '' : 'verlies' });
      lijst.push({ label: 'Gemiddelde prijs', waarde: ct(sc.p) });
      lijst.push({ label: 'Gemeten', waarde: sc.n + ' van ' + T.length, delta: 'kwartieren' });
    }
    tegels($('tegels-dag'), lijst);

    const nu = d.dag === vandaagLokaal() ? Date.now() : null;
    G.lijn($('g-dag-verbruik'), {
      titel: 'Verbruik', tijden: T, groep: 'dag', nu, fmt: kw, asFmt: x => nl(x, 1), hoogte: 210,
      series: [
        { naam: 'werkelijk', kleur: 'var(--s1)', waarden: verbruikW.map(x => x == null ? null : x / 1000) },
        { naam: 'voorspeld', kleur: 'var(--neutraal)', waarden: verbruikV.map(x => x == null ? null : x / 1000) },
      ],
    });
    G.lijn($('g-dag-soc'), {
      titel: 'Accu-inhoud', tijden: T, groep: 'dag', nu, fmt: pct, yMin: 0, yMax: 100, hoogte: 190,
      series: [
        ...(d.accu_namen || []).map((naam, i) => ({
          naam, kleur: 'var(--s' + (i % 2 + 1) + ')',
          waarden: T.map(t => { const a = m(t, 'accus'); return a && a[naam] ? a[naam].soc : null; }),
        })),
        { naam: 'gepland (samen)', kleur: 'var(--neutraal)', waarden: T.map(t => v(t, 'soc')) },
      ],
    });
    G.lijn($('g-dag-prijs'), {
      titel: 'Prijs', tijden: T, groep: 'dag', nu, fmt: ct, asFmt: x => nl(x * 100, 0) + ' ct', hoogte: 190,
      series: [{ naam: 'prijs', kleur: 'var(--s1)', waarden: T.map(t => m(t, 'prijs') != null ? m(t, 'prijs') : v(t, 'prijs')), trap: true }],
      band: bandVoor(T.map(t => m(t, 'actie'))),
    });
    G.lijn($('g-dag-zon'), {
      titel: 'Zon', tijden: T, groep: 'dag', nu, fmt: kw, asFmt: x => nl(x, 1), hoogte: 170,
      series: [
        { naam: 'werkelijk', kleur: 'var(--s2)', waarden: T.map(t => m(t, 'pv_w') == null ? null : m(t, 'pv_w') / 1000), vlak: true, lijn: true },
        { naam: 'voorspeld', kleur: 'var(--neutraal)', waarden: T.map(t => v(t, 'pv_w') == null ? null : v(t, 'pv_w') / 1000) },
      ],
    });
  }

  // ---------- WEEK ----------
  async function laadWeek() {
    const d = await haal('/api/week');
    const w = d.week;
    const kort = dag => G.fDag.format(new Date(dag + 'T12:00:00Z'));
    if (w && Array.isArray(w.dagen)) {
      $('week-bron').textContent = 'gemaakt ' + G.fDagUur.format(new Date(w.gemaakt)) + ' · ' + (w.bron || '');
      const totaal = k => w.dagen.reduce((x, y) => x + (y[k] || 0), 0);
      tegels($('tegels-week'), [
        { label: 'Verwacht verbruik', waarde: kwh(totaal('verbruik'), 0) },
        { label: 'Verwachte opwek', waarde: kwh(totaal('opwek'), 0) },
        { label: 'Verwachte kosten', waarde: eur(totaal('kosten')), delta: 'zonder wat de accu bespaart' },
      ]);
      G.staaf($('g-week-kosten'), {
        titel: 'Verwachte kosten per dag', categorieen: w.dagen.map(x => x.weekdag), tipKop: w.dagen.map(x => kort(x.dag)),
        kolomNaam: 'Dag', fmt: eur, asFmt: x => '€ ' + nl(x, 0), hoogte: 180,
        series: [{ naam: 'verwachte kosten', kleur: 'var(--s1)', waarden: w.dagen.map(x => x.kosten) }],
      });
      $('t-week').replaceChildren(G.tabel(['Dag', 'Temperatuur', 'Verbruik', 'Opwek', 'Prijs', 'Kosten'],
        w.dagen.map(x => [kort(x.dag), x.temp != null ? nl(x.temp, 0) + ' °C' : '', kwh(x.verbruik), kwh(x.opwek), x.prijs != null ? ct(x.prijs) + (x.prijsBron === 'voorspeld' ? ' *' : x.prijsBron === 'bekend' ? '' : ' ~') : '', eur(x.kosten)])));
      const n = document.createElement('p'); n.className = 'kaart-sub'; n.textContent = '* voorspelde prijs · ~ gemiddelde van vorige week';
      $('t-week').appendChild(n);
    } else {
      $('week-bron').textContent = '';
      tegels($('tegels-week'), []);
      G.staaf($('g-week-kosten'), { categorieen: [], series: [], leeg: 'Nog geen weekvoorspelling. Die komt maandagochtend.' });
      $('t-week').replaceChildren();
    }

    // wekelijkse controle: wie hem deed, het verbruiksmodel en wat er is bijgesteld
    const m = w && w.verbruikModel;
    $('controle-sub').textContent = d.claude ? 'met Claude' : 'eigen berekening (geen CLAUDE_API_KEY)';
    $('controle-draai').hidden = !d.kan_draaien;
    $('controle-tekst').textContent = [
      w && w.claudeFout ? 'Claude kon niet gebruikt worden (' + w.claudeFout + '); de eigen berekening is gebruikt.' : '',
      !m ? 'Verbruik: het uurprofiel; voor een model met de buitentemperatuur zijn minstens 5 volledige dagen nodig.'
        : 'Verbruik: ' + nl(m.basis, 1) + ' kWh per dag plus ' + nl(m.perGraad, 2) + ' kWh per graad onder 16 °C (' + m.punten + ' dagen). '
          + (m.foutModelPct == null ? '' : 'Getoetst op het scorelog zit dit model er gemiddeld ' + nl(m.foutModelPct, 0) + '% naast'
            + (m.foutProfielPct == null ? '. ' : ', het uurprofiel ' + nl(m.foutProfielPct, 0) + '%. ')
            + (m.gebruikt === false ? 'Het uurprofiel voorspelt beter en wordt gebruikt.' : 'Het model wordt gebruikt.')),
      w && w.waarom ? w.waarom : '',
    ].filter(Boolean).join(' ');
    const logboek = (d.config_log || []).slice().reverse();
    $('t-controle').replaceChildren(...(logboek.length ? [G.tabel(['Wanneer', 'Door', 'Wijziging', 'Waarom'], logboek.map(r => [
      G.fDagUur.format(new Date(r.t)), r.wie,
      Object.keys(r.wijzigingen).map(k => k + ': ' + (r.wijzigingen[k].oud == null ? 'standaard' : r.wijzigingen[k].oud) + ' → ' + r.wijzigingen[k].nieuw).join(', '),
      r.waarom || '']))] : []));

    // terugblik uit het scorelog
    const dagen = Object.keys(d.score || {}).sort().filter(k => k < vandaagLokaal()).slice(-14);
    const rij = k => d.score[k];
    const werkelijk = k => { const s = rij(k); return s.n ? s.afn - s.ter - s.acc + s.pv : null; };
    const besparing = dagen.map(k => rij(k).kZ - rij(k).k);
    const volledig = dagen.filter(k => rij(k).n >= 90);
    const afw = volledig.filter(k => rij(k).vV && werkelijk(k)).map(k => Math.abs(rij(k).vV - werkelijk(k)) / werkelijk(k) * 100);
    $('terug-sub').textContent = dagen.length ? dagen.length + ' dagen, waarvan ' + volledig.length + ' volledig gemeten' : '';
    $('terug-tekst').textContent = (w && w.terugblikTekst) || (dagen.length ? '' : 'Na een paar volledige dagen verschijnt hier de terugblik.');
    tegels($('tegels-terug'), dagen.length ? [
      { label: 'Bespaard', waarde: eur(besparing.reduce((a, b) => a + b, 0)), delta: 'over ' + dagen.length + ' dagen' },
      { label: 'Afwijking verbruik', waarde: afw.length ? nl(afw.reduce((a, b) => a + b, 0) / afw.length, 0) + '%' : '-', delta: 'gemiddeld per volledige dag' },
      { label: 'Gemiddelde prijs', waarde: ct(dagen.reduce((x, k) => x + (rij(k).p || 0), 0) / dagen.length) },
    ] : []);
    G.staaf($('g-terug-verbruik'), {
      titel: 'Verbruik per dag', categorieen: dagen.map(k => kort(k).split(' ').slice(0, 2).join(' ')), tipKop: dagen.map(kort), kolomNaam: 'Dag',
      fmt: x => kwh(x), asFmt: x => nl(x, 0), hoogte: 190, leeg: 'Nog geen afgeronde dagen',
      series: [
        { naam: 'werkelijk', kleur: 'var(--s1)', waarden: dagen.map(werkelijk) },
        { naam: 'voorspeld', kleur: 'var(--neutraal)', waarden: dagen.map(k => rij(k).vV) },
      ],
    });
    G.staaf($('g-terug-besparing'), {
      titel: 'Bespaard per dag', categorieen: dagen.map(k => kort(k).split(' ').slice(0, 2).join(' ')), tipKop: dagen.map(kort), kolomNaam: 'Dag',
      fmt: eur, asFmt: x => nl(x, 2), hoogte: 170, leeg: 'Nog geen afgeronde dagen',
      series: [{ naam: 'bespaard', kleur: 'var(--s1)', kleurVan: x => x >= 0 ? 'var(--s1)' : 'var(--kritiek)', waarden: besparing }],
    });
  }

  // ---------- MODEL ----------
  const UITLEG = {
    MIN_MARGE: ['0', 'extra drempel voor laden van het net, bovenop verlies en slijtage (€/kWh)'],
    SLIJTAGE: ['0,02', 'geschatte slijtagekosten per ontladen kWh (€)'],
    LAAG_W: ['250', 'vermogen per accu (W) waaronder het rendement duidelijk slechter is'],
    ETA_LAAG_KORTING: ['0,05', 'rendementsverlies per richting onder dat vermogen'],
    EEN_ACCU_ONDER_W: ['600', 'bij minder vraag (W) regelt één accu en houdt de andere vast'],
    VERBRUIK_FACTOR: ['1', 'schaal op de verbruiksvoorspelling'],
    PV_SCHAAL: ['1', 'schaal op de zonvoorspelling'],
    KOUD_STOP: ['1', 'accutemperatuur (°C) waaronder niet van het net geladen wordt'],
    VOORSPELLING_VERTROUWEN: ['1', 'hoe zwaar voorspelde prijzen meetellen; lager = minder gokken op voorspelde pieken en dalen'],
    TERUGLEVERKOSTEN: ['0', 'wat de leverancier rekent per teruggeleverde kWh na het einde van salderen (€)'],
    VOORZICHTIG: ['0', 'gewicht van een somber scenario (minder zon, meer verbruik); 0 = uit'],
    LADEN_AFBOUWEN_VANAF: ['100', 'laadniveau (%) waarboven het laadvermogen afneemt; 100 = uit'],
  };
  async function laadModel() {
    const d = await haal('/api/model');
    const m = d.model || {};
    const dr = m.drempel || {};
    tegels($('tegels-model'), [
      { label: 'Rendement (heen en terug)', waarde: m.eta ? nl(m.eta * m.eta * 100, 0) + '%' : '-', delta: m.eta_tekst || '' },
      { label: 'Laden loont boven', waarde: dr.factor ? 'prijs × ' + nl(dr.factor, 2) : '-', delta: dr.factor ? '+ ' + nl((dr.slijtage + dr.marge) * 100, 1) + ' ct slijtage en marge' : '' },
      { label: 'Zonfactor', waarde: m.pvFactor ? nl(m.pvFactor, 2) : '-', delta: 'W opwek per W/m² instraling' + (m.nKal ? ', ' + m.nKal + ' meetpunten' : '') },
      { label: 'Kwartieren bewaard', waarde: d.opslag ? nl(d.opslag.kwartieren, 0) : '-', delta: d.opslag && d.opslag.van ? 'sinds ' + G.fDag.format(new Date(tijdVan(d.opslag.van))) : '' },
    ]);
    const p = d.profiel;
    if (p && p.werkdag) {
      const basis = Date.parse(vandaagLokaal() + 'T00:00:00Z');
      // uren als lokale tijd tonen: verschuif naar lokale middernacht
      const offset = new Date(basis).getTime() - Date.parse(new Date(basis).toLocaleString('sv-SE', { timeZone: 'Europe/Amsterdam' }).replace(' ', 'T') + 'Z');
      const T = Array.from({ length: 24 }, (_, u) => basis + offset + u * 3600000);
      G.lijn($('g-profiel'), {
        titel: 'Verbruikspatroon', tijden: T, stapMs: 3600000, tijdFmt: t => G.fUur.format(new Date(t)), fmt: kw, asFmt: x => nl(x, 1), hoogte: 200, yMin: 0,
        series: [
          { naam: 'werkdag', kleur: 'var(--s1)', waarden: p.werkdag },
          { naam: 'weekend', kleur: 'var(--s2)', waarden: p.weekend },
        ],
      });
    } else G.lijn($('g-profiel'), { tijden: [], series: [], leeg: 'Nog geen verbruikspatroon ontvangen' });
    const c = d.config || {};
    $('model-waarom').textContent = (d.wijzigingen && d.wijzigingen.length ? 'Laatste wijzigingen: ' + d.wijzigingen.join(', ') + '. ' : '') + (d.waarom || '');
    $('t-config').replaceChildren(G.tabel(['Instelling', 'Nu', 'Standaard', 'Betekenis'],
      Object.keys(UITLEG).map(k => [k, c[k] != null ? Number(c[k]).toLocaleString('nl-NL', { maximumFractionDigits: 3 }) : UITLEG[k][0], UITLEG[k][0], UITLEG[k][1]]), [3]));
    $('t-config').querySelectorAll('tbody td:last-child').forEach(td => { td.className = 'uitleg'; });
  }

  // ---------- schaduwmodus ----------
  async function laadSchaduw() {
    const d = await haal('/api/schaduw');
    const t = d.totals || {};
    const tegel = (label, x) => ({
      label, waarde: x && x.quarters ? nl(100 * x.same / x.quarters, 0) + '%' : '-',
      delta: x && x.quarters ? x.same + ' van ' + x.quarters + ' kwartieren gelijk' + (x.errors ? ', ' + x.errors + ' zonder plan' : '') : 'nog geen metingen',
    });
    const week = t['7d'] || {};
    tegels($('tegels-schaduw'), [
      tegel('Zelfde besluit, 24 uur', t['24h']), tegel('Zelfde besluit, 7 dagen', week), tegel('Zelfde besluit, 30 dagen', t['30d']),
      { label: 'Zelfde plan (7 dagen)', waarde: week.plan_match_pct != null ? nl(week.plan_match_pct, 1) + '%' : '-', delta: 'kwartieren in het hele plan met dezelfde actie' },
    ]);
    const lijst = d.differences || [];
    // bronnen die nu niet bereikbaar zijn (prijzen, voorspelling, zon): de container plant dan met oude gegevens
    const NAMEN = { frank: 'prijzen (Frank Energie)', energyzero: 'prijzen (EnergyZero)', epexpredictor: 'prijsvoorspelling', 'open-meteo': 'zonvoorspelling' };
    const storingen = Object.entries(d.sources || {}).filter(([, b]) => b.failures).map(([naam, b]) =>
      (NAMEN[naam] || naam) + ' niet bereikbaar' + (b.ok_at ? ', laatst gelukt ' + G.fDag.format(new Date(b.ok_at)) + ' ' + fTijd.format(new Date(b.ok_at)) : ''));
    $('schaduw-uitleg').textContent = (storingen.length ? 'Let op: ' + storingen.join('; ') + '. ' : '') +
      (lijst.length ? 'Laatste kwartieren waarin de besluiten verschilden:' : 'Geen verschillen of fouten gevonden.');
    const rijen = lijst.map(v => [
      G.fDag.format(new Date(tijdVan(v.quarter))) + ' ' + fTijd.format(new Date(tijdVan(v.quarter))), v.homey_action || '-', v.planner_action || '-',
      v.error ? 'geen plan: ' + v.error : (v.plan_match_pct != null ? nl(v.plan_match_pct, 1) + '% van het plan gelijk' : '-')]);
    $('t-schaduw').replaceChildren(rijen.length ? G.tabel(['Kwartier', 'Homey', 'Container', 'Toelichting'], rijen, [3]) : document.createTextNode(''));
  }

  $('controle-draai').addEventListener('click', async e => {
    const knop = e.target, m = $('melding');
    knop.disabled = true; knop.textContent = 'Bezig...';
    try {
      const r = await fetch('/api/weekcontrole', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: '{}' });
      const d = await r.json().catch(() => ({}));
      m.hidden = r.ok;
      if (!r.ok) m.textContent = 'Weekcontrole mislukt: ' + (d.fout || 'server gaf ' + r.status);
      await laadWeek();
    } finally { knop.disabled = false; knop.textContent = 'Nu draaien'; }
  });

  // ---------- instellingen ----------
  const el = (soort, eigenschappen, ...kinderen) => { const e = Object.assign(document.createElement(soort), eigenschappen || {}); e.append(...kinderen); return e; };
  const getalVeld = (naam, waarde, min, max) => el('input', { type: 'number', name: naam, value: waarde, min, max, step: 'any', required: true });
  let instStand = null;
  function accuRij(b, velden) {
    const rij = el('tr', { className: 'accu' },
      el('td', {}, el('input', { type: 'text', name: 'name', value: b.name, pattern: '[a-z0-9][a-z0-9\\-]{0,29}', required: true, size: 10 })),
      ...Object.keys(velden).map(k => el('td', {}, getalVeld(k, b[k], velden[k].min, velden[k].max))),
      el('td', {}, el('input', { type: 'checkbox', name: 'controlled', checked: b.controlled !== false, ariaLabel: 'Doet mee in het plan' })),
      el('td', {}, el('button', { type: 'button', className: 'knop', textContent: 'Verwijderen', onclick: () => { rij.remove(); accuKnoppen(); } })));
    return rij;
  }
  function accuKnoppen() {
    const n = document.querySelectorAll('#inst-accus tr.accu').length, mag = instStand && instStand.kan_wijzigen;
    $('inst-accu-erbij').disabled = !mag || n >= instStand.velden.max_accus;
    document.querySelectorAll('#inst-accus tr.accu button').forEach(b => { b.disabled = !mag || n <= 1; });
  }
  function toonInstellingen(d) {
    instStand = d;
    const p = d.profiel, v = d.velden;
    $('inst-melding').textContent = !d.kan_wijzigen ? 'Alleen lezen. Stel DASHBOARD_WACHTWOORD in om hier instellingen te wijzigen.'
      : !d.stuurt ? 'De container stuurt nu niet aan (het oude Homey-script plant nog, of de koppeling is stil). Wat je hier instelt geldt pas zodra Accu-Uitvoerder de container om het plan vraagt.' + (d.homey_leert ? ' De eerste acht planner-instellingen stelt het Homey-script zolang zelf bij.' : '')
      : !d.bevestigd ? 'Eerste keer: dit is het referentiehuis. Loop de gegevens na, of laad onderaan een voorbeeld, en kies Opslaan. De logische namen van de accu\'s (zoals accu-1) moeten gelijk zijn aan die in het script Accu-Uitvoerder.' : '';
    $('inst-accus').replaceChildren(
      el('thead', {}, el('tr', {}, ...['Naam', ...Object.values(v.accu).map(x => x.label), 'In het plan', ''].map(t => el('th', { textContent: t })))),
      el('tbody', {}, ...p.batteries.map(b => accuRij(b, v.accu))));
    $('inst-profiel').replaceChildren(
      ...Object.keys(v.getallen).map(k => el('label', {}, v.getallen[k].label, getalVeld(k, p[k], v.getallen[k].min, v.getallen[k].max))),
      el('label', {}, 'Salderen eindigt op', el('input', { type: 'date', name: 'net_metering_until', value: p.net_metering_until.slice(0, 10), required: true })),
      ...Object.keys(v.keuzes).map(k => el('label', {}, v.keuzes[k].label, el('select', { name: k }, ...Object.keys(v.keuzes[k].opties).map(o => el('option', { value: o, textContent: v.keuzes[k].opties[o], selected: p[k] === o }))))),
      ...Object.keys(v.vinkjes).map(k => el('label', { className: 'vinkje' }, el('input', { type: 'checkbox', name: k, checked: !!p[k] }), v.vinkjes[k])));
    $('inst-planner').replaceChildren(
      el('thead', {}, el('tr', {}, ...['Instelling', 'Waarde', 'Standaard', 'Bereik', 'Betekenis'].map(t => el('th', { textContent: t })))),
      el('tbody', {}, ...d.instellingen.map(t => el('tr', {},
        el('td', { className: 'tekst', textContent: t.naam }),
        el('td', {}, getalVeld('t:' + t.naam, t.waarde, t.min, t.max)),
        el('td', { textContent: nl(t.standaard, 3) }), el('td', { textContent: nl(t.min, 2) + ' – ' + nl(t.max, 2) }),
        el('td', { className: 'uitleg', textContent: (UITLEG[t.naam] || ['', ''])[1] })))));
    $('inst-voorbeeld').replaceChildren(...d.voorbeelden.map(x => el('option', { value: x.id, textContent: x.naam })));
    const beschrijf = () => { const x = d.voorbeelden.find(y => y.id === $('inst-voorbeeld').value); $('inst-voorbeeld-tekst').textContent = x ? x.beschrijving + ' Laden vervangt je huidige profiel en planner-instellingen.' : ''; };
    $('inst-voorbeeld').onchange = beschrijf; beschrijf();
    const toon = x => x == null ? 'standaard' : typeof x === 'object' ? JSON.stringify(x) : String(x);
    const logboek = (d.logboek || []).slice().reverse();
    $('inst-logboek').replaceChildren(logboek.length ? G.tabel(['Wanneer', 'Door', 'Wijziging', 'Waarom'], logboek.map(r => [
      G.fDagUur.format(new Date(r.t)), r.wie, Object.keys(r.wijzigingen).map(k => k + ': ' + toon(r.wijzigingen[k].oud) + ' → ' + toon(r.wijzigingen[k].nieuw)).join('; '), r.waarom || ''])) : el('p', { className: 'kaart-sub', textContent: 'Nog geen wijzigingen.' }));
    document.querySelectorAll('#tab-instellingen input, #tab-instellingen select, #tab-instellingen button').forEach(e => { e.disabled = !d.kan_wijzigen; });
    document.querySelector('label.knop:has(#inst-import)').hidden = !d.kan_wijzigen;
    accuKnoppen();
  }
  async function laadInstellingen() { toonInstellingen(await haal('/api/instellingen')); $('inst-status').textContent = ''; }
  async function zetInstellingen(wijziging, klaar) {
    const r = await fetch('/api/instellingen', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(wijziging) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { $('inst-status').textContent = 'Niet opgeslagen: ' + (d.fout || 'server gaf ' + r.status); return; }
    toonInstellingen(d);
    $('inst-status').textContent = klaar + ' Het geldt vanaf het volgende plan.';
  }
  $('inst-accu-erbij').addEventListener('click', () => {
    const n = document.querySelectorAll('#inst-accus tr.accu').length + 1;
    $('inst-accus').querySelector('tbody').append(accuRij({ name: 'accu-' + n, min_pct: 12, capacity_kwh: 5.12, max_w: 2500, controlled: true }, instStand.velden.accu));
    accuKnoppen();
  });
  $('inst-form').addEventListener('submit', e => {
    e.preventDefault();
    const getal = i => Number(i.value);
    const profiel = { net_metering_until: e.target.elements.net_metering_until.value + 'T00:00:00' };
    for (const k of Object.keys(instStand.velden.getallen)) profiel[k] = getal(e.target.elements[k]);
    for (const k of Object.keys(instStand.velden.vinkjes)) profiel[k] = e.target.elements[k].checked;
    for (const k of Object.keys(instStand.velden.keuzes)) profiel[k] = e.target.elements[k].value;
    profiel.batteries = [...document.querySelectorAll('#inst-accus tr.accu')].map(rij => {
      const b = { name: rij.querySelector('[name=name]').value.trim(), controlled: rij.querySelector('[name=controlled]').checked };
      for (const k of Object.keys(instStand.velden.accu)) b[k] = getal(rij.querySelector('[name=' + k + ']'));
      return b;
    });
    // alleen planner-instellingen meesturen die je veranderd hebt, zodat de rest bijgesteld kan blijven worden
    const instellingen = {};
    for (const t of instStand.instellingen) { const w = getal(e.target.elements['t:' + t.naam]); if (w !== t.waarde) instellingen[t.naam] = w; }
    zetInstellingen({ profiel, instellingen, bevestigd: true }, 'Opgeslagen.');
  });
  $('inst-voorbeeld-laad').addEventListener('click', () => {
    if (confirm('Het voorbeeld vervangt je huidige profiel en planner-instellingen. Doorgaan?')) zetInstellingen({ voorbeeld: $('inst-voorbeeld').value }, 'Voorbeeld geladen.');
  });
  $('inst-import').addEventListener('change', async e => {
    const bestand = e.target.files[0];
    e.target.value = '';
    if (!bestand) return;
    let data;
    try { data = JSON.parse(await bestand.text()); } catch (fout) { $('inst-status').textContent = 'Niet geïmporteerd: het bestand is geen geldige JSON.'; return; }
    if (confirm('De import vervangt je huidige profiel en planner-instellingen. Doorgaan?')) zetInstellingen({ importeer: data }, 'Geïmporteerd.');
  });

  // ---------- sturing: strategie en handmatig ingrijpen ----------
  const ACTIE_NAAM = { LADEN: 'laden', VASTHOUDEN: 'vasthouden', AUTO: 'nul op de meter' };
  function toonSturing(d) {
    const o = d.override;
    $('sturing-strategie').value = d.strategie;
    document.querySelectorAll('#kaart-sturing select, #kaart-sturing button').forEach(e => { e.disabled = !d.kan_wijzigen; });
    document.querySelectorAll('[data-override]').forEach(b => b.setAttribute('aria-pressed', String(!!o && o.actie === b.dataset.override)));
    if (d.kan_wijzigen) $('sturing-opheffen').disabled = !o;
    $('sturing-sub').textContent = o ? 'handmatig: ' + ACTIE_NAAM[o.actie] : ({ nul_op_de_meter: 'alleen nul op de meter', eigen_verbruik_zon: 'eigen verbruik zon' }[d.strategie] || 'volgt het plan');
    $('sturing-tekst').textContent = !d.kan_wijzigen
      ? 'Alleen lezen. Stel DASHBOARD_WACHTWOORD in om hier de strategie te kiezen of handmatig in te grijpen.'
      : o ? 'Handmatig ' + ACTIE_NAAM[o.actie] + ' tot ' + fTijd.format(new Date(o.tot)) + (o.bron === 'homey' ? ' (ingesteld in Homey)' : '') + '. Daarna volgt de planner weer de strategie. De veiligheidsregels (zekering, reserve, kou) blijven gelden.'
        : 'Een wijziging gaat in bij de eerstvolgende melding van Homey: binnen een minuut, of anders bij het volgende kwartier.';
    if (d.kan_wijzigen && !d.stuurt) $('sturing-tekst').textContent = 'Let op: de container stuurt nu niet (geen stap van de Accu-Uitvoerder in de laatste 20 minuten). ' + (o || d.strategie !== 'maximale_besparing' ? 'Wat hier is ingesteld gaat pas gelden zodra de container stuurt.' : 'Wat je hier instelt gaat pas gelden zodra de container stuurt.');
  }
  async function laadSturing() { toonSturing(await haal('/api/sturing')); }
  async function zetSturing(wijziging) {
    const r = await fetch('/api/sturing', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Laadplanner': '1' }, body: JSON.stringify(wijziging) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const m = $('melding'); m.hidden = false; m.textContent = 'Wijzigen mislukt: ' + (d.fout || 'server gaf ' + r.status); return; }
    $('melding').hidden = true;
    toonSturing(d);
  }
  $('sturing-strategie').addEventListener('change', e => zetSturing({ strategie: e.target.value }));
  $('sturing-opheffen').addEventListener('click', () => zetSturing({ override: null }));
  document.querySelectorAll('[data-override]').forEach(b => b.addEventListener('click', () =>
    zetSturing({ override: { actie: b.dataset.override, tot: new Date(Date.now() + Number($('sturing-duur').value) * 60000).toISOString() } })));

  // ---------- tabs en verversen ----------
  const LADERS = { nu: async () => { await laadNu(); await laadSturing().catch(() => {}); }, dag: laadDag, week: laadWeek, instellingen: laadInstellingen, model: async () => { await laadModel(); await laadSchaduw().catch(() => {}); } };
  let actief = 'nu';
  async function toon(tab) {
    actief = tab;
    document.querySelectorAll('.tabs button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
    document.querySelectorAll('.tab').forEach(s => { s.hidden = s.id !== 'tab-' + tab; });
    history.replaceState(null, '', '#' + tab + (tab === 'dag' ? '=' + dagGekozen : ''));
    try {
      if (tab !== 'nu') zetStatus(await haal('/api/nu'));
      await LADERS[tab]();
    } catch (e) {
      const m = $('melding'); m.hidden = false; m.textContent = 'Gegevens ophalen mislukt: ' + e.message;
    }
  }
  document.querySelectorAll('.tabs button').forEach(b => b.addEventListener('click', () => toon(b.dataset.tab)));
  const schuif = n => { const d = new Date(dagGekozen + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); dagGekozen = d.toISOString().slice(0, 10); toon('dag'); };
  $('dag-terug').addEventListener('click', () => schuif(-1));
  $('dag-vooruit').addEventListener('click', () => schuif(1));
  $('dag-vandaag').addEventListener('click', () => { dagGekozen = vandaagLokaal(); toon('dag'); });
  $('dag-datum').addEventListener('change', e => { if (e.target.value) { dagGekozen = e.target.value; toon('dag'); } });

  const uitAdres = () => {
    const [h, arg] = location.hash.slice(1).split('=');
    if (h === 'dag' && /^\d{4}-\d{2}-\d{2}$/.test(arg || '')) dagGekozen = arg;
    return LADERS[h] ? h : 'nu';
  };
  window.addEventListener('hashchange', () => { const h = uitAdres(); if (h !== actief || h === 'dag') toon(h); });
  toon(uitAdres());
  setInterval(() => { if (!document.hidden && actief !== 'model' && actief !== 'instellingen') toon(actief); }, 60000);
})();
