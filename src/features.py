#!/usr/bin/env python3
"""
Smart Power Plant Predictive Maintenance Platform
Phase 3: feature engineering and composite Asset Health Score

Builds one row per asset per day from the cleaned files in data/processed/ and
writes data/features/:

    asset_daily_features.csv        features, health score, failure labels (asset x day)
    asset_health_daily.csv          slim extract loaded into dw.fact_asset_risk_daily
    thermal_baseline_coefficients.csv  per-asset "normal" temperature / pressure models
    health_score_weights.json       component weights + their AUCs on the training period
    feature_dictionary.csv          every column with its definition

Leakage rules (the features must be usable by the Phase 4 model as-is):
  * Baselines and health-score weights are fitted on the TRAINING period only
    (first 12 months, up to TRAIN_END). The hold-out period is never used to fit anything.
  * Every feature for day D uses data up to and including day D only.
  * Labels look forward: fail_in_7d = a forced outage is reported on day D+1 .. D+7.

Usage:
    python src/features.py [--data DATA_DIR]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

TRAIN_END = pd.Timestamp("2025-11-30")       # months 1-12 train, months 13-24 hold-out
STARTUP_HOURS = 3                            # ignore warm-up after each start
HORIZON_DAYS = 7
ISO_AB, ISO_BC, ISO_CD = 2.3, 4.5, 7.1       # ISO 10816-3 zone limits (mm/s)


# --------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------
def auc(score: np.ndarray, label: np.ndarray) -> float:
    """ROC-AUC via the Mann-Whitney rank statistic (no scikit-learn needed)."""
    m = ~np.isnan(score)
    s, y = score[m], label[m].astype(bool)
    n1, n0 = y.sum(), (~y).sum()
    if n1 == 0 or n0 == 0:
        return float("nan")
    ranks = pd.Series(s).rank().to_numpy()
    return float((ranks[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def rolling_slope(s: pd.Series, window: int, min_periods: int) -> pd.Series:
    """Least-squares slope per day over a trailing window (NaN-tolerant)."""
    t = pd.Series(np.arange(len(s), dtype=float), index=s.index).where(s.notna())
    r = lambda x: x.rolling(window, min_periods=min_periods).mean()
    cov = r(s * t) - r(s) * r(t)
    var = r(t * t) - r(t) ** 2
    return cov / var.replace(0, np.nan)


def robust_fit(X: np.ndarray, y: np.ndarray, passes: int = 2) -> np.ndarray:
    """Least squares with outlier trimming (|resid| > 3 x MAD), so a fault in
    the training data does not become part of 'normal'."""
    keep = np.isfinite(y) & np.isfinite(X).all(axis=1)
    beta = None
    for _ in range(passes + 1):
        beta, *_ = np.linalg.lstsq(X[keep], y[keep], rcond=None)
        resid = y - X @ beta
        mad = np.nanmedian(np.abs(resid[keep] - np.nanmedian(resid[keep]))) * 1.4826
        keep = keep & (np.abs(resid) <= 3 * max(mad, 1e-6))
    return beta


# --------------------------------------------------------------------------
# 1. Hourly: stable running hours and load-adjusted deviations
# --------------------------------------------------------------------------
def hourly_deviations(scada: pd.DataFrame, registry: pd.DataFrame):
    s = scada.sort_values(["asset_id", "reading_ts"]).reset_index(drop=True)
    s["date"] = s["reading_ts"].dt.normalize()
    running = s["operating_state"].eq("RUNNING") & (s["load_mw"] > 0)
    run_id = (~running).groupby(s["asset_id"]).cumsum()
    s["hours_since_start"] = running.groupby([s["asset_id"], run_id]).cumsum()
    s["stable"] = running & (s["hours_since_start"] > STARTUP_HOURS)

    full_load = s[s["stable"]].groupby("asset_id")["load_mw"].quantile(0.99)
    s["load_pct"] = s["load_mw"] / s["asset_id"].map(full_load)
    train = s["stable"] & (s["reading_ts"] <= TRAIN_END + pd.Timedelta(hours=23))

    coef_rows = []
    targets = {"bearing": "bearing_temp_c", "winding": "winding_temp_c", "top_oil": "top_oil_temp_c",
               "pressure": "process_pressure_bar"}
    for name in targets:
        s[f"{name}_dev"] = np.nan
    for asset, idx in s.groupby("asset_id").indices.items():
        sub = s.iloc[idx]
        lp, amb = sub["load_pct"].to_numpy(), sub["ambient_temp_c"].to_numpy()
        X = np.column_stack([np.ones(len(sub)), lp, lp ** 2, amb])
        tr = train.to_numpy()[idx]
        st = sub["stable"].to_numpy()
        for name, col in targets.items():
            v = sub[col].to_numpy(dtype=float)
            if np.isnan(v[tr]).all():
                continue
            # temperatures: model the rise over ambient; pressure: model the level
            y = v - amb if name != "pressure" else v
            beta = robust_fit(X[tr], y[tr])
            pred = X @ beta
            dev = (y - pred) if name != "pressure" else 100 * (y - pred) / np.where(np.abs(pred) > 1e-6, pred, np.nan)
            out = np.where(st, dev, np.nan)
            s.iloc[idx, s.columns.get_loc(f"{name}_dev")] = out
            resid_sd = float(np.nanstd(dev[tr]))
            coef_rows.append(dict(asset_id=asset, signal=name, intercept=beta[0], b_load=beta[1], b_load2=beta[2],
                                  b_ambient=beta[3], train_resid_sd=round(resid_sd, 3),
                                  unit="pct" if name == "pressure" else "deg C rise over ambient"))
    s["hotspot_spike"] = s["stable"] & (s["load_pct"] > 0.6) & ((s["winding_dev"] > 10) | (s["top_oil_dev"] > 8))
    return s, pd.DataFrame(coef_rows), full_load


# --------------------------------------------------------------------------
# 2. Daily aggregation on a complete asset x day grid
# --------------------------------------------------------------------------
def daily_features(s: pd.DataFrame, registry: pd.DataFrame) -> pd.DataFrame:
    g = s.groupby(["asset_id", "date"])
    st = s[s["stable"]].groupby(["asset_id", "date"])
    d = pd.DataFrame({
        "running_hours": g["operating_state"].apply(lambda x: int((x == "RUNNING").sum())),
        "outage_hours": g["operating_state"].apply(lambda x: int((x == "OUTAGE").sum())),
        "starts": g["hours_since_start"].apply(lambda x: int((x == 1).sum())),
    })
    agg = st.agg(stable_hours=("stable", "size"), avg_load_pct=("load_pct", "mean"), avg_load_mw=("load_mw", "mean"),
                 bearing_dev=("bearing_dev", "mean"), bearing_dev_max=("bearing_dev", "max"),
                 winding_dev=("winding_dev", "mean"), winding_dev_max=("winding_dev", "max"),
                 top_oil_dev=("top_oil_dev", "mean"), top_oil_dev_max=("top_oil_dev", "max"),
                 pressure_dev=("pressure_dev", "mean"), hotspot_spike_hours=("hotspot_spike", "sum"),
                 vib_mean=("shaft_vibration_mm_s", "mean"), vib_std=("shaft_vibration_mm_s", "std"),
                 vib_p95=("shaft_vibration_mm_s", lambda x: x.quantile(0.95)))
    d = d.join(agg, how="left").reset_index()

    # complete grid so rolling windows are calendar-based
    days = pd.date_range(s["date"].min(), s["date"].max(), freq="D")
    grid = pd.MultiIndex.from_product([registry["asset_id"], days], names=["asset_id", "date"]).to_frame(index=False)
    d = grid.merge(d, on=["asset_id", "date"], how="left")
    d[["running_hours", "outage_hours", "starts"]] = d[["running_hours", "outage_hours", "starts"]].fillna(0)
    d["stable_hours"] = d["stable_hours"].fillna(0)
    rot = d["asset_id"].map(registry.set_index("asset_id")["asset_class"]).eq("Rotating")
    d["vib_iso_zone_num"] = np.select([d.vib_p95 <= ISO_AB, d.vib_p95 <= ISO_BC, d.vib_p95 <= ISO_CD, d.vib_p95 > ISO_CD],
                                      [0, 1, 2, 3], np.nan)
    d.loc[~rot, "vib_iso_zone_num"] = np.nan
    return d


def add_rolling(d: pd.DataFrame, wo: pd.DataFrame) -> pd.DataFrame:
    """Trailing-window features. Windows restart after every repair or overhaul, so
    pre-failure readings do not leak into the first days after the asset is fixed."""
    d = d.sort_values(["asset_id", "date"]).reset_index(drop=True)
    resets = wo[wo["wo_type_code"].isin(["FORCED_OUTAGE", "CONDITION_BASED", "PLANNED_OUTAGE"])].copy()
    resets["reset_date"] = pd.to_datetime(resets["end_ts"]).dt.normalize()
    resets = resets.dropna(subset=["reset_date"])
    seg = np.zeros(len(d), dtype=int)
    for asset, idx in d.groupby("asset_id").indices.items():
        r = np.sort(resets.loc[resets.asset_id == asset, "reset_date"].to_numpy())
        seg[idx] = np.searchsorted(r, d["date"].to_numpy()[idx], side="right")
    d["maint_segment"] = seg
    out = []
    for (asset, _), g in d.groupby(["asset_id", "maint_segment"], sort=False):
        g = g.copy()
        for c in ["bearing_dev", "winding_dev", "top_oil_dev", "vib_p95", "pressure_dev", "vib_std"]:
            g[f"{c}_3d"] = g[c].rolling(3, min_periods=1).mean()
            g[f"{c}_7d"] = g[c].rolling(7, min_periods=2).mean()
            g[f"{c}_30d"] = g[c].rolling(30, min_periods=7).mean()
        for c in ["bearing_dev", "winding_dev", "top_oil_dev", "vib_p95"]:
            g[f"{c}_slope_14d"] = rolling_slope(g[c], 14, 5)
            g[f"{c}_delta_7v30"] = g[f"{c}_7d"] - g[f"{c}_30d"]
        g["winding_dev_max_7d"] = g["winding_dev_max"].rolling(7, min_periods=1).max()
        g["top_oil_dev_max_7d"] = g["top_oil_dev_max"].rolling(7, min_periods=1).max()
        g["hotspot_spike_hours_7d"] = g["hotspot_spike_hours"].fillna(0).rolling(7, min_periods=1).sum()
        g["running_hours_7d"] = g["running_hours"].rolling(7, min_periods=1).sum()
        g["starts_30d"] = g["starts"].rolling(30, min_periods=1).sum()
        ran = g["running_hours"] > 0
        last_run = g["date"].where(ran).ffill()
        g["days_since_last_run"] = (g["date"] - last_run).dt.days
        out.append(g)
    return pd.concat(out, ignore_index=True).sort_values(["asset_id", "date"]).drop(columns="maint_segment").reset_index(drop=True)


# --------------------------------------------------------------------------
# 3. Lab, power-quality, maintenance and production context (as-of joins)
# --------------------------------------------------------------------------
def add_lab(d: pd.DataFrame, qr: pd.DataFrame, registry: pd.DataFrame) -> pd.DataFrame:
    qr = qr.copy()
    qr["date"] = pd.to_datetime(qr["report_date"])
    out = d.sort_values("date")

    dga = qr[qr.report_type == "OIL_DGA"].sort_values(["asset_id", "date"]).copy()
    dga["tdcg_rate_per_30d"] = dga.groupby("asset_id")["tdcg_ppm"].diff() / (dga.groupby("asset_id")["date"].diff().dt.days / 30)
    dga = dga[["asset_id", "date", "tdcg_ppm", "acetylene_ppm", "oil_dielectric_kv", "oil_moisture_ppm", "tdcg_rate_per_30d"]]
    dga = dga.rename(columns={"date": "dga_date"}).sort_values("dga_date")
    out = pd.merge_asof(out, dga, left_on="date", right_on="dga_date", by="asset_id", direction="backward")
    out["days_since_dga"] = (out["date"] - out["dga_date"]).dt.days

    ins = qr[qr.report_type == "INSULATION"].sort_values(["asset_id", "date"]).copy()
    first_ir = ins.groupby("asset_id")["insulation_resistance_mohm"].transform("first")
    ins["ir_ratio_to_first"] = ins["insulation_resistance_mohm"] / first_ir
    ins = ins[["asset_id", "date", "polarization_index", "ir_ratio_to_first"]].rename(columns={"date": "ins_date"}).sort_values("ins_date")
    out = pd.merge_asof(out.sort_values("date"), ins, left_on="date", right_on="ins_date", by="asset_id", direction="backward")
    out["days_since_insulation_test"] = (out["date"] - out["ins_date"]).dt.days

    # Power quality is measured per unit at the GSU; share it with the unit's GEN and GSU
    pq = qr[qr.report_type == "POWER_QUALITY"].copy()
    pq["unit_id"] = pq["asset_id"].map(registry.set_index("asset_id")["unit_id"])
    pq = pq.groupby(["unit_id", "date"]).agg(thd_pct=("thd_pct", "mean"), vdev_abs=("voltage_deviation_pct", lambda x: x.abs().max()),
                                             pq_defect=("is_defect", "max")).reset_index()
    pq = pq.sort_values(["unit_id", "date"])
    pq["thd_pct_7d"] = pq.groupby("unit_id")["thd_pct"].transform(lambda x: x.rolling(7, min_periods=1).mean())
    pq["vdev_abs_7d"] = pq.groupby("unit_id")["vdev_abs"].transform(lambda x: x.rolling(7, min_periods=1).mean())
    pq["pq_defects_30d"] = pq.groupby("unit_id")["pq_defect"].transform(lambda x: x.astype(float).rolling(30, min_periods=1).sum())
    pq = pq[["unit_id", "date", "thd_pct_7d", "vdev_abs_7d", "pq_defects_30d"]].rename(columns={"date": "pq_date"}).sort_values("pq_date")
    out["unit_id"] = out["asset_id"].map(registry.set_index("asset_id")["unit_id"])
    out = pd.merge_asof(out.sort_values("date"), pq, left_on="date", right_on="pq_date", by="unit_id", direction="backward",
                        tolerance=pd.Timedelta(days=14))
    elec = out["asset_id"].map(registry.set_index("asset_id")["asset_type"]).isin(["GEN", "GSU"])
    out.loc[~elec, ["thd_pct_7d", "vdev_abs_7d", "pq_defects_30d"]] = np.nan
    return out.drop(columns=["dga_date", "ins_date", "pq_date"])


def add_maintenance(d: pd.DataFrame, wo: pd.DataFrame, registry: pd.DataFrame) -> pd.DataFrame:
    wo = wo.copy()
    for c in ("reported_ts", "start_ts", "end_ts"):
        wo[c] = pd.to_datetime(wo[c])
    wo["end_date"] = wo["end_ts"].fillna(wo["start_ts"]).dt.normalize()
    out = d.sort_values("date")

    def last_event(mask, name):
        nonlocal out
        ev = wo[mask][["asset_id", "end_date"]].rename(columns={"end_date": name}).sort_values(name)
        out = pd.merge_asof(out.sort_values("date"), ev, left_on="date", right_on=name, by="asset_id",
                            direction="backward", allow_exact_matches=True)
        out[f"days_since_{name.replace('_date', '')}"] = (out["date"] - out[name]).dt.days
        out = out.drop(columns=[name])

    last_event(wo["wo_type_code"].isin(["PLANNED_OUTAGE"]), "overhaul_date")
    last_event(wo["wo_type_code"].isin(["PREVENTIVE"]), "pm_date")
    last_event(wo["wo_type_code"].isin(["FORCED_OUTAGE", "CONDITION_BASED"]), "repair_date")

    # forced outages in the previous 365 days (history only)
    fo = wo[wo["is_forced_outage"]][["asset_id", "reported_ts"]].copy()
    fo["fdate"] = fo["reported_ts"].dt.normalize()
    counts = []
    for asset, g in out.groupby("asset_id"):
        f = np.sort(fo.loc[fo.asset_id == asset, "fdate"].to_numpy())
        dates = g["date"].to_numpy()
        hi = np.searchsorted(f, dates, side="right")
        lo = np.searchsorted(f, dates - np.timedelta64(365, "D"), side="right")
        counts.append(pd.Series(hi - lo, index=g.index))
    out["forced_outages_prev_365d"] = pd.concat(counts)
    comm = pd.to_datetime(out["asset_id"].map(registry.set_index("asset_id")["commission_date"]))
    out["asset_age_years"] = ((out["date"] - comm).dt.days / 365.25).round(2)
    return out


def add_unit_stress(d: pd.DataFrame, prod: pd.DataFrame) -> pd.DataFrame:
    p = prod.copy()
    p["date"] = pd.to_datetime(p["production_date"])
    p = p.sort_values(["unit_id", "date"])
    p["unit_load_cycles_30d"] = p.groupby("unit_id")["load_cycles"].transform(lambda x: x.rolling(30, min_periods=1).sum())
    p["unit_capacity_factor_30d"] = p.groupby("unit_id")["mwh_generated"].transform(lambda x: x.rolling(30, min_periods=1).sum()) \
        / (p["net_capacity_mw"] * 24 * 30)
    return d.merge(p[["unit_id", "date", "unit_load_cycles_30d", "unit_capacity_factor_30d"]], on=["unit_id", "date"], how="left")


# --------------------------------------------------------------------------
# 4. Labels
# --------------------------------------------------------------------------
def add_labels(d: pd.DataFrame, wo: pd.DataFrame) -> pd.DataFrame:
    fo = wo[wo["is_forced_outage"]].copy()
    fo["fdate"] = pd.to_datetime(fo["reported_ts"]).dt.normalize()
    fo = fo.sort_values("fdate")
    nxt = fo[["asset_id", "fdate", "failure_mode_code", "work_order_id"]].rename(
        columns={"fdate": "next_failure_date", "failure_mode_code": "next_failure_mode", "work_order_id": "next_failure_wo"})
    d = d.sort_values("date")
    # next failure strictly after day D
    d["_probe"] = d["date"] + pd.Timedelta(days=1)
    d = pd.merge_asof(d, nxt, left_on="_probe", right_on="next_failure_date", by="asset_id", direction="forward").drop(columns="_probe")
    d["days_to_next_failure"] = (d["next_failure_date"] - d["date"]).dt.days
    d["fail_in_7d"] = d["days_to_next_failure"].between(1, HORIZON_DAYS).astype(int)
    # Secondary label: a forced outage OR a condition-based repair starts within 7 days.
    # CBM repairs are real faults caught in time, so an alert before one is not a false alarm.
    cbm = wo[wo["wo_type_code"] == "CONDITION_BASED"].copy()
    cbm["cdate"] = pd.to_datetime(cbm["start_ts"]).dt.normalize()
    cbm = cbm[["asset_id", "cdate"]].sort_values("cdate")
    d["_probe"] = d["date"] + pd.Timedelta(days=1)
    d = pd.merge_asof(d.sort_values("_probe"), cbm, left_on="_probe", right_on="cdate", by="asset_id",
                      direction="forward").drop(columns="_probe")
    days_to_cbm = (d["cdate"] - d["date"]).dt.days
    d["fault_confirmed_7d"] = (d["fail_in_7d"].astype(bool) | days_to_cbm.between(1, HORIZON_DAYS)).astype(int)
    d = d.drop(columns="cdate")
    d["fail_in_14d"] = d["days_to_next_failure"].between(1, 14).astype(int)
    # rows that should not be scored / trained on: asset (or its unit) is in an outage all day
    d["in_outage"] = d["outage_hours"] >= 24
    d["split"] = np.where(d["date"] <= TRAIN_END, "train", "test")
    return d


# --------------------------------------------------------------------------
# 5. Composite Asset Health Score
# --------------------------------------------------------------------------
def clip01(x):
    return np.clip(x, 0, 1)


def health_components(d: pd.DataFrame, coefs: pd.DataFrame) -> pd.DataFrame:
    """Five condition components, each scaled to 0 (healthy) .. 1 (severe)."""
    sd = coefs.pivot(index="asset_id", columns="signal", values="train_resid_sd")
    z = {}
    for sig in ["bearing", "winding", "top_oil"]:
        if sig in sd:
            z[sig] = d[f"{sig}_dev_7d"] / d["asset_id"].map(sd[sig]).clip(lower=0.5)
    zmax = pd.concat(z, axis=1).max(axis=1)
    c = pd.DataFrame(index=d.index)
    # Thermal: 7-day mean deviation in multiples of the asset's normal hourly scatter
    c["thermal"] = clip01((zmax - 0.5) / 2.5)
    # Vibration: worse of absolute ISO severity and rise above this asset's own baseline
    base_p95 = d.loc[d.split == "train"].groupby("asset_id")["vib_p95"].median()
    rel = (d["vib_p95_7d"] - d["asset_id"].map(base_p95)) / (ISO_CD - d["asset_id"].map(base_p95)).clip(lower=1)
    iso = clip01((d["vib_p95_7d"] - ISO_BC) / (ISO_CD - ISO_BC)) * 0.6 + (d["vib_p95_7d"] > ISO_CD) * 0.4
    c["vibration"] = np.fmax(clip01(rel), iso)
    # Trend: rising bearing / winding temperature or vibration over 14 days
    slope_z = pd.concat([
        d["bearing_dev_slope_14d"] / d["asset_id"].map(sd.get("bearing", pd.Series(dtype=float))).clip(lower=0.5),
        d["winding_dev_slope_14d"] / d["asset_id"].map(sd.get("winding", pd.Series(dtype=float))).clip(lower=0.5),
        d["vib_p95_slope_14d"] / 0.1,
    ], axis=1).max(axis=1)
    # ... counted only when the last 7 days also sit above the 30-day norm (filters noise on flat signals)
    delta_z = pd.concat([
        d["bearing_dev_delta_7v30"] / d["asset_id"].map(sd.get("bearing", pd.Series(dtype=float))).clip(lower=0.5),
        d["winding_dev_delta_7v30"] / d["asset_id"].map(sd.get("winding", pd.Series(dtype=float))).clip(lower=0.5),
        d["vib_p95_delta_7v30"] / 0.3,
    ], axis=1).max(axis=1)
    c["trend"] = clip01((slope_z - 0.1) / 0.5) * clip01(delta_z / 1.5)
    # Electrical / insulation: transformer hot-spot spikes, DGA, insulation, power quality
    spikes = clip01(d["hotspot_spike_hours_7d"] / 12)
    dga = clip01((d["tdcg_ppm"] - 720) / (1920 - 720)) * 0.7 + clip01(d["acetylene_ppm"] / 35) * 0.3
    ins = clip01((2.0 - d["polarization_index"]) / 0.5)
    pq = clip01((d["thd_pct_7d"] - 2.5) / 2.5)
    c["electrical"] = pd.concat([spikes, dga.fillna(0), ins.fillna(0), pq.fillna(0)], axis=1).max(axis=1)
    c.loc[~d["asset_type"].isin(["GEN", "GSU"]), "electrical"] = 0.0
    # Process: loss of compressor / steam / pump discharge pressure
    c["process"] = clip01((-d["pressure_dev_7d"] - 1.5) / 6).fillna(0)
    return c.fillna(0)


def calibrate_weights(c: pd.DataFrame, d: pd.DataFrame) -> dict:
    """Weight each component by how well it separated pre-failure days in TRAINING data."""
    tr = (d["split"] == "train") & ~d["in_outage"] & (d["running_hours_7d"] > 0)
    res = {}
    for col in c.columns:
        a = auc(c.loc[tr, col].to_numpy(), d.loc[tr, "fail_in_7d"].to_numpy())
        res[col] = dict(train_auc=round(a, 3), raw_weight=max(a - 0.5, 0.02))
    tot = sum(v["raw_weight"] for v in res.values())
    for v in res.values():
        v["weight"] = round(v["raw_weight"] / tot, 3)
    return res


def health_score(c: pd.DataFrame, weights: dict, d: pd.DataFrame) -> pd.DataFrame:
    w = pd.Series({k: v["weight"] for k, v in weights.items()})
    blended = (c[w.index] * w).sum(axis=1)
    worst = c[w.index].max(axis=1)
    # Half weighted blend, half worst single component: one severe signal must pull the score down.
    score = 100 * (1 - (0.5 * blended + 0.5 * worst))
    score = score.where(d["running_hours_7d"] > 0)          # no recent operation -> no score
    band = pd.cut(score, [-0.1, 40, 60, 80, 100.1], labels=["Critical", "Alert", "Watch", "Good"]).astype(object)
    band = band.where(score.notna(), "No recent run")
    driver = c[w.index].idxmax(axis=1).where(worst > 0.05, "none")
    out = pd.DataFrame({"health_score": score.round(1), "health_band": band, "health_main_driver": driver})
    for col in c.columns:
        out[f"hs_{col}"] = c[col].round(3)
    return out


def evaluate(d: pd.DataFrame, score_col: str, split: str) -> dict:
    """Hold-out metrics comparable to SQL query Q3: ROC-AUC, hit rate and alert precision."""
    m = (d["split"] == split) & ~d["in_outage"] & d[score_col].notna()
    risk = 100 - d.loc[m, score_col].to_numpy()
    res = dict(rows=int(m.sum()), positives=int(d.loc[m, "fail_in_7d"].sum()),
               roc_auc=round(auc(risk, d.loc[m, "fail_in_7d"].to_numpy()), 3))
    fails = d.loc[(d["split"] == split) & d["days_to_next_failure"].eq(1)][["asset_id", "next_failure_date"]].drop_duplicates()
    for thr in (40, 60, 80):
        warned = 0
        for _, f in fails.iterrows():
            w = d[(d.asset_id == f.asset_id) & d.date.between(f.next_failure_date - pd.Timedelta(days=7),
                                                               f.next_failure_date - pd.Timedelta(days=1))]
            warned += int((w[score_col] < thr).any())
        alerts = d.loc[m & (d[score_col] < thr)]
        res[f"below_{thr}"] = dict(failures=len(fails), warned=warned,
                                   hit_rate_pct=round(100 * warned / max(len(fails), 1), 1),
                                   alert_days=len(alerts),
                                   alert_precision_pct=round(100 * alerts["fail_in_7d"].mean(), 1) if len(alerts) else None,
                                   alert_precision_incl_cbm_pct=round(100 * alerts["fault_confirmed_7d"].mean(), 1) if len(alerts) else None,
                                   # early warning: a fault (forced outage or CBM) follows within 21 days, or the alert is on the trip day
                                   alerts_followed_by_fault_21d_pct=round(100 * (alerts["fault_confirmed_7d"].astype(bool)
                                       | alerts["days_to_next_failure"].between(0, 21)).mean(), 1) if len(alerts) else None)
    return res


# --------------------------------------------------------------------------
# Feature dictionary
# --------------------------------------------------------------------------
FEATURE_DOCS = {
    "asset_id": "Asset natural key", "date": "Calendar day", "unit_id": "Generating unit", "asset_type": "GT / ST / GEN / GSU / BFP",
    "running_hours": "Hours in RUNNING state", "outage_hours": "Hours in OUTAGE state", "starts": "Number of starts that day",
    "stable_hours": "Running hours more than 3 h after a start (used for all condition features)",
    "avg_load_pct": "Mean load as a fraction of the asset's full load (p99)", "avg_load_mw": "Mean load in stable running hours (MW)",
    "bearing_dev": "Load-adjusted bearing temperature deviation: actual rise over ambient minus the asset's normal rise at that load and ambient (deg C, daily mean)",
    "bearing_dev_max": "Daily max of the hourly bearing deviation", "winding_dev": "Load-adjusted winding / hot-spot deviation (deg C, daily mean)",
    "winding_dev_max": "Daily max winding deviation", "top_oil_dev": "Load-adjusted transformer top-oil deviation (deg C, daily mean)",
    "top_oil_dev_max": "Daily max top-oil deviation", "pressure_dev": "Process pressure vs. expected at that load (%; negative = loss)",
    "hotspot_spike_hours": "Hours above 60% load with winding dev > 10 C or top-oil dev > 8 C",
    "vib_mean": "Mean shaft vibration (mm/s)", "vib_std": "Std dev of hourly vibration (impacts / looseness)",
    "vib_p95": "95th percentile hourly vibration (mm/s)", "vib_iso_zone_num": "ISO 10816-3 zone of vib_p95: 0=A, 1=B, 2=C, 3=D",
    "*_3d / *_7d / *_30d": "Trailing 3 / 7 / 30-day mean of the base feature (windows restart after each repair or overhaul)",
    "*_slope_14d": "Least-squares slope per day over the last 14 days",
    "*_delta_7v30": "7-day mean minus 30-day mean (recent change vs. normal)",
    "winding_dev_max_7d / top_oil_dev_max_7d": "Worst daily max over 7 days", "hotspot_spike_hours_7d": "Spike hours in the last 7 days",
    "running_hours_7d": "Running hours in the last 7 days", "starts_30d": "Starts in the last 30 days",
    "days_since_last_run": "Days since the asset last ran",
    "tdcg_ppm / acetylene_ppm / oil_dielectric_kv / oil_moisture_ppm": "Latest transformer oil DGA results (as of the day)",
    "tdcg_rate_per_30d": "Change in TDCG between the last two DGA tests, per 30 days", "days_since_dga": "Days since the last DGA test",
    "polarization_index": "Latest insulation polarization index", "ir_ratio_to_first": "Latest insulation resistance / first test",
    "days_since_insulation_test": "Days since the last insulation test",
    "thd_pct_7d / vdev_abs_7d": "Unit power quality: 7-day mean THD and |voltage deviation| (GEN and GSU only)",
    "pq_defects_30d": "Power-quality WARN/FAIL reports for the unit in 30 days",
    "days_since_overhaul / days_since_pm / days_since_repair": "Days since the last planned outage / preventive / corrective work ended",
    "forced_outages_prev_365d": "Forced outages of this asset in the previous 365 days", "asset_age_years": "Years since commissioning",
    "unit_load_cycles_30d / unit_capacity_factor_30d": "Unit cycling and utilisation over 30 days",
    "hs_thermal / hs_vibration / hs_trend / hs_electrical / hs_process": "Health-score components, 0 healthy to 1 severe",
    "health_score": "Composite Asset Health Score 0-100 (100 = healthy)", "health_band": "Good >= 80, Watch 60-80, Alert 40-60, Critical < 40",
    "health_main_driver": "Component contributing the most risk",
    "next_failure_date / next_failure_mode / next_failure_wo / days_to_next_failure": "LABEL INFO (future): next forced outage after this day",
    "fail_in_7d": "LABEL: forced outage reported 1-7 days after this day",
    "fault_confirmed_7d": "LABEL (secondary): forced outage OR condition-based repair starting 1-7 days after this day", "fail_in_14d": "LABEL: forced outage 1-14 days after",
    "in_outage": "Asset / unit in outage all day (exclude from training and scoring)", "split": "train (to 2025-11-30) or test (hold-out)",
}


def main():
    ap = argparse.ArgumentParser(description="Build asset x day features and the Asset Health Score.")
    ap.add_argument("--data", default=str(Path(__file__).resolve().parents[1] / "data"))
    args = ap.parse_args()
    proc, out_dir = Path(args.data) / "processed", Path(args.data) / "features"
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Reading cleaned data ...")
    registry = pd.read_csv(proc / "asset_registry_clean.csv")
    scada = pd.read_csv(proc / "scada_sensor_clean.csv", parse_dates=["reading_ts"], low_memory=False)
    wo = pd.read_csv(proc / "maintenance_work_orders_clean.csv")
    prod = pd.read_csv(proc / "production_daily_clean.csv")
    qr = pd.read_csv(proc / "quality_reliability_reports_clean.csv")

    print("Fitting load-adjusted baselines (training period only) ...")
    s, coefs, _ = hourly_deviations(scada, registry)
    print("Aggregating to asset x day ...")
    d = add_rolling(daily_features(s, registry), wo)
    d = add_lab(d, qr, registry)
    d = add_maintenance(d, wo, registry)
    d = add_unit_stress(d, prod)
    d["asset_type"] = d["asset_id"].map(registry.set_index("asset_id")["asset_type"])
    d = add_labels(d, wo).sort_values(["asset_id", "date"]).reset_index(drop=True)

    print("Building the Asset Health Score ...")
    comps = health_components(d, coefs)
    weights = calibrate_weights(comps, d)
    d = pd.concat([d, health_score(comps, weights, d)], axis=1)

    metrics = {"train": evaluate(d, "health_score", "train"), "test": evaluate(d, "health_score", "test")}
    lead = d[(d["fail_in_7d"] == 1) & (d["health_score"] < 60)].groupby("next_failure_wo")["days_to_next_failure"].max()
    metrics["test_median_warning_lead_days_below_60"] = float(
        d[(d.split == "test") & (d.fail_in_7d == 1) & (d.health_score < 60)].groupby("next_failure_wo")["days_to_next_failure"].max().median())

    first = ["asset_id", "date", "unit_id", "asset_type", "split", "in_outage", "health_score", "health_band", "health_main_driver"]
    labels = ["fail_in_7d", "fail_in_14d", "fault_confirmed_7d", "days_to_next_failure", "next_failure_date", "next_failure_mode", "next_failure_wo"]
    cols = first + [c for c in d.columns if c not in first + labels] + labels
    d = d[cols]
    num = d.select_dtypes("float").columns
    d[num] = d[num].round(4)
    d["date"] = d["date"].dt.strftime("%Y-%m-%d")
    d["next_failure_date"] = pd.to_datetime(d["next_failure_date"]).dt.strftime("%Y-%m-%d")
    d.to_csv(out_dir / "asset_daily_features.csv", index=False)
    coefs.round(5).to_csv(out_dir / "thermal_baseline_coefficients.csv", index=False)
    (out_dir / "health_score_weights.json").write_text(json.dumps(dict(weights=weights, evaluation=metrics,
                                                                     train_end=str(TRAIN_END.date())), indent=2))
    pd.DataFrame([dict(feature=k, definition=v) for k, v in FEATURE_DOCS.items()]).to_csv(out_dir / "feature_dictionary.csv", index=False)

    # Slim extract for the warehouse (dw.fact_asset_risk_daily, loaded by sql/etl/04_load_asset_health.sql)
    dw = d[["asset_id", "date", "running_hours", "avg_load_mw", "bearing_dev", "winding_dev", "top_oil_dev",
            "vib_p95", "vib_iso_zone_num", "health_score", "health_band", "health_main_driver"]].copy()
    dw["vibration_iso_zone"] = dw.pop("vib_iso_zone_num").map({0: "A", 1: "B", 2: "C", 3: "D"})
    dw["risk_band"] = dw.pop("health_band").where(lambda b: b != "No recent run")
    dw["fleet_risk_rank"] = dw.groupby("date")["health_score"].rank(method="first").astype("Int64")
    dw.to_csv(out_dir / "asset_health_daily.csv", index=False)

    print(f"\nRows: {len(d):,}  columns: {d.shape[1]}  positives (fail_in_7d): {int(d.fail_in_7d.sum())}")
    print("Component weights (train AUC):", {k: (v['weight'], v['train_auc']) for k, v in weights.items()})
    print("Hold-out evaluation:", json.dumps(metrics["test"], indent=1))
    print(f"Wrote {out_dir}")


if __name__ == "__main__":
    main()
