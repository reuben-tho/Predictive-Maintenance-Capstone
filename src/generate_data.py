#!/usr/bin/env python3
"""
Smart Power Plant Predictive Maintenance Platform
Synthetic data generator (Phase 1)

Simulates two fictional power stations (a combined-cycle station and a thermal
station) with 27 assets across 7 generating units, and writes four
interconnected raw data sources plus an asset registry:

    data/raw/asset_registry.csv              asset master data (reference)
    data/raw/failure_mode_catalog.csv        failure-mode reference list
    data/raw/scada_sensor_readings.csv       1. IoT / SCADA sensors (hourly)
    data/raw/maintenance_work_orders.csv     2. Maintenance logs (CMMS export)
    data/raw/production_daily.csv            3. Production data (unit x day)
    data/raw/quality_reliability_reports.csv 4. Power quality + oil/insulation tests

and an answer key that must NOT be used as model input:

    data/ground_truth/failure_episodes.csv   true degradation windows per failure
    data/ground_truth/generation_manifest.json  injected data-quality flaws + stats

Physics built in
----------------
* Dispatch: base-load steam units, cycling combined-cycle GTs (weekend
  shutdowns), and peaking GTs that start on hot summer / cold winter days.
* Rotating equipment (GT, ST, generator, boiler feed pump): bearing
  temperature and shaft vibration drift upward over a 10-35 day precursor
  window before a failure (severity grows roughly quadratically), with noise
  that widens as the fault develops. Pump cavitation also drops discharge
  pressure; compressor fouling drops compressor discharge pressure.
* Generators: stator winding temperature rises with load^2, and faster under
  load when insulation or cooling is degrading; insulation tests degrade.
* Step-up transformers (GSU): top-oil and hot-spot winding temperatures follow
  the IEEE C57.91 load/ambient relationship; failing units show intermittent
  temperature spikes under high load and rising dissolved gas (DGA).
* About 15% of failures are sudden (no precursor), and about 22% of developing
  faults are caught early by condition-based maintenance (no forced outage),
  so the labels are realistic rather than perfectly separable.

Intentional data-quality flaws (for the Data Quality Report)
------------------------------------------------------------
SCADA: random nulls, sensor dropouts (blocks of nulls or -9999 sentinels),
exact and conflicting duplicate timestamps, physically impossible spikes,
a stuck (flat-lined) vibration sensor, and a bearing tag reporting in
Fahrenheit for three weeks. Work orders, production, and test reports get
inconsistent category labels, mixed date formats, missing values, duplicates,
untrimmed or lower-case IDs, and a few impossible values.

Usage
-----
    python src/generate_data.py                      # defaults below
    python src/generate_data.py --seed 7 --start 2025-01-01 --end 2026-06-30

Only numpy and pandas are required.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------
# Fleet definition
# --------------------------------------------------------------------------
PLANTS = {
    "PLT01": dict(plant_name="Northridge Combined-Cycle Station", ambient_mean=15.0, ambient_amp=11.0),
    "PLT02": dict(plant_name="Lakeshore Thermal Station", ambient_mean=10.0, ambient_amp=14.0),
}

# profile: BASE (base-load steam), CC_GT (combined-cycle gas turbine),
#          CC_ST (combined-cycle steam turbine fed by HRSGs), PEAKER (simple-cycle GT)
UNITS = [
    dict(unit_id="PLT01-U1", plant_id="PLT01", unit_name="Northridge CC Block - GT Train 1", profile="CC_GT", capacity_mw=185.0),
    dict(unit_id="PLT01-U2", plant_id="PLT01", unit_name="Northridge CC Block - GT Train 2", profile="CC_GT", capacity_mw=185.0),
    dict(unit_id="PLT01-U3", plant_id="PLT01", unit_name="Northridge CC Block - Steam Train", profile="CC_ST", capacity_mw=190.0),
    dict(unit_id="PLT02-U1", plant_id="PLT02", unit_name="Lakeshore Unit 1 (Steam)", profile="BASE", capacity_mw=350.0),
    dict(unit_id="PLT02-U2", plant_id="PLT02", unit_name="Lakeshore Unit 2 (Steam)", profile="BASE", capacity_mw=350.0),
    dict(unit_id="PLT02-U3", plant_id="PLT02", unit_name="Lakeshore Peaker GT 3", profile="PEAKER", capacity_mw=100.0),
    dict(unit_id="PLT02-U4", plant_id="PLT02", unit_name="Lakeshore Peaker GT 4", profile="PEAKER", capacity_mw=100.0),
]
UNIT_BY_ID = {u["unit_id"]: u for u in UNITS}

# (asset_id, asset_type, unit_id)
ASSETS = [
    ("GT-101", "GT", "PLT01-U1"), ("GEN-101", "GEN", "PLT01-U1"), ("GSU-101", "GSU", "PLT01-U1"),
    ("GT-102", "GT", "PLT01-U2"), ("GEN-102", "GEN", "PLT01-U2"), ("GSU-102", "GSU", "PLT01-U2"),
    ("ST-103", "ST", "PLT01-U3"), ("GEN-103", "GEN", "PLT01-U3"), ("GSU-103", "GSU", "PLT01-U3"),
    ("BFP-103A", "BFP", "PLT01-U3"), ("BFP-103B", "BFP", "PLT01-U3"),
    ("ST-201", "ST", "PLT02-U1"), ("GEN-201", "GEN", "PLT02-U1"), ("GSU-201", "GSU", "PLT02-U1"),
    ("BFP-201A", "BFP", "PLT02-U1"), ("BFP-201B", "BFP", "PLT02-U1"),
    ("ST-202", "ST", "PLT02-U2"), ("GEN-202", "GEN", "PLT02-U2"), ("GSU-202", "GSU", "PLT02-U2"),
    ("BFP-202A", "BFP", "PLT02-U2"), ("BFP-202B", "BFP", "PLT02-U2"),
    ("GT-203", "GT", "PLT02-U3"), ("GEN-203", "GEN", "PLT02-U3"), ("GSU-203", "GSU", "PLT02-U3"),
    ("GT-204", "GT", "PLT02-U4"), ("GEN-204", "GEN", "PLT02-U4"), ("GSU-204", "GSU", "PLT02-U4"),
]

ASSET_TYPE_NAMES = {
    "GT": "Gas Turbine", "ST": "Steam Turbine", "GEN": "Power Generator",
    "GSU": "Step-Up Power Transformer", "BFP": "Boiler Feed Pump",
}

# Fictional OEMs (no real brands).
OEMS = {
    "GT": [("Atlas Turbomachinery", "AT-9F"), ("Northwind Power Systems", "NW-7HA")],
    "ST": [("Atlas Turbomachinery", "AT-ST400"), ("Northwind Power Systems", "NW-D11")],
    "GEN": [("Helix Electric", "HX-324 H2-cooled"), ("Helix Electric", "HX-210 air-cooled")],
    "GSU": [("Meridian Transformers", "MT-ONAF-420"), ("Meridian Transformers", "MT-ODAF-220")],
    "BFP": [("Cascade Pump Works", "CPW-HD 6-stage"), ("Cascade Pump Works", "CPW-HD 8-stage")],
}

# Per-type reliability and cost model. Failure rates are deliberately higher
# than a real fleet so that two years of data contain enough failures for ML.
TYPE_SPECS = {
    "GT":  dict(fail_rate=1.1, repair_h=(48, 240), pm_cost=(3e3, 15e3),
                po_cost=(8e5, 2.5e6), cbm_cost=(6e4, 2.5e5), fo_cost=(4e5, 2.5e6), criticality="A", iso_group="Group 1 (large, >300 kW)"),
    "ST":  dict(fail_rate=0.8, repair_h=(72, 400), pm_cost=(3e3, 12e3),
                po_cost=(6e5, 2.0e6), cbm_cost=(5e4, 2.0e5), fo_cost=(5e5, 3.0e6), criticality="A", iso_group="Group 1 (large, >300 kW)"),
    "GEN": dict(fail_rate=0.7, repair_h=(72, 500), pm_cost=(2e3, 8e3),
                po_cost=(1.5e5, 6e5), cbm_cost=(3e4, 1.5e5), fo_cost=(3e5, 2.5e6), criticality="A", iso_group="Group 1 (large, >300 kW)"),
    "GSU": dict(fail_rate=0.55, repair_h=(120, 720), pm_cost=(1.5e3, 6e3),
                po_cost=(4e4, 1.5e5), cbm_cost=(2e4, 1.2e5), fo_cost=(8e5, 4.0e6), criticality="A", iso_group="n/a (static equipment)"),
    "BFP": dict(fail_rate=1.4, repair_h=(24, 120), pm_cost=(1e3, 5e3),
                po_cost=(6e4, 2.0e5), cbm_cost=(1e4, 6e4), fo_cost=(8e4, 4.0e5), criticality="B", iso_group="Group 3 (pump, separate driver)"),
}

# Failure modes and their signal effects at full severity (s = 1).
#   bearing / winding / oil : degrees C added (load-weighted, see simulate_sensors)
#   vib                     : mm/s added
#   pressure                : fractional change of process pressure
#   thd / vdev              : added % THD / % voltage deviation at the unit POI
#   dga / c2h2              : ppm added to total dissolved combustible gas / acetylene
#   ins                     : fractional loss of insulation resistance
#   spikes                  : intermittent temperature spikes under load
FAILURE_MODES = {
    "GT": [
        ("GT_BRG_WEAR", "Journal bearing wear", "Bearing", "Journal bearing pads", dict(bearing=28, vib=6.5)),
        ("GT_ROTOR_IMB", "Rotor imbalance / blade damage", "Rotor", "Compressor blade row", dict(vib=9.0, bearing=8)),
        ("GT_COMP_FOUL", "Compressor fouling / degradation", "Compressor", "Inlet guide vanes & compressor wash", dict(pressure=-0.18, bearing=6, vib=2.5)),
    ],
    "ST": [
        ("ST_BRG_WEAR", "Journal / thrust bearing wear", "Bearing", "Thrust bearing assembly", dict(bearing=26, vib=6.0)),
        ("ST_MISALIGN", "Shaft misalignment", "Shaft / Coupling", "Coupling & alignment shims", dict(vib=8.5, bearing=12)),
        ("ST_BLADE_EROS", "LP blade erosion", "Blading", "Last-stage LP blades", dict(pressure=-0.10, vib=4.5)),
    ],
    "GEN": [
        ("GEN_STATOR_INS", "Stator winding insulation breakdown", "Stator", "Stator bars", dict(winding=32, vib=1.0, thd=2.5, vdev=3.0, ins=0.92)),
        ("GEN_BRG_WEAR", "Generator bearing wear", "Bearing", "Generator bearing shells", dict(bearing=25, vib=6.0)),
        ("GEN_COOLING", "Stator / hydrogen cooling fault", "Cooling", "Hydrogen cooler", dict(winding=38, bearing=5)),
    ],
    "GSU": [
        ("GSU_COOLING", "Cooling system failure (fans / oil pumps)", "Cooling", "Cooling fans & oil pumps", dict(oil=28, winding=30, dga=1500, c2h2=2, spikes=1)),
        ("GSU_WINDING_INS", "Winding insulation failure", "Winding", "HV winding (rewind)", dict(winding=35, oil=10, dga=4000, c2h2=60, thd=1.5, ins=0.85, spikes=1)),
        ("GSU_BUSHING", "HV bushing deterioration", "Bushing", "HV bushings", dict(oil=6, winding=8, dga=2500, c2h2=30, vdev=2.5, thd=1.5, spikes=1)),
    ],
    "BFP": [
        ("BFP_BRG_WEAR", "Pump bearing wear", "Bearing", "Radial bearings", dict(bearing=24, vib=6.0)),
        ("BFP_CAVITATION", "Cavitation / impeller wear", "Impeller", "Impeller & wear rings", dict(pressure=-0.15, vib=7.0)),
        ("BFP_SEAL", "Mechanical seal failure", "Seal", "Mechanical seal cartridge", dict(bearing=12, vib=3.5, pressure=-0.05)),
    ],
}
MODE_LOOKUP = {m[0]: (atype, m) for atype, modes in FAILURE_MODES.items() for m in modes}

LABOR_RATE_USD = 95.0
DISPATCH_PENALTY_USD_PER_MWH = (35.0, 60.0)
SENTINEL = -9999.0
SENSOR_COLS = ["load_mw", "rpm", "bearing_temp_c", "shaft_vibration_mm_s", "winding_temp_c",
               "top_oil_temp_c", "process_pressure_bar", "ambient_temp_c"]


@dataclass
class Timeline:
    start: pd.Timestamp
    hours: pd.DatetimeIndex

    @property
    def n(self) -> int:
        return len(self.hours)

    @property
    def n_days(self) -> int:
        return self.n // 24

    def ts(self, h: int) -> pd.Timestamp:
        return self.start + pd.Timedelta(hours=int(h))


def ewm(x: np.ndarray, alpha: float) -> np.ndarray:
    """First-order lag (thermal inertia)."""
    return pd.Series(x).ewm(alpha=alpha, adjust=False).mean().to_numpy()


def mask_from_windows(n: int, windows) -> np.ndarray:
    m = np.zeros(n, dtype=bool)
    for a, b in windows:
        m[max(a, 0):min(b, n)] = True
    return m


# --------------------------------------------------------------------------
# Environment and dispatch
# --------------------------------------------------------------------------
def build_ambient(tl: Timeline, rng) -> dict[str, np.ndarray]:
    doy = tl.hours.dayofyear.to_numpy()
    hod = tl.hours.hour.to_numpy()
    out = {}
    for pid, p in PLANTS.items():
        seasonal = p["ambient_mean"] + p["ambient_amp"] * np.sin(2 * np.pi * (doy - 110) / 365.25)
        diurnal = 4.5 * np.sin(2 * np.pi * (hod - 9) / 24)
        weather = ewm(rng.normal(0, 1.6, tl.n), 0.04) * 5.0  # multi-day weather fronts
        out[pid] = seasonal + diurnal + weather + rng.normal(0, 0.4, tl.n)
    return out


def build_demand(tl: Timeline, rng) -> np.ndarray:
    doy = tl.hours.dayofyear.to_numpy()
    hod = tl.hours.hour.to_numpy()
    dow = tl.hours.dayofweek.to_numpy()
    seasonal = (0.14 * np.maximum(0, np.cos(2 * np.pi * (doy - 200) / 365.25))
                + 0.08 * np.maximum(0, np.cos(2 * np.pi * (doy - 15) / 365.25)))
    diurnal = 0.12 * (np.exp(-((hod - 18) / 3.5) ** 2) + 0.6 * np.exp(-((hod - 9) / 2.5) ** 2)) - 0.04 * (hod < 6)
    weekend = -0.07 * (dow >= 5)
    noise = ewm(rng.normal(0, 0.02, tl.n), 0.1) * 3
    return 0.62 + seasonal + diurnal + weekend + noise


def base_dispatch(unit: dict, tl: Timeline, demand: np.ndarray, rng) -> np.ndarray:
    """Load fraction (0..1) the market would dispatch, before outages."""
    n, nd = tl.n, tl.n_days
    days = tl.hours[::24]
    months = days.month.to_numpy()
    dows = days.dayofweek.to_numpy()
    shoulder = np.isin(months, [3, 4, 5, 10, 11])
    committed = np.ones(nd, dtype=bool)
    prof = unit["profile"]

    if prof == "BASE":
        lf = np.clip(0.70 + 0.9 * (demand - 0.62) + rng.normal(0, 0.02, n), 0.5, 1.0)
        d = 0
        while d < nd:  # occasional economic reserve shutdowns in shoulder months
            if shoulder[d] and rng.random() < 0.012:
                length = int(rng.integers(2, 5))
                committed[d:d + length] = False
                d += length + 20
            d += 1
    elif prof in ("CC_GT", "CC_ST"):
        lf = np.clip(0.62 + 1.0 * (demand - 0.62) + rng.normal(0, 0.025, n), 0.45, 1.0)
        for d in range(nd):  # two-shifting: weekend shutdowns in shoulder season
            if dows[d] == 5 and shoulder[d] and rng.random() < 0.4:
                committed[d:d + 2] = False
    elif prof == "PEAKER":
        lf = np.zeros(n)
        hourly_lf = np.clip(0.82 + 0.5 * (demand - 0.75) + rng.normal(0, 0.04, n), 0.6, 1.0)
        for d in range(nd):
            m, wkday = months[d], dows[d] < 5
            windows = []
            if m in (6, 7, 8, 9):
                if rng.random() < (0.85 if wkday else 0.4):
                    windows.append((int(rng.integers(12, 16)), int(rng.integers(20, 23))))
            elif m in (12, 1, 2):
                if rng.random() < (0.55 if wkday else 0.25):
                    windows += [(int(rng.integers(6, 8)), int(rng.integers(9, 11))),
                                (int(rng.integers(16, 18)), int(rng.integers(20, 22)))]
            elif rng.random() < (0.15 if wkday else 0.05):
                windows.append((int(rng.integers(15, 17)), int(rng.integers(19, 21))))
            for a, b in windows:
                lf[d * 24 + a:d * 24 + b] = hourly_lf[d * 24 + a:d * 24 + b]
        return lf
    else:
        raise ValueError(prof)
    return lf * np.repeat(committed, 24)


# --------------------------------------------------------------------------
# Outage and failure scheduling
# --------------------------------------------------------------------------
def overlaps(a0, a1, windows, buffer_h=0) -> bool:
    return any(a0 < b1 + buffer_h and b0 < a1 + buffer_h for b0, b1 in windows)


def schedule_planned_outages(tl: Timeline, rng) -> list[dict]:
    """One major planned outage per unit per calendar year, in spring or fall."""
    events = []
    by_plant: dict[str, list] = {p: [] for p in PLANTS}
    dur_days = {"BASE": (21, 35), "CC_GT": (10, 18), "CC_ST": (14, 24), "PEAKER": (7, 12)}
    years = sorted(set(tl.hours.year))
    for unit in UNITS:
        for yr in years:
            seasons = [(pd.Timestamp(yr, 3, 1), pd.Timestamp(yr, 5, 15)),
                       (pd.Timestamp(yr, 9, 10), pd.Timestamp(yr, 11, 1))]
            rng.shuffle(seasons)
            placed = False
            for s0, s1 in seasons:
                for _ in range(60):
                    dur = int(rng.integers(*dur_days[unit["profile"]])) * 24
                    start = s0 + pd.Timedelta(days=int(rng.integers(0, max((s1 - s0).days, 1))))
                    h0 = int((start - tl.start) / pd.Timedelta(hours=1))
                    h1 = h0 + dur
                    if h0 < 0 or h1 > tl.n:
                        break
                    if overlaps(h0, h1, by_plant[unit["plant_id"]], buffer_h=72):
                        continue
                    by_plant[unit["plant_id"]].append((h0, h1))
                    events.append(dict(kind="PLANNED", unit_id=unit["unit_id"], start_h=h0, end_h=h1))
                    placed = True
                    break
                if placed:
                    break
    return events


def schedule_failures(tl: Timeline, planned: list[dict], run_approx: dict[str, np.ndarray], rng) -> list[dict]:
    """Sample failure episodes per asset with precursor degradation windows."""
    years = tl.n / 8766.0
    unit_windows: dict[str, list] = {u["unit_id"]: [(e["start_h"], e["end_h"]) for e in planned if e["unit_id"] == u["unit_id"]]
                                     for u in UNITS}
    episodes = []
    for asset_id, atype, unit_id in ASSETS:
        spec = TYPE_SPECS[atype]
        n_fail = rng.poisson(spec["fail_rate"] * years)
        running = run_approx[unit_id]
        for _ in range(n_fail):
            for _try in range(80):
                sudden = rng.random() < 0.10
                lead_h = 0 if sudden else int(rng.uniform(10, 35) * 24)
                t = int(rng.integers(45 * 24, tl.n - 3 * 24))
                # failures surface while the unit is running: snap to next running hour
                run_idx = np.flatnonzero(running[t:t + 72])
                if run_idx.size == 0:
                    continue
                t = t + int(run_idx[0])
                mode = FAILURE_MODES[atype][int(rng.integers(len(FAILURE_MODES[atype])))]
                intercepted = (not sudden) and rng.random() < 0.22
                deg_start = t - lead_h
                if intercepted:
                    cbm_start = t - int(lead_h * rng.uniform(0.15, 0.40))
                    end = cbm_start + int(rng.integers(8, 49))
                else:
                    cbm_start = None
                    end = t + int(rng.integers(*spec["repair_h"]))
                if deg_start < 24 * 30 or end >= tl.n:
                    continue
                if overlaps(deg_start, end, unit_windows[unit_id], buffer_h=72):
                    continue
                unit_windows[unit_id].append((deg_start, end))
                episodes.append(dict(asset_id=asset_id, asset_type=atype, unit_id=unit_id,
                                     mode=mode, sudden=sudden, intercepted=intercepted,
                                     deg_start_h=deg_start, failure_h=t, cbm_start_h=cbm_start, end_h=end))
                break
    episodes.sort(key=lambda e: e["failure_h"])
    for i, e in enumerate(episodes, 1):
        e["episode_id"] = f"EP-{i:04d}"
    return episodes


# --------------------------------------------------------------------------
# Sensor physics
# --------------------------------------------------------------------------
def severity_and_effects(asset_id: str, n: int, episodes: list[dict]):
    """Per-hour fault severity (0..1) and accumulated signal effects for one asset."""
    sev = np.zeros(n)
    eff = {k: np.zeros(n) for k in ("bearing", "vib", "winding", "oil", "pressure", "thd", "vdev", "dga", "c2h2", "ins", "spikes")}
    for e in episodes:
        if e["asset_id"] != asset_id or e["sudden"]:
            continue
        a, t = e["deg_start_h"], e["failure_h"]
        stop = e["cbm_start_h"] if e["intercepted"] else t
        x = (np.arange(a, stop) - a) / max(t - a, 1)
        s = np.clip(x, 0, 1) ** 2.2
        sev[a:stop] = np.maximum(sev[a:stop], s)
        for k, mag in e["mode"][4].items():
            eff[k][a:stop] += mag * s
    return sev, eff


def simulate_sensors(asset_id, atype, unit, ambient, unit_lf, unit_in_outage, asset_down, sev, eff, rng):
    """Return a dict of hourly sensor arrays + operating state for one asset."""
    n = len(ambient)
    cap = unit["capacity_mw"]
    nan = np.full(n, np.nan)
    in_maint = unit_in_outage | asset_down

    if atype == "BFP":
        running = (unit_lf > 0) & ~asset_down
        lf = np.where(running, unit_lf, 0.0)
        standby = ~running & ~in_maint
    elif atype == "GSU":
        running = unit_lf > 0
        lf = np.where(running, unit_lf * 0.87, np.where(in_maint, 0.0, 0.03))  # per-unit loading of MVA rating
        standby = ~running & ~in_maint
    else:
        running = unit_lf > 0
        lf = np.where(running, unit_lf, 0.0)
        standby = ~running & ~in_maint

    state = np.where(running, "RUNNING", np.where(standby, "STANDBY", "OUTAGE")).astype(object)
    a_off = rng.normal(0, 2.0)          # asset-specific temperature offset
    v_base = {"GT": 2.2, "ST": 1.9, "GEN": 1.6, "BFP": 2.6}.get(atype, 0.0) * rng.uniform(0.85, 1.15)
    noise_scale = 1 + 2.5 * sev
    load_w = 0.3 + 0.7 * lf              # load weighting for mechanical heating
    load_w2 = 0.15 + 0.85 * lf ** 2      # I^2R weighting for electrical heating

    out = dict(rpm=nan.copy(), bearing_temp_c=nan.copy(), shaft_vibration_mm_s=nan.copy(),
               winding_temp_c=nan.copy(), top_oil_temp_c=nan.copy(), process_pressure_bar=nan.copy())

    if atype in ("GT", "ST", "GEN", "BFP"):
        if atype == "BFP":
            rpm = np.where(running, 3800 + 1900 * lf + rng.normal(0, 8, n), 0.0)
            b_target = np.where(running, ambient + 35 + 15 * lf, ambient + (3 if standby.any() else 1))
        else:
            rpm = np.where(running, 3600 + rng.normal(0, 2.0, n),
                           np.where(standby, 4 + rng.normal(0, 0.4, n), 0.0))  # turning gear when standby
            base_b = {"GT": 48, "ST": 45, "GEN": 40}[atype]
            b_target = np.where(running, ambient + base_b + 18 * lf, np.where(standby, ambient + 8, ambient + 1))
        b_target = b_target + a_off + eff["bearing"] * load_w * running
        out["rpm"] = np.maximum(rpm, 0)
        out["bearing_temp_c"] = ewm(b_target, 0.35) + rng.normal(0, 0.8, n) * noise_scale

        vib_run = v_base * (0.85 + 0.3 * lf) * rng.lognormal(0, 0.06 + 0.12 * sev, n) + eff["vib"] * (0.5 + 0.5 * lf)
        bursts = (rng.random(n) < 0.04 * sev) * rng.uniform(1, 4, n) * sev  # intermittent impacts as fault matures
        vib = np.where(running, vib_run + bursts, np.where(standby, 0.3 + rng.normal(0, 0.05, n), 0.05))
        out["shaft_vibration_mm_s"] = np.abs(vib)

    if atype == "GT":
        p = 6.0 + 11.0 * lf - 0.04 * (ambient - 15)
        out["process_pressure_bar"] = np.where(running, p * (1 + eff["pressure"]) + rng.normal(0, 0.12, n), 1.01)
    elif atype == "ST":
        rated = 165.0 if unit["profile"] == "BASE" else 125.0
        p = rated * (0.35 + 0.65 * lf) * (1 + eff["pressure"]) + rng.normal(0, 1.2, n)
        out["process_pressure_bar"] = ewm(np.where(running, p, 1.01), 0.5)
    elif atype == "BFP":
        rated = 190.0 if unit["plant_id"] == "PLT02" else 140.0
        p = rated * (0.55 + 0.45 * lf) * (1 + eff["pressure"]) + rng.normal(0, 1.5, n) * noise_scale
        out["process_pressure_bar"] = np.where(running, p, 1.01)
        w = np.where(running, ambient + 28 + 40 * lf ** 2, ambient + 2)  # motor stator temperature
        out["winding_temp_c"] = ewm(w + a_off + eff["winding"] * load_w2 * running, 0.3) + rng.normal(0, 0.7, n)

    if atype == "GEN":
        w = np.where(running, ambient + 30 + 55 * lf ** 2, np.where(standby, ambient + 4, ambient + 1))
        w = w + a_off + eff["winding"] * load_w2 * running
        out["winding_temp_c"] = ewm(w, 0.3) + rng.normal(0, 0.8, n) * noise_scale

    if atype == "GSU":
        # IEEE C57.91 top-oil rise and hot-spot gradient, then thermal lag.
        R, rated_rise_to, rated_grad = 5.0, 52.0, 26.0
        d_to = rated_rise_to * ((lf ** 2 * R + 1) / (R + 1)) ** 0.9
        d_to = np.where(in_maint, 0.0, d_to)
        top_oil = ewm(ambient + d_to + a_off + eff["oil"] * load_w2, 0.18)
        hot_spot = top_oil + ewm(rated_grad * lf ** 1.6 + eff["winding"] * load_w2, 0.6)
        # Intermittent spikes under high load as the fault matures.
        spike_p = (0.02 + 0.30 * sev) * (eff["spikes"] > 0) * (lf > 0.6)
        spikes = (rng.random(n) < spike_p) * rng.uniform(8, 22, n) * np.maximum(sev, 0.2)
        out["top_oil_temp_c"] = top_oil + 0.6 * spikes + rng.normal(0, 0.5, n)
        out["winding_temp_c"] = hot_spot + spikes + rng.normal(0, 0.7, n)

    if atype == "BFP":
        motor_mw = 6.0 if unit["plant_id"] == "PLT02" else 3.5
        load = np.where(running, motor_mw * (0.3 + 0.7 * lf ** 3) + rng.normal(0, 0.05, n), 0.0)
    else:
        load = np.where(unit_lf > 0, cap * unit_lf + rng.normal(0, 0.006 * cap, n), 0.0)

    out["load_mw"] = np.maximum(load, 0.0)
    out["ambient_temp_c"] = ambient + rng.normal(0, 0.3, n)
    out["operating_state"] = state
    return out


# --------------------------------------------------------------------------
# Main simulation
# --------------------------------------------------------------------------
def simulate(start: str, end: str, seed: int):
    rng = np.random.default_rng(seed)
    hours = pd.date_range(pd.Timestamp(start), pd.Timestamp(end) + pd.Timedelta(hours=23), freq="h")
    tl = Timeline(start=hours[0], hours=hours)
    n = tl.n

    ambient = build_ambient(tl, rng)
    demand = build_demand(tl, rng)

    base = {u["unit_id"]: base_dispatch(u, tl, demand, rng) for u in UNITS if u["profile"] != "CC_ST"}
    cc_st = next(u["unit_id"] for u in UNITS if u["profile"] == "CC_ST")
    cc_gts = [u["unit_id"] for u in UNITS if u["profile"] == "CC_GT"]
    run_approx = {k: v > 0 for k, v in base.items()}
    run_approx[cc_st] = np.any([run_approx[g] for g in cc_gts], axis=0)

    planned = schedule_planned_outages(tl, rng)
    episodes = schedule_failures(tl, planned, run_approx, rng)

    # Unit availability state: 0 available, 1 planned/maintenance outage, 2 forced outage.
    unit_state = {u["unit_id"]: np.zeros(n, dtype=np.int8) for u in UNITS}
    unit_cap = {u["unit_id"]: np.ones(n) for u in UNITS}  # max load fraction allowed (derates)
    asset_down = {a[0]: np.zeros(n, dtype=bool) for a in ASSETS}
    for e in planned:
        unit_state[e["unit_id"]][e["start_h"]:e["end_h"]] = 1
        unit_cap[e["unit_id"]][e["start_h"]:e["end_h"]] = 0.0
    for e in episodes:
        uid = e["unit_id"]
        a, b = (e["cbm_start_h"], e["end_h"]) if e["intercepted"] else (e["failure_h"], e["end_h"])
        asset_down[e["asset_id"]][a:b] = True
        e["outage_window"] = (a, b)
        if e["asset_type"] == "BFP":
            unit_cap[uid][a:b] = np.minimum(unit_cap[uid][a:b], 0.6)  # one pump left: derate
        else:
            unit_state[uid][a:b] = 1 if e["intercepted"] else 2
            unit_cap[uid][a:b] = 0.0

    unit_lf, unit_base_lf = {}, {}
    for uid, lf in base.items():
        unit_base_lf[uid] = lf
        unit_lf[uid] = np.minimum(lf, unit_cap[uid])
    st_base = (unit_lf[cc_gts[0]] + unit_lf[cc_gts[1]]) / 2
    st_base = np.where(st_base > 0, np.clip(st_base * 1.15, 0.3, 1.0), 0.0)
    unit_base_lf[cc_st] = st_base
    unit_lf[cc_st] = np.minimum(st_base, unit_cap[cc_st])

    # ---------------- SCADA ----------------
    sensors, sev_by_asset, eff_by_asset = {}, {}, {}
    for asset_id, atype, uid in ASSETS:
        unit = UNIT_BY_ID[uid]
        sev, eff = severity_and_effects(asset_id, n, episodes)
        sev_by_asset[asset_id], eff_by_asset[asset_id] = sev, eff
        sensors[asset_id] = simulate_sensors(asset_id, atype, unit, ambient[unit["plant_id"]], unit_lf[uid],
                                             unit_state[uid] > 0, asset_down[asset_id], sev, eff, rng)

    return dict(tl=tl, rng=rng, ambient=ambient, planned=planned, episodes=episodes, unit_state=unit_state,
                unit_cap=unit_cap, unit_lf=unit_lf, unit_base_lf=unit_base_lf, sensors=sensors,
                sev=sev_by_asset, eff=eff_by_asset)


def build_registry(rng) -> pd.DataFrame:
    rows = []
    for asset_id, atype, uid in ASSETS:
        unit = UNIT_BY_ID[uid]
        oem, model = OEMS[atype][int(rng.integers(len(OEMS[atype])))]
        if atype in ("GT", "ST", "GEN"):
            rating, rating_unit = unit["capacity_mw"], "MW"
        elif atype == "GSU":
            rating, rating_unit = round(unit["capacity_mw"] * 1.15, 0), "MVA"
        else:
            rating, rating_unit = (6.0 if unit["plant_id"] == "PLT02" else 3.5), "MW (motor)"
        commission = pd.Timestamp(2001 if unit["plant_id"] == "PLT02" else 2012, 1, 1) + pd.Timedelta(days=int(rng.integers(0, 2200)))
        rows.append(dict(
            asset_id=asset_id, asset_name=f"{unit['unit_name']} - {ASSET_TYPE_NAMES[atype]}" + (f" {asset_id[-1]}" if atype == "BFP" else ""),
            asset_type=atype, asset_type_name=ASSET_TYPE_NAMES[atype], plant_id=unit["plant_id"],
            plant_name=PLANTS[unit["plant_id"]]["plant_name"], unit_id=uid, unit_name=unit["unit_name"],
            dispatch_profile=unit["profile"], unit_capacity_mw=unit["capacity_mw"], manufacturer=oem, model=model,
            nameplate_rating=rating, nameplate_unit=rating_unit,
            rated_speed_rpm={"GT": 3600, "ST": 3600, "GEN": 3600, "BFP": 5700}.get(atype),
            pressure_tag={"GT": "Compressor discharge pressure", "ST": "Main steam pressure", "BFP": "Pump discharge pressure"}.get(atype),
            commission_date=commission.date().isoformat(), criticality=TYPE_SPECS[atype]["criticality"],
            iso_10816_group=TYPE_SPECS[atype]["iso_group"],
        ))
    df = pd.DataFrame(rows)
    df["rated_speed_rpm"] = df["rated_speed_rpm"].astype("Int64")
    df.loc[df.asset_id == "BFP-202B", "manufacturer"] = None  # missing master data
    return df


def build_failure_catalog() -> pd.DataFrame:
    rows = []
    for atype, modes in FAILURE_MODES.items():
        for code, desc, comp, part, effects in modes:
            signals = sorted(k for k in effects if k != "spikes")
            rows.append(dict(failure_mode_code=code, failure_mode_desc=desc, asset_type=atype,
                             component=comp, typical_replacement=part, leading_signals="|".join(signals)))
    return pd.DataFrame(rows)


def build_scada(sim) -> pd.DataFrame:
    tl = sim["tl"]
    ts = tl.hours.strftime("%Y-%m-%d %H:%M:%S")
    frames = []
    for asset_id, atype, uid in ASSETS:
        s = sim["sensors"][asset_id]
        df = pd.DataFrame({"asset_id": asset_id, "reading_ts": ts, "operating_state": s["operating_state"]})
        for c in SENSOR_COLS:
            df[c] = np.round(s[c], 2)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


def sum_lost_mwh(uid, a, b, cap_limit, sim) -> float:
    base = sim["unit_base_lf"][uid][a:b]
    return float(np.sum(base - np.minimum(base, cap_limit)) * UNIT_BY_ID[uid]["capacity_mw"])


def build_work_orders(sim, rng) -> pd.DataFrame:
    tl = sim["tl"]
    rows = []

    def add(asset_id, wo_type, priority, reported_h, start_h, end_h, cost_rng, mode=None, outage_id=None,
            mwh_lost=0.0, penalty=0.0, description="", episode_id=None):
        atype = next(a[1] for a in ASSETS if a[0] == asset_id)
        total = float(rng.uniform(*cost_rng))
        labor_share = rng.uniform(0.25, 0.45)
        dur = end_h - start_h
        crew = int(rng.integers(2, 9))
        rows.append(dict(
            asset_id=asset_id, unit_id=next(a[2] for a in ASSETS if a[0] == asset_id), wo_type=wo_type, priority=priority,
            outage_id=outage_id, failure_mode_code=mode[0] if mode else None,
            component_replaced=mode[3] if mode else None, description=description,
            reported_ts=tl.ts(reported_h), start_ts=tl.ts(start_h), end_ts=tl.ts(end_h),
            repair_duration_hrs=float(dur), crew_size=crew, labor_hours=round(dur * crew * rng.uniform(0.4, 0.8), 1),
            labor_cost_usd=round(total * labor_share, 2), parts_cost_usd=round(total * (1 - labor_share), 2),
            total_cost_usd=round(total, 2), mwh_lost=round(mwh_lost, 1), dispatch_penalty_usd=round(penalty, 2),
            status="COMPLETED", asset_type=atype, _episode_id=episode_id,
        ))

    # Major planned outages: one WO per asset in the unit, lost MWh split evenly.
    for i, e in enumerate(sim["planned"], 1):
        uid = e["unit_id"]
        unit_assets = [a for a in ASSETS if a[2] == uid]
        lost = sum_lost_mwh(uid, e["start_h"], e["end_h"], 0.0, sim) / len(unit_assets)
        oid = f"PO-{uid}-{tl.ts(e['start_h']).year}"
        for asset_id, atype, _ in unit_assets:
            add(asset_id, "PLANNED_OUTAGE", "P3", e["start_h"] - int(rng.integers(60, 121)) * 24, e["start_h"],
                e["end_h"], TYPE_SPECS[atype]["po_cost"], outage_id=oid, mwh_lost=lost,
                description=f"Major planned overhaul ({ASSET_TYPE_NAMES[atype]})")

    # Failures and condition-based interventions.
    for e in sim["episodes"]:
        atype, uid, mode = e["asset_type"], e["unit_id"], e["mode"]
        a, b = e["outage_window"]
        cap_limit = 0.6 if atype == "BFP" else 0.0
        lost = sum_lost_mwh(uid, a, b, cap_limit, sim)
        if e["intercepted"]:
            flagged = max(e["deg_start_h"], a - int(rng.integers(24, 120)))
            add(e["asset_id"], "CONDITION_BASED", "P2", flagged, a, b, TYPE_SPECS[atype]["cbm_cost"], mode=mode,
                outage_id=f"MO-{e['episode_id']}", mwh_lost=lost,
                description=f"Condition-based repair: {mode[1].lower()} detected", episode_id=e["episode_id"])
        else:
            start = e["failure_h"] + int(rng.integers(1, 7))
            penalty = lost * rng.uniform(*DISPATCH_PENALTY_USD_PER_MWH)
            add(e["asset_id"], "FORCED_OUTAGE", "P1", e["failure_h"], start, b, TYPE_SPECS[atype]["fo_cost"], mode=mode,
                outage_id=f"FO-{e['episode_id']}", mwh_lost=lost, penalty=penalty,
                description=f"Forced outage / trip: {mode[1].lower()}", episode_id=e["episode_id"])

    # Routine preventive maintenance (no outage) roughly every quarter.
    for asset_id, atype, uid in ASSETS:
        h = int(rng.integers(0, 90 * 24))
        while h < tl.n - 24:
            dur = int(rng.integers(4, 13))
            if sim["unit_state"][uid][h:h + dur].max() == 0:
                add(asset_id, "PREVENTIVE", "P4", h - int(rng.integers(7, 30)) * 24, h, h + dur,
                    TYPE_SPECS[atype]["pm_cost"], description="Routine PM: inspection, lubrication, calibration")
            h += int(rng.integers(80, 101)) * 24

    df = pd.DataFrame(rows)
    df["reported_ts"] = df["reported_ts"].clip(lower=tl.start - pd.Timedelta(days=150))
    df = df.sort_values(["reported_ts", "asset_id"]).reset_index(drop=True)
    df.insert(0, "work_order_id", [f"WO-{ts.year}-{i:05d}" for i, ts in enumerate(df["reported_ts"], 1)])
    return df


def build_production(sim) -> pd.DataFrame:
    tl = sim["tl"]
    days = tl.hours[::24]
    rows = []
    for u in UNITS:
        uid, cap = u["unit_id"], u["capacity_mw"]
        lf = sim["unit_lf"][uid].reshape(-1, 24)
        state = sim["unit_state"][uid].reshape(-1, 24)
        derate = (sim["unit_cap"][uid] < 1.0).reshape(-1, 24) & (state == 0)
        mw = lf * cap
        running = lf > 0
        prev = np.concatenate([[False], (sim["unit_lf"][uid] > 0)[:-1]]).reshape(-1, 24)
        starts = (running & ~prev).sum(axis=1)
        prev_mw = np.concatenate([[0.0], sim["unit_lf"][uid][:-1] * cap]).reshape(-1, 24)
        ramps = ((np.abs(mw - prev_mw) > 0.15 * cap) & running & prev).sum(axis=1)
        po = (state == 1).sum(axis=1)
        fo = (state == 2).sum(axis=1)
        avail = 24 - po - fo
        svc = running.sum(axis=1)
        for d in range(tl.n_days):
            rows.append(dict(
                production_date=days[d].date().isoformat(), unit_id=uid, plant_id=u["plant_id"],
                net_capacity_mw=cap, mwh_generated=round(float(mw[d].sum()), 1),
                service_hours=int(svc[d]), available_hours=int(avail[d]), reserve_shutdown_hours=int(avail[d] - svc[d]),
                planned_outage_hours=int(po[d]), forced_outage_hours=int(fo[d]), derated_hours=int(derate[d].sum()),
                unit_starts=int(starts[d]), load_cycles=int(starts[d] + ramps[d]),
            ))
    return pd.DataFrame(rows)


def build_quality(sim, rng) -> pd.DataFrame:
    tl = sim["tl"]
    days = tl.hours[::24]
    rows = []
    unit_assets = {u["unit_id"]: [a for a in ASSETS if a[2] == u["unit_id"]] for u in UNITS}

    def daily(x):
        return x.reshape(-1, 24)

    for u in UNITS:
        uid = u["unit_id"]
        gsu = next(a[0] for a in unit_assets[uid] if a[1] == "GSU")
        gen = next(a[0] for a in unit_assets[uid] if a[1] == "GEN")
        lf_d = daily(sim["unit_lf"][uid])
        ran = (lf_d > 0).sum(axis=1)
        mean_lf = np.where(ran > 0, lf_d.sum(axis=1) / np.maximum(ran, 1), 0)
        thd_eff = daily(sim["eff"][gsu]["thd"] + sim["eff"][gen]["thd"]).max(axis=1)
        vdev_eff = daily(sim["eff"][gsu]["vdev"] + sim["eff"][gen]["vdev"]).max(axis=1)
        # --- daily power-quality report at the point of interconnection (GSU HV side)
        for d in np.flatnonzero(ran > 0):
            background = rng.random() < 0.015
            thd = 1.4 + 0.5 * mean_lf[d] + rng.normal(0, 0.25) + thd_eff[d] * rng.uniform(0.7, 1.2) + (rng.uniform(1.5, 4) if background else 0)
            vdev = rng.normal(0, 0.9) + np.sign(rng.normal()) * vdev_eff[d] * rng.uniform(0.7, 1.2)
            rows.append(dict(asset_id=gsu, report_date=days[d], report_type="POWER_QUALITY",
                             thd_pct=round(max(thd, 0.3), 2), voltage_deviation_pct=round(vdev, 2),
                             frequency_deviation_hz=round(rng.normal(0, 0.015), 3)))

    # --- oil DGA (monthly + triggered) for transformers, insulation tests (quarterly + triggered)
    for asset_id, atype, uid in ASSETS:
        if atype not in ("GSU", "GEN"):
            continue
        sev_d = daily(sim["sev"][asset_id]).max(axis=1)
        eff = {k: daily(v).max(axis=1) for k, v in sim["eff"][asset_id].items()}
        test_day = int(rng.integers(1, 28))
        ir_base, pi_base = rng.uniform(2500, 6000), rng.uniform(2.6, 4.0)
        tdcg_base, aging = rng.uniform(150, 400), rng.uniform(40, 120)  # ppm, ppm/year
        has_electrical_fault = (eff["dga"] + eff["ins"]) > 0
        for d, day in enumerate(days):
            scheduled_dga = atype == "GSU" and day.day == test_day
            scheduled_ir = day.day == test_day and day.month in (1, 4, 7, 10)
            # alarms on a developing electrical fault trigger an extra lab test
            triggered = has_electrical_fault[d] and sev_d[d] > 0.3 and rng.random() < 0.12
            if scheduled_dga or (atype == "GSU" and triggered):
                yrs = d / 365.25
                tdcg = tdcg_base + aging * yrs + eff["dga"][d] * rng.uniform(0.8, 1.3) + rng.normal(0, 30)
                rows.append(dict(asset_id=asset_id, report_date=day, report_type="OIL_DGA",
                                 tdcg_ppm=round(max(tdcg, 20), 0),
                                 acetylene_ppm=round(max(rng.uniform(0, 1.5) + eff["c2h2"][d] * rng.uniform(0.8, 1.3), 0), 1),
                                 oil_dielectric_kv=round(rng.normal(58, 3) - 25 * sev_d[d] * (eff["dga"][d] > 0), 1),
                                 oil_moisture_ppm=round(rng.uniform(6, 14) + 18 * sev_d[d] * (eff["dga"][d] > 0), 1),
                                 is_triggered_test=not scheduled_dga))
            if scheduled_ir or (triggered and eff["ins"][d] > 0):
                loss = eff["ins"][d]
                rows.append(dict(asset_id=asset_id, report_date=day, report_type="INSULATION",
                                 insulation_resistance_mohm=round(ir_base * (1 - loss) * rng.uniform(0.9, 1.1), 0),
                                 polarization_index=round(pi_base * (1 - 0.6 * loss) * rng.uniform(0.95, 1.05), 2),
                                 is_triggered_test=not scheduled_ir))

    df = pd.DataFrame(rows)
    for c in ["thd_pct", "voltage_deviation_pct", "frequency_deviation_hz", "tdcg_ppm", "acetylene_ppm",
              "oil_dielectric_kv", "oil_moisture_ppm", "insulation_resistance_mohm", "polarization_index"]:
        if c not in df:
            df[c] = np.nan
    df["is_triggered_test"] = df["is_triggered_test"].fillna(False).astype(bool)

    # Grade each report against standard limits (IEEE 519, IEEE C57.104, IEEE 43).
    result = np.full(len(df), "PASS", dtype=object)
    defect = np.full(len(df), None, dtype=object)

    def grade(mask_warn, mask_fail, label):
        nonlocal result, defect
        result[mask_warn & (result == "PASS")] = "WARN"
        result[mask_fail] = "FAIL"
        defect[(mask_warn | mask_fail) & pd.isna(defect)] = label

    grade(df.thd_pct > 3.0, df.thd_pct > 5.0, "HARMONIC_DISTORTION")
    grade(df.voltage_deviation_pct.abs() > 3.0, df.voltage_deviation_pct.abs() > 5.0, "VOLTAGE_DEVIATION")
    grade(df.tdcg_ppm > 720, df.tdcg_ppm > 1920, "DGA_COMBUSTIBLE_GAS")
    grade(df.acetylene_ppm > 35, df.acetylene_ppm > 50, "DGA_ACETYLENE_ARCING")
    grade(df.oil_dielectric_kv < 40, df.oil_dielectric_kv < 30, "OIL_DIELECTRIC_LOW")
    grade(df.polarization_index < 2.0, df.polarization_index < 1.5, "INSULATION_PI_LOW")
    grade(df.insulation_resistance_mohm < 1000, df.insulation_resistance_mohm < 300, "INSULATION_IR_LOW")
    df["test_result"] = result
    df["defect_type"] = defect
    df = df.sort_values(["report_date", "asset_id", "report_type"]).reset_index(drop=True)
    df["report_date"] = pd.to_datetime(df["report_date"]).dt.strftime("%Y-%m-%d")
    df.insert(0, "report_id", [f"QR-{i:06d}" for i in range(1, len(df) + 1)])
    return df


# --------------------------------------------------------------------------
# Data-quality flaw injection
# --------------------------------------------------------------------------
def inject_scada_flaws(df: pd.DataFrame, rng, tl: Timeline) -> tuple[pd.DataFrame, dict]:
    m = {}
    df = df.copy()
    n_per_asset = tl.n

    # 1) random single-cell nulls (~0.4% per populated sensor column)
    cnt = 0
    for c in SENSOR_COLS:
        populated = df[c].notna().to_numpy()
        hit = populated & (rng.random(len(df)) < 0.004)
        df.loc[hit, c] = np.nan
        cnt += int(hit.sum())
    m["scada_random_null_cells"] = cnt

    # 2) sensor dropouts (comms loss): blocks of 2-36 h; 20% exported as -9999 sentinels
    blocks = sentinel_blocks = 0
    hit_rows: set[int] = set()
    for i, (asset_id, _, _) in enumerate(ASSETS):
        for _ in range(rng.poisson(5)):
            length = int(rng.integers(2, 37))
            s = int(rng.integers(0, n_per_asset - length))
            idx = np.arange(i * n_per_asset + s, i * n_per_asset + s + length)
            if rng.random() < 0.2:
                for c in SENSOR_COLS:
                    col = df[c].to_numpy().copy()
                    col[idx] = np.where(np.isnan(col[idx]), np.nan, SENTINEL)
                    df[c] = col
                sentinel_blocks += 1
            else:
                df.loc[idx, SENSOR_COLS] = np.nan
                df.loc[idx, "operating_state"] = None
            blocks += 1
            hit_rows.update(idx.tolist())
    m["scada_dropout_blocks"] = blocks
    m["scada_dropout_blocks_as_sentinel_-9999"] = sentinel_blocks
    m["scada_dropout_rows"] = len(hit_rows)  # unique rows (blocks can overlap)

    # 3) stuck / flat-lined vibration sensors
    stuck = []
    for asset_id in ("GT-203", "ST-202"):
        i = [a[0] for a in ASSETS].index(asset_id)
        length = int(rng.integers(96, 145))
        lo, hi = i * n_per_asset + n_per_asset // 4, i * n_per_asset + n_per_asset // 2
        seg = df.iloc[lo:hi]
        ok = np.flatnonzero((seg["operating_state"] == "RUNNING").to_numpy()
                            & (seg["shaft_vibration_mm_s"] > 0.5).to_numpy())
        a0 = lo + int(rng.choice(ok))  # sensor freezes while the machine is running
        val = df.at[a0, "shaft_vibration_mm_s"]
        df.loc[a0:a0 + length - 1, "shaft_vibration_mm_s"] = val
        stuck.append(dict(asset_id=asset_id, start=df.at[a0, "reading_ts"], hours=length, value=float(val)))
    m["scada_stuck_vibration_sensor"] = stuck

    # 4) unit-of-measure error: bearing temperature tag exported in Fahrenheit for 21 days
    i = [a[0] for a in ASSETS].index("BFP-201B")
    s = int(rng.integers(n_per_asset // 3, 2 * n_per_asset // 3))
    a0, a1 = i * n_per_asset + s, i * n_per_asset + s + 21 * 24
    seg = df.loc[a0:a1 - 1, "bearing_temp_c"]
    df.loc[a0:a1 - 1, "bearing_temp_c"] = np.where(seg.isna() | (seg == SENTINEL), seg, (seg * 1.8 + 32).round(2))
    m["scada_fahrenheit_window"] = dict(asset_id="BFP-201B", start=df.at[a0, "reading_ts"], end=df.at[a1 - 1, "reading_ts"])

    # 5) physically impossible spikes
    impossible = {"bearing_temp_c": [850.0, -273.0], "shaft_vibration_mm_s": [99.99, -4.2],
                  "rpm": [65535.0], "load_mw": [-480.0, 4200.0], "top_oil_temp_c": [612.0], "winding_temp_c": [999.9]}
    n_spikes = 0
    for c, vals in impossible.items():
        cand = np.flatnonzero(df[c].notna().to_numpy() & (df[c].to_numpy() != SENTINEL))
        pick = rng.choice(cand, size=max(1, int(len(cand) * 0.0003)), replace=False)
        df.loc[pick, c] = rng.choice(vals, size=len(pick))
        n_spikes += len(pick)
    m["scada_impossible_value_cells"] = n_spikes

    # 6) duplicate timestamps: exact re-sends and conflicting duplicates
    exact = rng.choice(len(df), size=int(len(df) * 0.0025), replace=False)
    conflict = rng.choice(len(df), size=int(len(df) * 0.001), replace=False)
    dup_c = df.iloc[conflict].copy()
    for c in ["load_mw", "bearing_temp_c", "shaft_vibration_mm_s", "winding_temp_c", "top_oil_temp_c", "process_pressure_bar"]:
        v = dup_c[c]
        ok = v.notna() & (v != SENTINEL)
        dup_c.loc[ok, c] = (v[ok] * rng.normal(1, 0.015, ok.sum())).round(2)
    df = pd.concat([df, df.iloc[exact], dup_c], ignore_index=False)
    df = df.sort_index(kind="stable").reset_index(drop=True)
    m["scada_exact_duplicate_rows"] = len(exact)
    m["scada_conflicting_duplicate_rows"] = len(conflict)
    return df, m


def messy_ids(series: pd.Series, rng, frac: float) -> tuple[pd.Series, int]:
    s = series.copy()
    hit = rng.random(len(s)) < frac
    variants = [lambda x: x.lower(), lambda x: x + " ", lambda x: " " + x, lambda x: x.replace("-", "")]
    s[hit] = [variants[int(rng.integers(4))](v) for v in s[hit]]
    return s, int(hit.sum())


def inject_wo_flaws(df: pd.DataFrame, rng) -> tuple[pd.DataFrame, dict]:
    m = {}
    df = df.copy()
    for c in ("reported_ts", "start_ts", "end_ts"):
        df[c] = pd.to_datetime(df[c]).dt.strftime("%Y-%m-%d %H:%M:%S")
    variants = {"FORCED_OUTAGE": ["Forced Outage", "forced outage", "FO", "Forced"],
                "PLANNED_OUTAGE": ["Planned Outage", "planned", "PO"],
                "PREVENTIVE": ["PM", "Preventive Maint.", "preventive"],
                "CONDITION_BASED": ["CBM", "Predictive", "condition based"]}
    hit = rng.random(len(df)) < 0.08
    df.loc[hit, "wo_type"] = [variants[t][int(rng.integers(len(variants[t])))] for t in df.loc[hit, "wo_type"]]
    m["wo_inconsistent_type_labels"] = int(hit.sum())

    hit = rng.random(len(df)) < 0.05
    df.loc[hit, "start_ts"] = pd.to_datetime(df.loc[hit, "start_ts"]).dt.strftime("%m/%d/%Y %H:%M")
    m["wo_us_date_format_start_ts"] = int(hit.sum())

    hit = rng.random(len(df)) < 0.03
    df.loc[hit, "total_cost_usd"] = np.nan
    m["wo_missing_total_cost"] = int(hit.sum())

    hit = rng.random(len(df)) < 0.02
    df.loc[hit, ["end_ts", "repair_duration_hrs"]] = np.nan
    m["wo_missing_end_ts"] = int(hit.sum())

    cand = np.flatnonzero(df["end_ts"].notna().to_numpy() & ~df["start_ts"].str.contains("/").to_numpy())
    swap = rng.choice(cand, size=4, replace=False)
    df.loc[swap, ["start_ts", "end_ts"]] = df.loc[swap, ["end_ts", "start_ts"]].to_numpy()
    df.loc[swap, "repair_duration_hrs"] = -df.loc[swap, "repair_duration_hrs"]
    m["wo_start_after_end_rows"] = len(swap)

    df["asset_id"], k = messy_ids(df["asset_id"], rng, 0.02)
    m["wo_malformed_asset_ids"] = k

    dups = df.sample(frac=0.015, random_state=int(rng.integers(1e9)))
    df = pd.concat([df, dups]).sort_values("work_order_id", kind="stable").reset_index(drop=True)
    m["wo_duplicate_rows"] = len(dups)
    return df.drop(columns=["_episode_id", "asset_type"]), m


def inject_production_flaws(df: pd.DataFrame, rng) -> tuple[pd.DataFrame, dict]:
    m = {}
    df = df.copy()
    drop = rng.random(len(df)) < 0.01
    m["prod_missing_unit_days"] = int(drop.sum())
    df = df[~drop].reset_index(drop=True)
    hit = rng.random(len(df)) < 0.005
    df.loc[hit, "mwh_generated"] = np.nan
    m["prod_null_mwh"] = int(hit.sum())
    neg = rng.choice(np.flatnonzero(df["mwh_generated"].fillna(0) > 0), size=6, replace=False)
    df.loc[neg, "mwh_generated"] = -df.loc[neg, "mwh_generated"]
    m["prod_negative_mwh"] = len(neg)
    over = rng.choice(len(df), size=5, replace=False)
    df.loc[over, "available_hours"] = df.loc[over, "available_hours"] + 24
    m["prod_available_hours_gt_24"] = len(over)
    dups = df.sample(frac=0.005, random_state=int(rng.integers(1e9)))
    df = pd.concat([df, dups]).sort_values(["production_date", "unit_id"], kind="stable").reset_index(drop=True)
    m["prod_duplicate_rows"] = len(dups)
    return df, m


def inject_quality_flaws(df: pd.DataFrame, rng) -> tuple[pd.DataFrame, dict]:
    m = {}
    df = df.copy()
    hit = rng.random(len(df)) < 0.10
    df.loc[hit, "test_result"] = [{"PASS": ["Pass", "pass", "P"], "WARN": ["Warning", "warn"], "FAIL": ["Fail", "failed", "F"]}[r][int(rng.integers(2))]
                                  for r in df.loc[hit, "test_result"]]
    m["qr_inconsistent_result_labels"] = int(hit.sum())
    measures = ["thd_pct", "voltage_deviation_pct", "tdcg_ppm", "oil_dielectric_kv", "insulation_resistance_mohm", "polarization_index"]
    cnt = 0
    for c in measures:
        hit = df[c].notna().to_numpy() & (rng.random(len(df)) < 0.02)
        df.loc[hit, c] = np.nan
        cnt += int(hit.sum())
    m["qr_null_measure_cells"] = cnt
    bad = rng.choice(np.flatnonzero(df["thd_pct"].notna().to_numpy()), size=4, replace=False)
    df.loc[bad, "thd_pct"] = rng.choice([85.0, 120.5, -2.0], size=4)
    m["qr_impossible_thd_values"] = len(bad)
    df["asset_id"], k = messy_ids(df["asset_id"], rng, 0.02)
    m["qr_malformed_asset_ids"] = k
    dups = df.sample(frac=0.01, random_state=int(rng.integers(1e9)))
    df = pd.concat([df, dups]).sort_values("report_id", kind="stable").reset_index(drop=True)
    m["qr_duplicate_rows"] = len(dups)
    return df, m


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2024-12-01", help="first day (YYYY-MM-DD)")
    ap.add_argument("--end", default="2026-11-30", help="last day, inclusive (YYYY-MM-DD)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "data"), help="output root folder")
    args = ap.parse_args()

    out = Path(args.out)
    raw, truth = out / "raw", out / "ground_truth"
    raw.mkdir(parents=True, exist_ok=True)
    truth.mkdir(parents=True, exist_ok=True)

    print(f"Simulating {len(ASSETS)} assets / {len(UNITS)} units from {args.start} to {args.end} (seed={args.seed}) ...")
    sim = simulate(args.start, args.end, args.seed)
    rng = sim["rng"]

    registry = build_registry(rng)
    catalog = build_failure_catalog()
    scada = build_scada(sim)
    wos = build_work_orders(sim, rng)
    prod = build_production(sim)
    qual = build_quality(sim, rng)

    # Ground truth (answer key) before flaws are injected.
    fo_by_ep = wos.dropna(subset=["_episode_id"]).set_index("_episode_id")["work_order_id"].to_dict()
    gt_rows = []
    for e in sim["episodes"]:
        tl = sim["tl"]
        gt_rows.append(dict(
            episode_id=e["episode_id"], asset_id=e["asset_id"], asset_type=e["asset_type"], unit_id=e["unit_id"],
            failure_mode_code=e["mode"][0],
            outcome="INTERCEPTED_BY_CBM" if e["intercepted"] else ("SUDDEN_FAILURE" if e["sudden"] else "FAILURE_WITH_PRECURSOR"),
            degradation_start_ts=tl.ts(e["deg_start_h"]), failure_ts=tl.ts(e["failure_h"]) if not e["intercepted"] else None,
            projected_failure_ts=tl.ts(e["failure_h"]), intervention_ts=tl.ts(e["cbm_start_h"]) if e["intercepted"] else None,
            lead_time_days=round((e["failure_h"] - e["deg_start_h"]) / 24, 1), work_order_id=fo_by_ep.get(e["episode_id"]),
        ))
    ground_truth = pd.DataFrame(gt_rows)

    scada, m1 = inject_scada_flaws(scada, rng, sim["tl"])
    wos, m2 = inject_wo_flaws(wos, rng)
    prod, m3 = inject_production_flaws(prod, rng)
    qual, m4 = inject_quality_flaws(qual, rng)

    files = {
        raw / "asset_registry.csv": registry,
        raw / "failure_mode_catalog.csv": catalog,
        raw / "scada_sensor_readings.csv": scada,
        raw / "maintenance_work_orders.csv": wos,
        raw / "production_daily.csv": prod,
        raw / "quality_reliability_reports.csv": qual,
        truth / "failure_episodes.csv": ground_truth,
    }
    for path, df in files.items():
        df.to_csv(path, index=False)

    outcome_counts = ground_truth["outcome"].value_counts().to_dict()
    manifest = dict(
        seed=args.seed, start=args.start, end=args.end, n_assets=len(ASSETS), n_units=len(UNITS),
        row_counts={p.name: int(len(df)) for p, df in files.items()},
        failure_episodes=outcome_counts,
        planned_outages=len(sim["planned"]),
        injected_data_quality_flaws={**m1, **m2, **m3, **m4},
    )
    (truth / "generation_manifest.json").write_text(json.dumps(manifest, indent=2, default=str))

    print("\nWrote:")
    for p, df in files.items():
        print(f"  {p.relative_to(out.parent) if out.parent in p.parents else p}  ({len(df):,} rows)")
    print(f"\nFailure episodes: {outcome_counts}")
    print(f"Planned outages: {len(sim['planned'])}")
    print(f"Manifest: {truth / 'generation_manifest.json'}")


if __name__ == "__main__":
    main()
