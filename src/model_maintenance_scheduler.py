#!/usr/bin/env python3
"""
Smart Power Plant Predictive Maintenance Platform
Phase 4, Model 2: maintenance scheduling recommendation (prescriptive)

Turns the Model 1 failure probabilities into a maintenance plan. For every asset and day it
compares the expected cost of three options and picks the cheapest, then fits the chosen
work into limited crew capacity, bundles work that shares a unit outage, and times each
intervention for the unit's lowest-demand day.

Options compared (per asset, per day; p = calibrated 7-day failure probability)
  RUN        keep running:                         E = p * C_forced
  INSPECT    non-intrusive check (oil sample, vibration survey, thermography), no outage;
             a confirmed fault is then repaired:   E = C_inspect + p * [(1 - s) * C_forced
                                                       + s * (C_planned + p_lead * C_forced)]
  INTERVENE  short planned outage in the next 3 days: E = C_planned + p_lead * C_forced
             The start day is optimised: a low-demand day (weekend) loses fewer MWh, but a
             high-risk asset may fail while waiting, so very risky assets go next day.
  If the unit's planned outage starts within 14 days, INTERVENE becomes "do it in the planned
  outage" and its outage cost (lost MWh) drops to zero.

  C_forced  = forced-outage repair + dispatch penalty + MWh lost x energy margin
  C_planned = condition-based repair + MWh lost in a short planned outage x energy margin
  p_lead    = chance of failing before the intervention starts
  s         = inspection sensitivity
All cost inputs are medians by asset type from the TRAINING-year work orders.

Constraints (greedy allocation by expected saving, highest first)
  * At most CREW_INTERVENTIONS interventions and CREW_INSPECTIONS inspections start per plant
    in any 7-day window.
  * Several assets of the same unit can share one outage: the outage cost is paid once.
  * An asset is not re-scheduled for 30 days after an intervention. After a clean inspection it
    is not re-inspected for 14 days, but a risk high enough to justify an intervention still acts.

Assets below MIN_ACTION_PROB (the Low band) stay on routine PM and monitoring.

Back-test (hold-out year): the policy runs day by day on out-of-sample probabilities and is
compared with (a) what actually happened and (b) the same optimiser driven by the Phase 3
health score (turned into a probability by a logistic fit on the training year) instead of
the ML probability. A forced outage counts as AVERTED when an intervention
(or a planned outage it was deferred to) starts before the reported failure and no more than
30 days earlier.

Outputs (data/models/)
  maintenance_cost_parameters.csv     cost inputs by asset type
  maintenance_recommendations_daily.csv  action, start date and expected saving per asset-day
  maintenance_plan_latest.csv         plan for the last day of data (the "what do we do now" list)
  maintenance_plan_example.csv        plan for an example hold-out day (25 Aug 2026)
  scheduler_backtest.json             cost comparison of the policies (+ scheduler_backtest_policy.csv)
  scheduler_backtest_events.csv       every forced outage: averted or not, and by which policy

Usage:
    python src/model_maintenance_scheduler.py [--data DATA_DIR]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

TRAIN_END = pd.Timestamp("2025-11-30")
ENERGY_MARGIN_USD_PER_MWH = 40.0      # gross margin lost per MWh not generated (assumption)
INSPECTION_COST_USD = 10_000.0        # specialist oil sample / vibration survey / thermography, no outage
INSPECTION_SENSITIVITY = 0.8          # share of real developing faults an inspection confirms
LEAD_DAYS_MAX = 3                     # an intervention starts within 3 days
PLANNED_WINDOW_DAYS = 14              # "defer to the planned outage" if it starts this soon
CREW_INTERVENTIONS = 2                # per plant per 7 days
CREW_INSPECTIONS = 3                  # per plant per 7 days
MIN_ACTION_PROB = 0.03                # below this (the Low band) routine PM and monitoring cover the asset
AVERT_WINDOW_DAYS = 30                # an intervention fixes a fault that would fail within 30 days
BLOCK_AFTER_INTERVENTION = 30
BLOCK_AFTER_INSPECTION = 14
EXAMPLE_DAY = pd.Timestamp("2026-08-25")


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------
def cost_parameters(wo: pd.DataFrame, registry: pd.DataFrame) -> pd.DataFrame:
    """Median forced-outage and condition-based costs by asset type (training year)."""
    w = wo[wo["start_ts"] <= TRAIN_END].copy()
    w["asset_type"] = w["asset_id"].map(registry.set_index("asset_id")["asset_type"])
    rows = []
    for t in sorted(registry["asset_type"].unique()):
        f = w[(w.asset_type == t) & (w.wo_type_code == "FORCED_OUTAGE")]
        c = w[(w.asset_type == t) & (w.wo_type_code == "CONDITION_BASED")]
        if len(c) < 2:          # too little training history: fall back to all history for this type
            c = wo[(wo.asset_id.map(registry.set_index("asset_id")["asset_type"]) == t)
                   & (wo.wo_type_code == "CONDITION_BASED")]
        if len(c) < 2:          # still fewer than 2 examples: use the assumption below
            c = c.iloc[0:0]
        cap = registry.loc[registry.asset_type == t, "unit_capacity_mw"].median()
        fr, fp, fm = f.total_cost_usd.median(), f.dispatch_penalty_usd.median(), f.mwh_lost.median()
        if len(c):
            cr, cm, src = c.total_cost_usd.median(), c.mwh_lost.median(), f"median of {len(c)} CBM work orders"
        else:   # not enough CBM history: 10% of the forced repair, 24 h unit outage at half load
            cr, cm, src = 0.10 * fr, 24 * 0.5 * cap, "assumed (no CBM history)"
        rows.append(dict(asset_type=t, forced_outages=len(f), forced_repair_usd=fr, forced_penalty_usd=fp,
                         forced_mwh_lost=fm, cbm_repair_usd=cr, cbm_mwh_lost=cm, cbm_basis=src))
    p = pd.DataFrame(rows)
    p["c_forced_usd"] = p.forced_repair_usd + p.forced_penalty_usd + p.forced_mwh_lost * ENERGY_MARGIN_USD_PER_MWH
    p["c_planned_usd"] = p.cbm_repair_usd + p.cbm_mwh_lost * ENERGY_MARGIN_USD_PER_MWH
    p["c_planned_in_window_usd"] = p.cbm_repair_usd          # unit already down: no extra MWh lost
    return p.round(0)


def planned_windows(wo: pd.DataFrame) -> pd.DataFrame:
    """Planned outage windows per unit, plus next year's projected window (same dates + 1 year)."""
    po = wo[wo.wo_type_code == "PLANNED_OUTAGE"].groupby(["unit_id", "outage_id"]).agg(
        start=("start_ts", "min"), end=("end_ts", "max")).reset_index()
    nxt = po.sort_values("start").groupby("unit_id").tail(1).copy()
    nxt["start"] += pd.DateOffset(years=1)
    nxt["end"] += pd.DateOffset(years=1)
    nxt["outage_id"] = nxt["outage_id"].str.replace(r"\d{4}$", lambda m: str(int(m.group()) + 1), regex=True) + " (projected)"
    out = pd.concat([po, nxt], ignore_index=True)
    out["start"], out["end"] = out["start"].dt.normalize(), out["end"].dt.normalize()
    return out.sort_values(["unit_id", "start"]).reset_index(drop=True)


def demand_profile(prod: pd.DataFrame) -> pd.DataFrame:
    """Mean MWh by unit and weekday in the training year (0 = Monday)."""
    p = prod[pd.to_datetime(prod.production_date) <= TRAIN_END].copy()
    p["wd"] = pd.to_datetime(p.production_date).dt.dayofweek
    return p.pivot_table(index="unit_id", columns="wd", values="mwh_generated", aggfunc="mean")


def health_probability(pred: pd.DataFrame) -> pd.Series:
    """Turn the Phase 3 health score into a 7-day failure probability (logistic fit on the training year).

    This lets the health-score policy run through exactly the same optimiser as the ML policy,
    so the back-test compares the risk signals, not two different rule sets."""
    from sklearn.linear_model import LogisticRegression
    tr = (pred.split == "train") & pred.health_score.notna()
    lr = LogisticRegression(C=1e6, max_iter=1000).fit(100 - pred.loc[tr, ["health_score"]].to_numpy(), pred.loc[tr, "fail_in_7d"])
    out = pd.Series(np.nan, index=pred.index)
    ok = pred.health_score.notna()
    out[ok] = lr.predict_proba(100 - pred.loc[ok, ["health_score"]].to_numpy())[:, 1]
    return out


# --------------------------------------------------------------------------
# Decision logic
# --------------------------------------------------------------------------
def best_start(day: pd.Timestamp, unit: str, profile: pd.DataFrame, p: float = 0.0, cp: pd.Series | None = None):
    """Start day in the next LEAD_DAYS_MAX days that minimises lost-MWh cost + risk of failing while waiting.

    Waiting for a weekend saves MWh (lower demand), but a high-risk asset may fail first.
    Returns (start_date, expected cost of intervening on that date)."""
    best = None
    for k in range(1, LEAD_DAYS_MAX + 1):
        c = day + pd.Timedelta(days=k)
        demand = profile.loc[unit, c.dayofweek] / profile.loc[unit].mean()
        cost = (cp.cbm_repair_usd + cp.cbm_mwh_lost * demand * ENERGY_MARGIN_USD_PER_MWH
                + (1 - (1 - p) ** (k / 7)) * cp.c_forced_usd) if cp is not None else demand
        if best is None or cost < best[1]:
            best = (c, cost)
    return best


def days_to_window(day: pd.Timestamp, unit: str, windows: pd.DataFrame):
    w = windows[(windows.unit_id == unit) & (windows.start > day)]
    return (int((w.start.iloc[0] - day).days), w.start.iloc[0], w.outage_id.iloc[0]) if len(w) else (None, None, None)


def evaluate_options(p: float, e_intervene: float, e_after_inspection: float, cp: pd.Series) -> dict:
    cf = cp.c_forced_usd
    e = {"RUN": p * cf,
         "INSPECT": INSPECTION_COST_USD + p * ((1 - INSPECTION_SENSITIVITY) * cf + INSPECTION_SENSITIVITY * e_after_inspection),
         "INTERVENE": e_intervene}
    if p < MIN_ACTION_PROB:
        e["INSPECT"] = e["INTERVENE"] = np.inf
    best = min(e, key=e.get)
    return dict(action=best, e_run=e["RUN"], e_inspect=e["INSPECT"], e_intervene=e["INTERVENE"],
                saving=e["RUN"] - e[best])


def recommend_day(day, rows, params, windows, profile, blocked, crew_log, risk_col="failure_prob_7d"):
    """Recommendations for one day across the fleet, respecting crew limits and unit bundling."""
    recs = []
    for _, r in rows.iterrows():
        cp = params.loc[r.asset_type]
        d_win, w_start, w_id = days_to_window(day, r.unit_id, windows)
        in_window = d_win is not None and d_win <= PLANNED_WINDOW_DAYS
        p = float(r[risk_col])
        if in_window:     # do the work in the planned outage: no extra MWh lost, but the asset must survive until then
            start = w_start
            e_int = cp.c_planned_in_window_usd + (1 - (1 - p) ** (d_win / 7)) * cp.c_forced_usd
        else:
            start, e_int = best_start(day, r.unit_id, profile, p, cp)
        # after an inspection (1 day) the repair starts a day later than it could have
        _, e_after = best_start(day + pd.Timedelta(days=1), r.unit_id, profile, p, cp)
        o = evaluate_options(p, e_int, e_after, cp)
        recs.append(dict(asset_id=r.asset_id, unit_id=r.unit_id, plant_id=r.plant_id, asset_type=r.asset_type,
                         failure_prob_7d=r.failure_prob_7d, health_score=r.health_score, risk_used=p, start=start,
                         in_planned_window=in_window, planned_window=w_id if in_window else None, **o))
    recs = pd.DataFrame(recs)
    if recs.empty:
        return recs
    recs["final_action"] = "RUN"
    recs["note"] = ""
    # Greedy allocation: biggest expected saving first, within crew capacity per plant per 7 days.
    for _, r in recs.sort_values("saving", ascending=False).iterrows():
        until, why = blocked.get(r.asset_id, (pd.Timestamp.min, ""))
        if r.action == "RUN" or (until > day and (why == "repaired" or r.action == "INSPECT")):
            continue    # recently repaired, or recently inspected clean (only a stronger signal re-triggers)
        kind = r.action
        if kind == "INTERVENE" and r.in_planned_window:
            recs.loc[recs.asset_id == r.asset_id, ["final_action", "note"]] = ["DEFER_TO_PLANNED_OUTAGE", r.planned_window]
            continue
        cap = CREW_INTERVENTIONS if kind == "INTERVENE" else CREW_INSPECTIONS
        used = [t for t in crew_log.get((r.plant_id, kind), []) if t > day - pd.Timedelta(days=7)]
        if len(used) >= cap:
            # Out of crew: an intervention falls back to an inspection if one is free.
            if kind == "INTERVENE":
                used_i = [t for t in crew_log.get((r.plant_id, "INSPECT"), []) if t > day - pd.Timedelta(days=7)]
                if len(used_i) < CREW_INSPECTIONS:
                    crew_log.setdefault((r.plant_id, "INSPECT"), []).append(day)
                    recs.loc[recs.asset_id == r.asset_id, ["final_action", "note"]] = ["INSPECT", "intervention crew full"]
                    continue
            recs.loc[recs.asset_id == r.asset_id, "note"] = "crew full: re-evaluate tomorrow"
            continue
        crew_log.setdefault((r.plant_id, kind), []).append(day)
        recs.loc[recs.asset_id == r.asset_id, "final_action"] = kind
    # Unit bundling: other assets of a unit already coming down get their work done in the same outage.
    down_units = set(recs.loc[recs.final_action == "INTERVENE", "unit_id"])
    bundle = recs.unit_id.isin(down_units) & recs.final_action.isin(["INSPECT"]) & ~recs.asset_id.isin(
        [a for a, (t, _) in blocked.items() if t > day])
    recs.loc[bundle, ["final_action", "note"]] = ["INTERVENE", "bundled into the same unit outage"]
    return recs


# --------------------------------------------------------------------------
# Back-test
# --------------------------------------------------------------------------
def backtest(pred, params, windows, profile, wo, registry, risk_col):
    """Run the policy day by day over the hold-out year."""
    test = pred[(pred.split == "test") & pred[risk_col].notna()].copy()
    fo = wo[(wo.wo_type_code == "FORCED_OUTAGE") & (wo.reported_ts > TRAIN_END)].copy()
    fo["day"] = fo.reported_ts.dt.normalize()
    cbm = wo[(wo.wo_type_code == "CONDITION_BASED") & (wo.start_ts > TRAIN_END)].copy()
    blocked, crew_log, actions, daily = {}, {}, [], []
    for day, rows in test.groupby("date"):
        rows = rows[~rows.asset_id.isin([a for a, (t, why) in blocked.items() if t > day and why == "repaired"])]
        recs = recommend_day(day, rows, params, windows, profile, blocked, crew_log, risk_col)
        if recs.empty:
            continue
        daily.append(recs.assign(date=day))
        for _, r in recs[recs.final_action != "RUN"].iterrows():
            start = r.start
            nxt = fo[(fo.asset_id == r.asset_id) & (fo.day > day)].sort_values("day").head(1)
            fault_ahead = len(nxt) and (nxt.day.iloc[0] - day).days <= AVERT_WINDOW_DAYS
            cbm_ahead = ((cbm.asset_id == r.asset_id) & (cbm.start_ts > day)
                         & (cbm.start_ts <= day + pd.Timedelta(days=AVERT_WINDOW_DAYS))).any()
            if r.final_action == "INSPECT":
                confirmed = bool(fault_ahead or cbm_ahead) and _det_sensitivity(r.asset_id, day)
                actions.append(dict(date=day, asset_id=r.asset_id, action="INSPECT", cost=INSPECTION_COST_USD,
                                    confirmed=confirmed))
                if confirmed:      # confirmed fault -> repair on the best day after the inspection
                    start, _ = best_start(day + pd.Timedelta(days=1), r.unit_id, profile, r.risk_used, params.loc[r.asset_type])
                    r = r.copy()
                    r["final_action"] = "INTERVENE"
                else:
                    blocked[r.asset_id] = (day + pd.Timedelta(days=BLOCK_AFTER_INSPECTION), "inspected")
                    continue
            cp = params.loc[r.asset_type]
            in_win = r.final_action == "DEFER_TO_PLANNED_OUTAGE"
            averted = bool(len(nxt) and nxt.day.iloc[0] > start and (nxt.day.iloc[0] - start).days <= AVERT_WINDOW_DAYS)
            dup_cbm = bool(cbm_ahead) and not averted       # the plant's own CBM would have caught it anyway
            cost = 0.0 if dup_cbm else (cp.c_planned_in_window_usd if in_win else cp.c_planned_usd)
            actions.append(dict(date=day, asset_id=r.asset_id, action=r.final_action, start=start, cost=cost,
                                averted_wo=nxt.work_order_id.iloc[0] if averted else None, duplicate_of_cbm=dup_cbm,
                                mwh_lost=0.0 if (in_win or dup_cbm) else params.loc[r.asset_type, "cbm_mwh_lost"]))
            blocked[r.asset_id] = (start + pd.Timedelta(days=BLOCK_AFTER_INTERVENTION), "repaired")
    return pd.DataFrame(actions), pd.concat(daily, ignore_index=True)


def _det_sensitivity(asset_id: str, day: pd.Timestamp) -> bool:
    """Deterministic stand-in for an inspection that finds a real fault 80% of the time."""
    h = (sum(map(ord, asset_id)) * 31 + day.dayofyear * 17) % 100
    return h < INSPECTION_SENSITIVITY * 100


def summarise(actions: pd.DataFrame, wo: pd.DataFrame, params: pd.DataFrame, registry: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    fo = wo[(wo.wo_type_code == "FORCED_OUTAGE") & (wo.reported_ts > TRAIN_END)].copy()
    fo["c_total"] = fo.total_cost_usd + fo.dispatch_penalty_usd + fo.mwh_lost * ENERGY_MARGIN_USD_PER_MWH
    averted = set(actions.get("averted_wo", pd.Series(dtype=object)).dropna())
    fo["averted"] = fo.work_order_id.isin(averted)
    interventions = actions[actions.action.isin(["INTERVENE", "DEFER_TO_PLANNED_OUTAGE"])] if len(actions) else actions
    insp = actions[actions.action == "INSPECT"] if len(actions) else actions
    wasted = interventions[interventions.averted_wo.isna() & ~interventions.duplicate_of_cbm.astype(bool)] if len(interventions) else interventions
    res = dict(
        forced_outages=int(len(fo)), averted=int(fo.averted.sum()),
        forced_cost_remaining_usd=round(float(fo.loc[~fo.averted, "c_total"].sum()), 0),
        forced_cost_avoided_usd=round(float(fo.loc[fo.averted, "c_total"].sum()), 0),
        forced_mwh_avoided=round(float(fo.loc[fo.averted, "mwh_lost"].sum()), 0),
        interventions=int(len(interventions)), interventions_unneeded=int(len(wasted)),
        inspections=int(len(insp)),
        intervention_cost_usd=round(float(interventions.cost.sum()) if len(interventions) else 0.0, 0),
        inspection_cost_usd=round(float(insp.cost.sum()) if len(insp) else 0.0, 0),
        intervention_mwh_lost=round(float(interventions.mwh_lost.sum()) if len(interventions) else 0.0, 0),
    )
    res["total_cost_usd"] = res["forced_cost_remaining_usd"] + res["intervention_cost_usd"] + res["inspection_cost_usd"]
    res["net_mwh_saved"] = res["forced_mwh_avoided"] - res["intervention_mwh_lost"]
    return res, fo


def main():
    ap = argparse.ArgumentParser(description="Maintenance scheduling recommendations and back-test.")
    root = Path(__file__).resolve().parents[1]
    ap.add_argument("--data", default=str(root / "data"))
    args = ap.parse_args()
    data = Path(args.data)
    proc, out = data / "processed", data / "models"

    print("Loading inputs ...")
    registry = pd.read_csv(proc / "asset_registry_clean.csv")
    wo = pd.read_csv(proc / "maintenance_work_orders_clean.csv", parse_dates=["reported_ts", "start_ts", "end_ts"])
    prod = pd.read_csv(proc / "production_daily_clean.csv")
    pred = pd.read_csv(out / "failure_predictions_daily.csv", parse_dates=["date"])
    pred["plant_id"] = pred.asset_id.map(registry.set_index("asset_id")["plant_id"])

    params = cost_parameters(wo, registry)
    params.to_csv(out / "maintenance_cost_parameters.csv", index=False)
    params = params.set_index("asset_type")
    windows = planned_windows(wo)
    profile = demand_profile(prod)
    print(params[["c_forced_usd", "c_planned_usd", "c_planned_in_window_usd"]].to_string())

    print("Back-testing on the hold-out year (ML policy, health-score policy) ...")
    pred["health_prob_7d"] = health_probability(pred)
    act_ml, daily_ml = backtest(pred, params, windows, profile, wo, registry, "failure_prob_7d")
    act_hs, _ = backtest(pred, params, windows, profile, wo, registry, "health_prob_7d")
    s_ml, fo_ml = summarise(act_ml, wo, params, registry)
    s_hs, fo_hs = summarise(act_hs, wo, params, registry)
    fo = wo[(wo.wo_type_code == "FORCED_OUTAGE") & (wo.reported_ts > TRAIN_END)]
    actual = dict(forced_outages=int(len(fo)), averted=0,
                  forced_cost_remaining_usd=round(float((fo.total_cost_usd + fo.dispatch_penalty_usd
                                                        + fo.mwh_lost * ENERGY_MARGIN_USD_PER_MWH).sum()), 0),
                  interventions=0, inspections=0, intervention_cost_usd=0.0, inspection_cost_usd=0.0)
    actual["total_cost_usd"] = actual["forced_cost_remaining_usd"]
    for s in (s_ml, s_hs):
        s["saving_vs_actual_usd"] = actual["total_cost_usd"] - s["total_cost_usd"]
        s["saving_vs_actual_pct"] = round(100 * s["saving_vs_actual_usd"] / actual["total_cost_usd"], 1)
    summary = dict(model_version="sched-v1", assumptions=dict(
        energy_margin_usd_per_mwh=ENERGY_MARGIN_USD_PER_MWH, inspection_cost_usd=INSPECTION_COST_USD,
        inspection_sensitivity=INSPECTION_SENSITIVITY, crew_interventions_per_plant_week=CREW_INTERVENTIONS,
        crew_inspections_per_plant_week=CREW_INSPECTIONS, avert_window_days=AVERT_WINDOW_DAYS,
        planned_window_days=PLANNED_WINDOW_DAYS, min_action_probability=MIN_ACTION_PROB),
        actual_history=actual, health_score_policy=s_hs, ml_optimised_policy=s_ml)
    (out / "scheduler_backtest.json").write_text(json.dumps(summary, indent=2, default=float))
    pol = pd.DataFrame([dict(policy=k, **{c: v.get(c) for c in [
        "forced_outages", "averted", "interventions", "interventions_unneeded", "inspections",
        "forced_cost_remaining_usd", "intervention_cost_usd", "inspection_cost_usd", "total_cost_usd"]})
        for k, v in [("Actual history", actual), ("Health-score policy", s_hs), ("ML-optimised policy", s_ml)]])
    pol["interventions_unneeded"] = pol["interventions_unneeded"].astype("Int64")
    pol.to_csv(out / "scheduler_backtest_policy.csv", index=False, float_format="%.0f")
    ev = fo_ml[["work_order_id", "asset_id", "reported_ts", "failure_mode_code", "c_total", "averted"]].rename(
        columns={"averted": "averted_by_ml_policy", "c_total": "forced_cost_usd"})
    ev["averted_by_health_policy"] = ev.work_order_id.isin(set(fo_hs.loc[fo_hs.averted, "work_order_id"]))
    ev.to_csv(out / "scheduler_backtest_events.csv", index=False)
    act_ml.to_csv(out / "scheduler_backtest_actions.csv", index=False)

    # Daily recommendations for every scored asset-day of the hold-out year (for Power BI).
    rec = daily_ml.rename(columns={"saving": "expected_saving_usd", "start": "recommended_start_date"})
    rec["recommended_action"] = rec["final_action"]
    rec.loc[rec.recommended_action == "RUN", "recommended_start_date"] = pd.NaT
    rec = rec.replace([np.inf, -np.inf], np.nan)
    cols = ["date", "asset_id", "unit_id", "plant_id", "asset_type", "failure_prob_7d", "health_score",
            "recommended_action", "recommended_start_date", "note", "e_run", "e_inspect", "e_intervene", "expected_saving_usd"]
    rec[cols].to_csv(out / "maintenance_recommendations_daily.csv", index=False, float_format="%.4f")

    # Plans for a given day, with no crew already booked (the planner's "what now" list).
    def plan_for(day):
        rows = pred[(pred.date == day) & pred.failure_prob_7d.notna()]
        p = recommend_day(day, rows, params, windows, profile, {}, {})
        p = p.sort_values(["failure_prob_7d"], ascending=False)
        p["priority"] = range(1, len(p) + 1)
        p.loc[p.final_action == "RUN", "start"] = pd.NaT
        p = p.replace([np.inf, -np.inf], np.nan)
        return p[["priority", "asset_id", "asset_type", "unit_id", "failure_prob_7d", "health_score", "final_action",
                  "start", "note", "e_run", "e_intervene", "saving"]].rename(
            columns={"final_action": "recommended_action", "start": "recommended_start_date",
                     "saving": "expected_saving_usd"})

    latest = pred.date.max()
    plan_for(latest).to_csv(out / "maintenance_plan_latest.csv", index=False, float_format="%.4f")
    ex = plan_for(EXAMPLE_DAY)
    ex.to_csv(out / "maintenance_plan_example.csv", index=False, float_format="%.4f")

    print(f"\nActual history      : {actual['forced_outages']} forced outages, total ${actual['total_cost_usd']:,.0f}")
    for name, s in [("Health-score policy", s_hs), ("ML-optimised policy", s_ml)]:
        print(f"{name:20s}: averted {s['averted']}/{s['forced_outages']}, {s['interventions']} interventions "
              f"({s['interventions_unneeded']} unneeded), {s['inspections']} inspections, total ${s['total_cost_usd']:,.0f} "
              f"(saves {s['saving_vs_actual_pct']}%)")
    print(f"\nPlan for {EXAMPLE_DAY.date()} (top 5):")
    print(ex.head(5).to_string(index=False))
    print(f"\nOutputs written to {out}")


if __name__ == "__main__":
    main()
