/* Kleine SVG-grafiekbibliotheek voor het accu-dashboard.
 * Grafiek.lijn(el, opties)  tijdreeks met lijnen, vlakken, een actiestrook, kruisdraad en tooltip
 * Grafiek.staaf(el, opties) gegroepeerde staven per categorie, met tooltip per staaf
 * Elke grafiek heeft een knop "Tabel" die dezelfde gegevens als tabel toont.
 * Alle tekst gaat via textContent: namen en waarden komen uit externe data. */
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const TZ = 'Europe/Amsterdam';
  const fUur = new Intl.DateTimeFormat(I18N.locale, { timeZone: TZ, hour: '2-digit', minute: '2-digit' });
  const fDagUur = new Intl.DateTimeFormat(I18N.locale, { timeZone: TZ, weekday: 'short', hour: '2-digit', minute: '2-digit' });
  const fDag = new Intl.DateTimeFormat(I18N.locale, { timeZone: TZ, weekday: 'short', day: 'numeric', month: 'short' });
  const fDelen = new Intl.DateTimeFormat('en-GB', { timeZone: TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  const lokaalUM = t => { const p = fDelen.formatToParts(new Date(t)); return [Number(p.find(x => x.type === 'hour').value), Number(p.find(x => x.type === 'minute').value)]; };

  const el = (naam, attrs, ouder) => {
    const e = document.createElementNS(NS, naam);
    for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
    if (ouder) ouder.appendChild(e);
    return e;
  };
  const html = (naam, cls, ouder, tekst) => {
    const e = document.createElement(naam);
    if (cls) e.className = cls;
    if (tekst != null) e.textContent = tekst;
    if (ouder) ouder.appendChild(e);
    return e;
  };

  // nette asverdeling
  function ticks(min, max, n) {
    if (!(max > min)) { max = min + 1; }
    const ruw = (max - min) / n, mag = Math.pow(10, Math.floor(Math.log10(ruw)));
    const stap = [1, 2, 2.5, 5, 10].map(f => f * mag).find(s => s >= ruw) || 10 * mag;
    const a = Math.floor(min / stap) * stap, b = Math.ceil(max / stap) * stap;
    const uit = [];
    for (let v = a; v <= b + stap / 2; v += stap) uit.push(Math.round(v / stap) * stap);
    return uit;
  }

  // ---------- tooltip ----------
  const tip = () => document.getElementById('tooltip');
  function toonTip(x, y, kop, rijen) {
    const t = tip();
    t.replaceChildren();
    html('div', 'tt-kop', t, kop);
    for (const r of rijen) {
      const rij = html('div', 'tt-rij', t);
      const s = html('span', r.vlak ? 'tt-vlak' : 'tt-sleutel', rij);
      s.style.background = r.kleur;
      html('b', null, rij, r.waarde);
      html('span', 'naam', rij, r.naam);
    }
    t.hidden = false;
    const b = t.getBoundingClientRect();
    let left = x + 14, top = y - b.height / 2;
    if (left + b.width > window.innerWidth - 8) left = x - b.width - 14;
    top = Math.max(8, Math.min(window.innerHeight - b.height - 8, top));
    t.style.left = left + 'px';
    t.style.top = top + 'px';
  }
  const verbergTip = () => { const t = tip(); if (t) t.hidden = true; };

  // ---------- legenda en tabel ----------
  function legenda(houder, items, maakTabel) {
    const lg = html('div', 'legenda', houder);
    for (const it of items) {
      const i = html('span', 'item', lg);
      const s = html('span', it.vlak ? 'vlak-sleutel' : 'lijn-sleutel', i);
      s.style.background = it.kleur;
      html('span', null, i, it.naam);
    }
    const knop = html('button', 'rechts', lg, I18N.t('grafiek.tabel'));
    knop.type = 'button';
    knop.setAttribute('aria-expanded', 'false');
    let tabel = null;
    knop.addEventListener('click', () => {
      if (tabel) { tabel.remove(); tabel = null; knop.textContent = I18N.t('grafiek.tabel'); knop.setAttribute('aria-expanded', 'false'); return; }
      tabel = html('div', 'grafiek-tabel', houder);
      tabel.appendChild(maakTabel());
      knop.textContent = I18N.t('grafiek.verberg');
      knop.setAttribute('aria-expanded', 'true');
    });
    return lg;
  }
  function tabel(kolommen, rijen, tekstKolommen) {
    const links = new Set(tekstKolommen || []);
    const cls = i => i === 0 ? null : links.has(i) ? 'tekst' : 'getal';
    const t = document.createElement('table');
    const kop = html('tr', null, html('thead', null, t));
    kolommen.forEach((k, i) => { const th = html('th', cls(i), kop, k); th.scope = 'col'; });
    const body = html('tbody', null, t);
    for (const r of rijen) {
      const tr = html('tr', null, body);
      r.forEach((c, i) => html('td', cls(i), tr, c == null ? '' : c));
    }
    return t;
  }

  // ---------- groepen: kruisdraad gelijk over grafieken van een weergave ----------
  const groepen = {};

  // ---------- lijngrafiek ----------
  function lijn(houder, o) {
    houder.replaceChildren();
    const T = o.tijden || [];
    if (!T.length || !o.series.some(s => s.waarden.some(v => v != null))) {
      html('div', 'leeg', houder, o.leeg || I18N.t('grafiek.leeg'));
      return;
    }
    const fmt = o.fmt || (v => String(v));
    const items = o.series.filter(s => !s.geenLegenda).map(s => ({ naam: s.naam, kleur: s.kleur, vlak: s.vlak && !s.lijn }));
    if (o.band) for (const k of Object.keys(o.band.kleuren)) items.push({ naam: o.band.labels[k] || k, kleur: o.band.kleuren[k], vlak: true });
    legenda(houder, o.series.length > 1 || o.band ? items : [], () => {
      const kol = [I18N.t('grafiek.tijd')].concat(o.series.map(s => s.naam));
      if (o.band) kol.push(I18N.t('grafiek.actie'));
      const stap = Math.max(1, o.tabelStap || 1);
      const rijen = [];
      for (let i = 0; i < T.length; i += stap) {
        const r = [(o.tijdFmt ? o.tijdFmt(T[i]) : fDagUur.format(new Date(T[i])))].concat(o.series.map(s => s.waarden[i] == null ? '' : fmt(s.waarden[i])));
        if (o.band) r.push(o.band.waarden[i] ? (o.band.labels[o.band.waarden[i]] || o.band.waarden[i]) : '');
        rijen.push(r);
      }
      return tabel(kol, rijen);
    });

    const svgHouder = html('div', null, houder);
    const teken = () => {
      svgHouder.replaceChildren();
      const B = Math.max(280, houder.clientWidth), H = o.hoogte || 210;
      const bandH = o.band ? 10 : 0;
      const m = { l: 46, r: 14, t: 10, b: 24 + (bandH ? bandH + 6 : 0) };
      const svg = el('svg', { viewBox: `0 0 ${B} ${H}`, height: H, role: 'img', tabindex: '0', 'aria-label': o.titel || I18N.t('grafiek.grafiek') }, svgHouder);
      const t0 = T[0], t1 = T[T.length - 1] + (o.stapMs || 900000);
      const x = t => m.l + (t - t0) / (t1 - t0) * (B - m.l - m.r);
      let lo = o.yMin, hi = o.yMax;
      const alle = o.series.flatMap(s => s.waarden).filter(v => v != null);
      if (lo == null) lo = Math.min(0, ...alle);
      if (hi == null) hi = Math.max(...alle) * 1.08 || 1;
      const yt = ticks(lo, hi, 4);
      lo = Math.min(lo, yt[0]); hi = Math.max(hi, yt[yt.length - 1]);
      const y = v => m.t + (1 - (v - lo) / (hi - lo)) * (H - m.t - m.b);

      // voorspeld gebied
      if (o.scheiding && o.scheiding.t > t0 && o.scheiding.t < t1) {
        const xs = x(o.scheiding.t);
        el('rect', { x: xs, y: m.t, width: B - m.r - xs, height: H - m.t - m.b, fill: 'var(--vsp-vlak)' }, svg);
        const lab = el('text', { x: xs + 6, y: m.t + 12, class: 'as-tekst' }, svg);
        lab.textContent = o.scheiding.label || 'voorspeld';
      }
      // raster en y-as
      for (const v of yt) {
        el('line', { x1: m.l, x2: B - m.r, y1: y(v), y2: y(v), stroke: v === 0 ? 'var(--as)' : 'var(--raster)', 'stroke-width': 1 }, svg);
        const tx = el('text', { x: m.l - 6, y: y(v) + 4, 'text-anchor': 'end', class: 'as-tekst' }, svg);
        tx.textContent = (o.asFmt || fmt)(v);
      }
      // x-as: uren afhankelijk van de breedte
      const uren = (t1 - t0) / 3600000;
      const elk = [1, 2, 3, 6, 12, 24].find(u => uren / u <= (B - m.l - m.r) / 70) || 24;
      for (let t = Math.ceil(t0 / 3600000) * 3600000; t < t1; t += 3600000) {
        const [u, mi] = lokaalUM(t);
        if (mi !== 0 || u % elk) continue;
        const nacht = u === 0;
        if (nacht) el('line', { x1: x(t), x2: x(t), y1: m.t, y2: H - m.b, stroke: 'var(--raster)', 'stroke-width': 1 }, svg);
        const tx = el('text', { x: x(t), y: H - m.b + 16 + (bandH ? bandH + 6 : 0), 'text-anchor': 'middle', class: 'as-tekst' }, svg);
        tx.textContent = nacht && uren > 30 ? fDag.format(new Date(t)) : fUur.format(new Date(t));
      }
      // actiestrook
      if (o.band) {
        const yb = H - m.b + 6;
        for (let i = 0; i < T.length; i++) {
          const w = o.band.waarden[i];
          if (!w || !o.band.kleuren[w]) continue;
          let j = i;
          while (j + 1 < T.length && o.band.waarden[j + 1] === w) j++;
          const xa = x(T[i]), xb = x(T[j] + (o.stapMs || 900000));
          el('rect', { x: xa + 1, y: yb, width: Math.max(1, xb - xa - 2), height: bandH, rx: 2, fill: o.band.kleuren[w] }, svg);
          i = j;
        }
      }
      // series
      const stapPx = (B - m.l - m.r) / Math.max(1, T.length);
      for (const s of o.series) {
        const xPos = i => x(T[i]) + (s.trap ? 0 : stapPx / 2);
        let d = '', open = false;
        const segmenten = [];
        let huidig = [];
        for (let i = 0; i < T.length; i++) {
          const v = s.waarden[i];
          if (v == null) { if (huidig.length) segmenten.push(huidig); huidig = []; continue; }
          huidig.push([i, v]);
        }
        if (huidig.length) segmenten.push(huidig);
        for (const seg of segmenten) {
          d = '';
          seg.forEach(([i, v], k) => {
            const px = xPos(i), py = y(v);
            if (s.trap) {
              d += (k ? `L${px},${py}` : `M${px},${py}`) + `L${px + stapPx},${py}`;
            } else d += (k ? 'L' : 'M') + px + ',' + py;
          });
          if (seg.length === 1 && !s.trap) d += `L${xPos(seg[0][0]) + 0.1},${y(seg[0][1])}`;
          if (s.vlak) {
            const eerste = s.trap ? x(T[seg[0][0]]) : xPos(seg[0][0]);
            const laatste = s.trap ? x(T[seg[seg.length - 1][0]]) + stapPx : xPos(seg[seg.length - 1][0]);
            el('path', { d: d + `L${laatste},${y(Math.max(lo, 0))}L${eerste},${y(Math.max(lo, 0))}Z`, fill: s.kleur, 'fill-opacity': 0.1, stroke: 'none' }, svg);
          }
          if (!s.vlak || s.lijn) el('path', { d, fill: 'none', stroke: s.kleur, 'stroke-width': s.dik || 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
        }
        // eindlabel bij een enkele reeks met een eindpunt in beeld
        if (s.eindLabel) {
          let i = T.length - 1; while (i >= 0 && s.waarden[i] == null) i--;
          if (i >= 0) {
            el('circle', { cx: xPos(i), cy: y(s.waarden[i]), r: 4, fill: s.kleur, stroke: 'var(--kaart)', 'stroke-width': 2 }, svg);
          }
        }
      }
      // nu-lijn
      if (o.nu && o.nu > t0 && o.nu < t1) {
        el('line', { x1: x(o.nu), x2: x(o.nu), y1: m.t, y2: H - m.b, stroke: 'var(--inkt-2)', 'stroke-width': 1 }, svg);
        const tx = el('text', { x: x(o.nu) + 4, y: H - m.b - 4, class: 'as-tekst' }, svg);
        tx.textContent = I18N.t('grafiek.nu');
      }

      // kruisdraad
      const kruis = el('g', { 'pointer-events': 'none', visibility: 'hidden' }, svg);
      const kl = el('line', { y1: m.t, y2: H - m.b, stroke: 'var(--inkt-2)', 'stroke-width': 1 }, kruis);
      const punten = o.series.map(s => el('circle', { r: 4, fill: s.kleur, stroke: 'var(--kaart)', 'stroke-width': 2 }, kruis));
      const toonOp = (i, actief, ev) => {
        if (i == null || i < 0 || i >= T.length) { kruis.setAttribute('visibility', 'hidden'); if (actief) verbergTip(); return; }
        const px = x(T[i]) + stapPx / 2;
        kl.setAttribute('x1', px); kl.setAttribute('x2', px);
        o.series.forEach((s, k) => {
          const v = s.waarden[i];
          if (v == null) { punten[k].setAttribute('visibility', 'hidden'); return; }
          punten[k].setAttribute('visibility', 'visible');
          punten[k].setAttribute('cx', s.trap ? x(T[i]) + stapPx / 2 : px); punten[k].setAttribute('cy', y(v));
        });
        kruis.setAttribute('visibility', 'visible');
        if (actief) {
          const rijen = o.series.filter(s => s.waarden[i] != null).map(s => ({ naam: s.naam, kleur: s.kleur, waarde: fmt(s.waarden[i]) }));
          if (o.band && o.band.waarden[i]) rijen.push({ naam: 'actie', kleur: o.band.kleuren[o.band.waarden[i]] || 'var(--neutraal)', waarde: o.band.labels[o.band.waarden[i]] || o.band.waarden[i], vlak: true });
          const r = svg.getBoundingClientRect();
          const cx = ev && ev.clientX != null ? ev.clientX : r.left + px * r.width / B;
          const cy = ev && ev.clientY != null ? ev.clientY : r.top + r.height / 2;
          toonTip(cx, cy, (o.tijdFmt ? o.tijdFmt(T[i]) : fDagUur.format(new Date(T[i]))) + (o.tipExtra ? o.tipExtra(i) : ''), rijen);
        }
      };
      const tijdNaarI = tt => { const i = Math.floor((tt - t0) / (o.stapMs || 900000)); return i >= 0 && i < T.length ? i : null; };
      const grafiek = { toonTijd: tt => toonOp(tt == null ? null : tijdNaarI(tt), false) };
      if (o.groep) {
        groepen[o.groep] = (groepen[o.groep] || []).filter(g => g.houder.isConnected && g.houder !== houder);
        groepen[o.groep].push({ houder, g: grafiek });
      }
      const deel = (tt, ik) => { if (o.groep) for (const g of groepen[o.groep]) if (g.houder !== houder) g.g.toonTijd(tt); };
      let focusI = null;
      const vang = el('rect', { x: m.l, y: m.t, width: B - m.l - m.r, height: H - m.t - m.b + bandH + 6, fill: 'transparent' }, svg);
      vang.addEventListener('pointermove', ev => {
        const r = svg.getBoundingClientRect();
        const px = (ev.clientX - r.left) * B / r.width;
        const tt = t0 + (px - m.l) / (B - m.l - m.r) * (t1 - t0);
        const i = tijdNaarI(tt);
        focusI = i;
        toonOp(i, true, ev);
        deel(i == null ? null : T[i]);
      });
      vang.addEventListener('pointerleave', () => { toonOp(null, true); deel(null); });
      svg.addEventListener('keydown', ev => {
        if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
        ev.preventDefault();
        focusI = focusI == null ? 0 : Math.max(0, Math.min(T.length - 1, focusI + (ev.key === 'ArrowRight' ? 1 : -1)));
        toonOp(focusI, true);
        deel(T[focusI]);
      });
      svg.addEventListener('blur', () => { toonOp(null, true); deel(null); });
    };
    teken();
    observeer(houder, teken);
  }

  // ---------- staafgrafiek ----------
  function staaf(houder, o) {
    houder.replaceChildren();
    const C = o.categorieen || [];
    if (!C.length || !o.series.some(s => s.waarden.some(v => v != null))) {
      html('div', 'leeg', houder, o.leeg || I18N.t('grafiek.leeg'));
      return;
    }
    const fmt = o.fmt || (v => String(v));
    legenda(houder, o.series.length > 1 ? o.series.map(s => ({ naam: s.naam, kleur: s.kleur, vlak: true })) : [], () =>
      tabel([o.kolomNaam || ''].concat(o.series.map(s => s.naam)),
        C.map((c, i) => [o.tipKop ? o.tipKop[i] : c].concat(o.series.map(s => s.waarden[i] == null ? '' : fmt(s.waarden[i]))))));
    const svgHouder = html('div', null, houder);
    const teken = () => {
      svgHouder.replaceChildren();
      const B = Math.max(280, houder.clientWidth), H = o.hoogte || 200;
      const m = { l: 46, r: 14, t: 10, b: 26 };
      const svg = el('svg', { viewBox: `0 0 ${B} ${H}`, height: H, role: 'img', 'aria-label': o.titel || I18N.t('grafiek.grafiek') }, svgHouder);
      const alle = o.series.flatMap(s => s.waarden).filter(v => v != null);
      const yt = ticks(Math.min(0, ...alle), Math.max(0, ...alle) * 1.08 || 1, 4);
      const lo = yt[0], hi = yt[yt.length - 1];
      const y = v => m.t + (1 - (v - lo) / (hi - lo)) * (H - m.t - m.b);
      for (const v of yt) {
        el('line', { x1: m.l, x2: B - m.r, y1: y(v), y2: y(v), stroke: v === 0 ? 'var(--as)' : 'var(--raster)', 'stroke-width': 1 }, svg);
        const tx = el('text', { x: m.l - 6, y: y(v) + 4, 'text-anchor': 'end', class: 'as-tekst' }, svg);
        tx.textContent = (o.asFmt || fmt)(v);
      }
      const band = (B - m.l - m.r) / C.length;
      const n = o.series.length;
      const bw = Math.min(24, (band * 0.7 - (n - 1) * 2) / n);
      const groepB = n * bw + (n - 1) * 2;
      C.forEach((c, i) => {
        const x0 = m.l + i * band + (band - groepB) / 2;
        const tx = el('text', { x: m.l + i * band + band / 2, y: H - m.b + 16, 'text-anchor': 'middle', class: 'as-tekst' }, svg);
        tx.textContent = c;
        o.series.forEach((s, k) => {
          const v = s.waarden[i];
          if (v == null) return;
          const xa = x0 + k * (bw + 2), y0 = y(0), yv = y(v);
          const h = Math.abs(yv - y0), rr = Math.min(4, h, bw / 2);
          const kleur = s.kleurVan ? s.kleurVan(v) : s.kleur;
          let d;
          if (v >= 0) d = `M${xa},${y0}V${yv + rr}Q${xa},${yv} ${xa + rr},${yv}H${xa + bw - rr}Q${xa + bw},${yv} ${xa + bw},${yv + rr}V${y0}Z`;
          else d = `M${xa},${y0}V${yv - rr}Q${xa},${yv} ${xa + rr},${yv}H${xa + bw - rr}Q${xa + bw},${yv} ${xa + bw},${yv - rr}V${y0}Z`;
          const p = el('path', { d, fill: kleur }, svg);
          const hit = el('rect', { x: xa - 2, y: Math.min(y0, yv) - 4, width: bw + 4, height: Math.max(h, 2) + 8, fill: 'transparent', tabindex: '0' }, svg);
          const toon = ev => {
            p.setAttribute('fill-opacity', '0.8');
            const r = hit.getBoundingClientRect();
            toonTip(ev && ev.clientX != null ? ev.clientX : r.right, ev && ev.clientY != null ? ev.clientY : r.top,
              o.tipKop ? o.tipKop[i] : c,
              o.series.filter(z => z.waarden[i] != null).map(z => ({ naam: z.naam, kleur: z.kleurVan ? z.kleurVan(z.waarden[i]) : z.kleur, waarde: fmt(z.waarden[i]), vlak: true })));
          };
          const weg = () => { p.removeAttribute('fill-opacity'); verbergTip(); };
          hit.addEventListener('pointermove', toon);
          hit.addEventListener('pointerleave', weg);
          hit.addEventListener('focus', () => toon());
          hit.addEventListener('blur', weg);
        });
      });
    };
    teken();
    observeer(houder, teken);
  }

  // opnieuw tekenen bij een andere breedte
  const waarnemers = new WeakMap();
  function observeer(houder, teken) {
    const oud = waarnemers.get(houder);
    if (oud) oud.disconnect();
    let breedte = houder.clientWidth, timer = null;
    const ro = new ResizeObserver(() => {
      if (Math.abs(houder.clientWidth - breedte) < 4) return;
      breedte = houder.clientWidth;
      clearTimeout(timer);
      timer = setTimeout(teken, 80);
    });
    ro.observe(houder);
    waarnemers.set(houder, ro);
  }

  window.Grafiek = { lijn, staaf, tabel, fDag, fUur, fDagUur };
})();
