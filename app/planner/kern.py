"""Planner core: a pure function from measurements, prices, weather and history to a plan and commands.

Ported from the reference script (homey/referentie/Laadplanner.js). No network, no database, no clock:
everything comes in through PlanInput, everything goes out through PlanResult.

Row layouts (kept from the reference script so history can be reused):
  accu_log: [time, price, net W, import kWh, export kWh,
             accu A %, accu A W, accu A charged, accu A discharged,
             accu B %, accu B W, accu B charged, accu B discharged]   (see PlannerConfig.log_accus)
  lp_log:   [time, net W, solar W, accu %]
  plan row: [time UTC, action, accu W (+ = charging), accu % at start, buy price EUR/kWh, net demand W, 1 = predicted price]
"""

import math
from dataclasses import dataclass, field

from .tijd import KW_MS, UUR_MS, day_str, get_tz, is_weekend, iso_min, local_hour, parse_min, r

LAAD_ACTIES = ('AUTO', 'VASTHOUDEN', 'LADEN')
DONKER_W_M2 = 5          # below this irradiance the inverter reading counts as 0
SPANNING_V = 230
LOG_REGELS = 960         # 10 days of own log


@dataclass
class Kwartierprijs:
    t: int                # start of the quarter, ms
    markt: float          # market price excl. VAT
    btw: float            # VAT over the market price
    opslag: float         # supplier markup (incl. VAT)
    belasting: float      # energy tax (incl. VAT)

    @property
    def koop(self):
        return self.markt + self.btw + self.opslag + self.belasting


@dataclass
class AccuState:
    naam: str
    soc: float | None
    w: float | None = None            # power on the grid side, + = charging
    noodstroom_w: float | None = None
    temp: float | None = None
    stil_s: float | None = None       # seconds since the accu last sent data


@dataclass
class PlanInput:
    nu: int                                   # now, ms
    config: object                            # PlannerConfig
    prijzen: list                             # list[Kwartierprijs], known prices, ascending
    voorspelling: list | None                 # [(t ms, market price EUR/kWh)] or None
    instraling: dict                          # start of hour (ms) -> W/m2 on the roof plane
    accu_log: list
    lp_log: list
    accus: list                               # list[AccuState]
    net_w: float | None
    fasen_a: list                             # currents per phase
    pv_w: float                               # measured solar power now
    vorige_opdrachten: dict = field(default_factory=dict)   # accu name -> last action


@dataclass
class Opdracht:
    naam: str
    actie: str            # AUTO, VASTHOUDEN, LADEN, ONTLADEN
    vermogen_w: float
    reden: str = ''


@dataclass
class PlanResult:
    regels: list
    actie: str
    opdrachten: list
    meldingen: list
    soc: float
    pv_factor: float
    eta: float
    eta_tekst: str
    n_kal: int
    n_bekend: int
    kosten: dict
    verbruik_w: list           # per plan row: predicted consumption W
    pv_w: list                 # per plan row: predicted solar W
    profiel: dict
    pv_nu: float
    lp_log: list
    vorige_opdrachten: dict


def _slots(inp, kw_start):
    """Consecutive quarters from now: known prices first, then predicted ones."""
    cfg = inp.config
    prijs = {}
    for x in inp.prijzen:
        koop = x.koop
        verkoop = koop if x.t < cfg.salderen_tot_ms else x.markt + cfg.terugleveropslag
        prijs[x.t] = (koop, verkoop)
    slots = []
    t = kw_start
    while t in prijs:
        slots.append({'t': t, 'koop': prijs[t][0], 'verkoop': prijs[t][1], 'vsp': 0})
        t += KW_MS
    n_bekend = len(slots)
    if n_bekend < 4:
        return None, n_bekend
    if inp.voorspelling and inp.prijzen:
        laatste = inp.prijzen[-1]
        opslag = laatste.opslag + laatste.belasting
        markt = dict(inp.voorspelling)
        eind = kw_start + cfg.voorspel_uren * UUR_MS
        t = slots[-1]['t'] + KW_MS
        while t < eind and markt.get(t) is not None:
            koop = markt[t] * (1 + cfg.btw) + opslag
            verkoop = koop if t < cfg.salderen_tot_ms else markt[t] + cfg.terugleveropslag
            slots.append({'t': t, 'koop': koop, 'verkoop': verkoop, 'vsp': 1})
            t += KW_MS
    return slots, n_bekend


def make_plan(inp):
    """Returns a PlanResult, or raises PlanError when no plan can be made (caller falls back to AUTO)."""
    cfg = inp.config
    tz = get_tz(cfg.tijdzone)
    kw_start = inp.nu // KW_MS * KW_MS
    meldingen = []

    # 1. prices
    slots, n_bekend = _slots(inp, kw_start)
    if slots is None:
        raise PlanError('geen prijzen beschikbaar')
    n = len(slots)

    # 2. measurements
    config_accus = {a.naam: a for a in cfg.accus}
    state = {a.naam: a for a in inp.accus}
    actief = [a for a in cfg.accus if a.stuur]
    mee = [(a, state[a.naam]) for a in actief if a.naam in state and state[a.naam].soc is not None]
    if not mee:
        raise PlanError('accuniveau onbekend, geen verbinding met de accu')
    cap_tot = sum(a.capaciteit_kwh for a, _ in mee)
    soc = r(sum(s.soc for _, s in mee) / len(mee), 0)
    p1_w = inp.net_w
    pv_w = inp.pv_w or 0

    lp_log = list(inp.lp_log or [])
    lp_tijd = iso_min(kw_start)
    if lp_log and lp_log[-1][0] == lp_tijd:
        lp_log.pop()
    lp_log.append([lp_tijd, p1_w, pv_w, soc])
    lp_log = lp_log[-LOG_REGELS:]

    # 3. solar forecast, calibrated on the own log
    gti = inp.instraling or {}

    def gti_op(t):
        g = gti.get(t // UUR_MS * UUR_MS)
        return 0 if g is None else g

    pv_factor, som_pv, som_gti, n_kal = cfg.pv_factor_start, 0, 0, 0
    for rij in lp_log:
        g = gti_op(parse_min(rij[0]))
        if g > 50 and rij[2] is not None:
            som_pv += rij[2]
            som_gti += g
            n_kal += 1
    if n_kal >= 12 and som_gti > 0:
        pv_factor = min(12, max(2, som_pv / som_gti))

    def pv_kwh(t):
        return gti_op(t) * pv_factor / 1000 * 0.25

    pv_nu = 0 if (gti and gti_op(inp.nu) < DONKER_W_M2) else pv_w

    # 4. efficiency and consumption pattern from accu_log
    eta_laden = eta_ontladen = cfg.eta_start
    eta_tekst = 'startwaarde'
    alog = inp.accu_log or []
    gel = ontl = d_e = 0
    for naam, (cs, cg, co) in zip(cfg.log_accus, [(5, 7, 8), (9, 11, 12)]):
        rijen = [x for x in alog if x[cs] is not None and x[cg] is not None and x[co] is not None]
        if len(rijen) < 2:
            continue
        a, b = rijen[0], rijen[-1]
        if b[cg] < a[cg] or b[co] < a[co]:
            continue            # counter was reset
        gel += b[cg] - a[cg]
        ontl += b[co] - a[co]
        d_e += (b[cs] - a[cs]) / 100 * config_accus[naam].capaciteit_kwh
    if gel > 15 and ontl > 5:
        eta = min(0.97, max(0.86, (d_e + math.sqrt(d_e * d_e + 4 * gel * ontl)) / (2 * gel)))
        eta_laden = eta_ontladen = eta
        eta_tekst = f'geleerd uit {r(gel, 0):g} kWh geladen'

    som, cnt = [0.0] * 24, [0] * 24
    som_d = [[0.0] * 24, [0.0] * 24]
    cnt_d = [[0] * 24, [0] * 24]
    for i in range(1, len(alog)):
        a, b = alog[i - 1], alog[i]
        ta, tb = parse_min(a[0]), parse_min(b[0])
        dt_u = (tb - ta) / UUR_MS
        if dt_u < 0.15 or dt_u > 0.4:
            continue
        if any(a[k] is None or b[k] is None for k in (3, 4, 7, 8, 11, 12)):
            continue
        net = (b[3] - a[3]) - (b[4] - a[4])
        accu_uit = (b[8] - a[8]) - (b[7] - a[7]) + (b[12] - a[12]) - (b[11] - a[11])
        bruto = net + accu_uit + gti_op(ta) * pv_factor / 1000 * dt_u
        if bruto < -0.5 or bruto > 5:
            continue            # measurement error
        u, wk = local_hour(ta, tz), is_weekend(ta, tz)
        som[u] += max(0, bruto) / dt_u
        cnt[u] += 1
        som_d[wk][u] += max(0, bruto) / dt_u
        cnt_d[wk][u] += 1

    def verbruik_kw(u, wk):
        if cnt_d[wk][u] >= 4:
            return som_d[wk][u] / cnt_d[wk][u]
        if cnt[u] >= 3:
            return som[u] / cnt[u]
        return cfg.verbruik_standaard_w / 1000

    for s in slots:
        s['verbruik'] = verbruik_kw(local_hour(s['t'], tz), is_weekend(s['t'], tz)) * 0.25 * cfg.verbruik_factor * cfg.dag_f(day_str(s['t'], tz))
        s['pv'] = pv_kwh(s['t']) * cfg.pv_schaal
        s['net'] = s['verbruik'] - s['pv']
    if p1_w is not None:
        slots[0]['pv'] = max(slots[0]['pv'], pv_nu / 1000 * 0.25)
        slots[0]['net'] = slots[0]['verbruik'] - slots[0]['pv']

    # 5. optimisation (dynamic programming over energy levels)
    e_min = sum(a.capaciteit_kwh * a.min_pct / 100 for a, _ in mee)
    e_max = cap_tot * cfg.soc_max / 100
    niveaus = cfg.niveaus
    stap_e = (e_max - e_min) / niveaus
    p_kw = sum(a.max_w for a, _ in mee) / 1000 * 0.25
    acties = list(LAAD_ACTIES) + (['VERKOPEN'] if cfg.verkopen else [])
    laag_w, korting, een_accu = cfg.laag_w, cfg.eta_laag_korting, cfg.een_accu_onder_w
    slijtage, marge = cfg.slijtage, cfg.min_marge
    n_mee = len(mee)

    def kosten(s, grid):
        return grid * s['koop'] if grid >= 0 else grid * s['verkoop']

    def stap(s, e, actie):
        """One quarter: returns (new energy, cost, accu W (+ = charging), calculation penalty)."""
        grid, e2, ontl, p_w, straf = s['net'], e, 0, 0, 0
        if actie == 'AUTO':
            w = abs(s['net']) * 4000
            per_accu = w / (1 if w < een_accu else n_mee)
            kort = korting if per_accu < laag_w else 0
            e_o, e_l = eta_ontladen - kort, eta_laden - kort
            if s['net'] > 0:
                ontl = min(s['net'], p_kw, (e - e_min) * e_o)
                e2 = e - ontl / e_o
                grid = s['net'] - ontl
                p_w = -ontl * 4000
            else:
                c = min(-s['net'], p_kw, (e_max - e) / e_l)
                e2 = e + c * e_l
                grid = s['net'] + c
                p_w = c * 4000
        elif actie == 'LADEN':
            c = min(p_kw, (e_max - e) / eta_laden)
            e2 = e + c * eta_laden
            grid = s['net'] + c
            p_w = c * 4000
            straf = marge * max(0, min(c, grid))      # only the part that really comes from the grid
        elif actie == 'VERKOPEN':
            ontl = min(p_kw, (e - e_min) * eta_ontladen)
            e2 = e - ontl / eta_ontladen
            grid = s['net'] - ontl
            p_w = -ontl * 4000
        return min(e_max, max(e_min, e2)), kosten(s, grid) + slijtage * ontl + straf, p_w, straf

    eind_prijs = min(s['koop'] for s in slots)

    def restwaarde(e):
        return (e - e_min) * eta_ontladen * eind_prijs

    def interp(w, e):
        x = (e - e_min) / stap_e
        i = min(niveaus - 1, max(0, math.floor(x)))
        f = x - i
        return w[i] * (1 - f) + w[i + 1] * f

    tabellen = [None] * (n + 1)
    tabellen[n] = [-restwaarde(e_min + l * stap_e) for l in range(niveaus + 1)]
    for t in range(n - 1, -1, -1):
        s, volgende = slots[t], tabellen[t + 1]
        w = []
        for l in range(niveaus + 1):
            e = e_min + l * stap_e
            best = math.inf
            for a in acties:
                st = stap(s, e, a)
                k = st[1] + interp(volgende, st[0])
                if k < best - 1e-9:
                    best = k
            w.append(best)
        tabellen[t] = w

    e = min(e_max, max(e_min, sum(a.capaciteit_kwh * max(a.min_pct, s.soc) / 100 for a, s in mee)))
    regels, verbruik_w, pv_pred_w = [], [], []
    k_plan = k_zonder = k_auto = 0
    e_auto = e
    for t in range(n):
        s = slots[t]
        best, keuze, uit = math.inf, None, None
        for a in acties:
            st = stap(s, e, a)
            k = st[1] + interp(tabellen[t + 1], st[0])
            if k < best - 1e-9:
                best, keuze, uit = k, a, st
        if keuze == 'LADEN' and uit[2] < 50:
            keuze = 'VASTHOUDEN'                      # accu is already full
        regels.append([iso_min(s['t']), keuze, round_half_up(uit[2]), r(e / cap_tot * 100, 0), r(s['koop'], 4),
                       round_half_up(s['net'] * 4000), s['vsp']])
        verbruik_w.append(round_half_up(s['verbruik'] * 4000))
        pv_pred_w.append(round_half_up(s['pv'] * 4000))
        k_plan += uit[1] - uit[3]
        e = uit[0]
        k_zonder += kosten(s, s['net'])
        sa = stap(s, e_auto, 'AUTO')
        k_auto += sa[1]
        e_auto = sa[0]
    k_plan -= restwaarde(e)
    k_auto -= restwaarde(e_auto)

    # 6. commands for the running quarter
    actie_nu = regels[0][1]
    vorige = dict(inp.vorige_opdrachten or {})
    opdrachten = []
    ongrid = lambda s: s.w or 0                       # + = charging
    vraag_nu = slots[0]['net'] * 4000 if p1_w is None else p1_w - sum(ongrid(s) for _, s in mee)
    i_max = max([abs(x or 0) for x in (inp.fasen_a or [])] or [0])
    ruimte_w = lambda s: math.floor(((cfg.fase_max_a - i_max) * SPANNING_V + max(0, ongrid(s))) / 50) * 50

    solo = None
    if actie_nu == 'AUTO' and n_mee > 1 and abs(vraag_nu) < een_accu:
        if vraag_nu > 0:
            kan = [(a, s) for a, s in mee if s.soc > a.min_pct + 1]
            beter = lambda a, s, xa, xs: (s.soc - a.min_pct) > (xs.soc - xa.min_pct)
        else:
            kan = [(a, s) for a, s in mee if s.soc < cfg.soc_max]
            beter = lambda a, s, xa, xs: s.soc < xs.soc
        if kan:
            solo = kan[0]
            for a, s in kan[1:]:
                if beter(a, s, solo[0], solo[1]):
                    solo = (a, s)

    for a, s in mee:
        if s.stil_s is not None and s.stil_s > cfg.stil_alarm_s:
            meldingen.append(f'{a.naam} stuurt geen data meer, controleer de verbinding met de accu')
        elif vorige.get(a.naam) == 'LADEN' and s.soc < 97 and ongrid(s) < 200:
            meldingen.append(f'{a.naam} laadt niet terwijl dat wel de opdracht was')

    for a, s in mee:
        act, p_laad, noot = actie_nu, a.max_w, ''
        if a.min_pct > cfg.hardware_min_pct and s.soc <= a.min_pct and (
                act == 'VERKOPEN' or (act == 'AUTO' and slots[0]['net'] > 0)):
            act = 'VASTHOUDEN'                        # keep the reserve (e.g. for the emergency output)
        if act == 'AUTO' and solo and solo[0] is not a:
            act, noot = 'VASTHOUDEN', ' (andere accu regelt)'
        if act == 'LADEN':
            p_laad = min(a.max_w, ruimte_w(s))
            if s.temp is not None and s.temp < cfg.koud_stop:
                act, noot = 'VASTHOUDEN', f' (te koud om te laden: {s.temp:g} C)'
            elif p_laad < cfg.min_laad_w:
                act, noot = 'VASTHOUDEN', f' (geen ruimte op de zekering, {r(i_max, 1):g} A)'
            elif p_laad < a.max_w:
                noot = f' {p_laad:g} W (zekering, {r(i_max, 1):g} A)'
        if act == 'LADEN':
            opdrachten.append(Opdracht(a.naam, 'LADEN', p_laad, noot.strip()))
        elif act == 'VERKOPEN':
            opdrachten.append(Opdracht(a.naam, 'ONTLADEN', a.max_w, noot.strip()))
        elif act == 'VASTHOUDEN':
            opdrachten.append(Opdracht(a.naam, 'VASTHOUDEN', 0, noot.strip()))
        else:
            opdrachten.append(Opdracht(a.naam, 'AUTO', 0, noot.strip()))
        vorige[a.naam] = act

    for a in cfg.accus:             # a reserve accu that does not take part must not drain while others charge
        s = state.get(a.naam)
        if not a.stuur and s and actie_nu == 'LADEN' and s.w is not None and s.w < -200:
            meldingen.append(f'LET OP: {a.naam} ontlaadt {round_half_up(-s.w)} W terwijl de andere accu laadt')

    profiel = {'werkdag': [verbruik_kw(u, 0) for u in range(24)], 'weekend': [verbruik_kw(u, 1) for u in range(24)]}
    return PlanResult(
        regels=regels, actie=actie_nu, opdrachten=opdrachten, meldingen=meldingen, soc=soc, pv_factor=pv_factor,
        eta=eta_laden, eta_tekst=eta_tekst, n_kal=n_kal, n_bekend=n_bekend,
        kosten={'zonder': r(k_zonder, 2), 'auto': r(k_auto, 2), 'plan': r(k_plan, 2)},
        verbruik_w=verbruik_w, pv_w=pv_pred_w, profiel=profiel, pv_nu=pv_nu, lp_log=lp_log, vorige_opdrachten=vorige)


class PlanError(Exception):
    """No plan possible; the caller falls back to AUTO (accus regulate to zero on the meter)."""


def round_half_up(x):
    return math.floor(x + 0.5)
