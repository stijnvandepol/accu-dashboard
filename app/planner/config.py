"""Planner configuration. Defaults are the reference household (two Marstek Venus E 3.0, Frank Energie)."""

from dataclasses import dataclass, field, replace, asdict
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class AccuConfig:
    naam: str                  # logical name, e.g. 'accu-1'
    min_pct: float             # lowest allowed charge in %
    capaciteit_kwh: float = 5.12
    max_w: float = 2500
    stuur: bool = True         # False = does not take part in the plan


# (name, default, min, max): values from `overrides` are clamped to these limits.
TUNABLES = {
    'LAAG_W': (250, 100, 500),
    'ETA_LAAG_KORTING': (0.05, 0, 0.10),
    'EEN_ACCU_ONDER_W': (600, 0, 1500),
    'KOUD_STOP': (1, -5, 5),
    'MIN_MARGE': (0, 0, 0.10),
    'SLIJTAGE': (0.02, 0, 0.06),
    'VERBRUIK_FACTOR': (1, 0.6, 1.6),
    'PV_SCHAAL': (1, 0.5, 1.5),
}


@dataclass(frozen=True)
class PlannerConfig:
    # Same order as the reference script, so ties are decided the same way.
    accus: tuple = (AccuConfig('accu-2', 12), AccuConfig('accu-1', 30))
    log_accus: tuple = ('accu-1', 'accu-2')    # accu_log column groups: first group, second group
    hardware_min_pct: float = 12               # a higher minimum is a reserve and is never discharged below
    tijdzone: str = 'Europe/Amsterdam'
    lat: float = 52.1
    lon: float = 5.2
    dak_helling: float = 30
    dak_azimut: float = -30
    pv_factor_start: float = 6.75
    zekering_a: float = 25
    zekering_marge: float = 0.9
    min_laad_w: float = 300
    voorspel_uren: int = 72
    niveaus: int = 80
    soc_max: float = 100
    eta_start: float = 0.94
    verbruik_standaard_w: float = 350
    btw: float = 0.21
    terugleveropslag: float = 0.0182
    salderen_tot: str = '2027-01-01T00:00:00+01:00'
    verkopen: bool = False
    opdracht_seconden: int = 960
    stil_alarm_s: int = 900
    # tunable values (already clamped)
    laag_w: float = 250
    eta_laag_korting: float = 0.05
    een_accu_onder_w: float = 600
    koud_stop: float = 1
    min_marge: float = 0
    slijtage: float = 0.02
    verbruik_factor: float = 1
    pv_schaal: float = 1
    dag_factor: dict = field(default_factory=dict)

    @property
    def fase_max_a(self):
        return self.zekering_a * self.zekering_marge

    @property
    def salderen_tot_ms(self):
        return int(datetime.fromisoformat(self.salderen_tot).timestamp() * 1000)

    def dag_f(self, dag):
        try:
            f = float(self.dag_factor.get(dag))
        except (TypeError, ValueError):
            return 1
        return min(1.6, max(0.6, f)) if f else 1

    def met_overrides(self, overrides):
        """Applies adjusted settings (the old 'lp_config') within their limits."""
        overrides = overrides or {}
        waarden = {}
        for naam, (std, lo, hi) in TUNABLES.items():
            try:
                v = float(overrides[naam])
                ok = naam in overrides and overrides[naam] is not None and v == v and abs(v) != float('inf')
            except (KeyError, TypeError, ValueError):
                ok = False
            waarden[naam.lower()] = min(hi, max(lo, v)) if ok else std
        df = overrides.get('dagFactor')
        waarden['dag_factor'] = dict(df) if isinstance(df, dict) else {}
        return replace(self, **waarden)


def reference_household():
    return PlannerConfig()


def to_dict(cfg):
    d = asdict(cfg)
    d['accus'] = [asdict(a) if not isinstance(a, dict) else a for a in cfg.accus]
    return d


def from_dict(d):
    d = dict(d)
    d['accus'] = tuple(AccuConfig(**a) for a in d.get('accus', []))
    d['log_accus'] = tuple(d.get('log_accus', ('accu-1', 'accu-2')))
    return PlannerConfig(**d)
