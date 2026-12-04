#!/usr/bin/env python3
"""
Smart Power Plant Predictive Maintenance Platform
Phase 4, Model 1: equipment failure prediction (7-day horizon) and fleet risk ranking

Answers "Which power plant assets are most likely to fail next?" with a calibrated
probability that each asset has a forced outage in the next 7 days.

Method
  * Model table: data/features/asset_daily_features.csv (Phase 3), one row per asset per day.
    Scored rows: asset not in outage all day and ran in the last 7 days.
  * Candidates: logistic regression on a curated list of condition features (linear,
    interpretable), gradient-boosted trees on all features (HistGradientBoostingClassifier,
    handles missing lab values natively) with and without class balancing, and an equal
    blend of the logistic regression and the boosted trees.
  * Model selection uses ONLY the training year, with expanding-window time-series
    cross-validation (train on months 1..k, validate on the next 2 months). The
    hold-out year is touched once, for the final evaluation.
  * The chosen model's scores are calibrated to real probabilities with Platt scaling
    fitted on cross-fitted training-year predictions (2-month blocks).
  * Comparison: Phase 3 Asset Health Score on the same rows and the same alert budget.

Outputs (data/models/)
  failure_predictions_daily.csv   asset x day probability, risk band, fleet rank
  failure_model_metrics.json      CV results, hold-out metrics, thresholds
  feature_importance.csv          permutation importance on the hold-out year
  calibration_table.csv           predicted vs observed failure rate by probability bin
  ../../models/failure_model.pkl  fitted model + calibrator + feature list

Usage:
    python src/model_failure_prediction.py [--data DATA_DIR]
"""
from __future__ import annotations

import argparse
import json
import pickle
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore", category=UserWarning)

TRAIN_END = pd.Timestamp("2025-11-30")
LABEL = "fail_in_7d"
SEED = 42

# Columns that are identifiers, labels or future information: never model inputs.
NON_FEATURES = {
    "asset_id", "date", "unit_id", "asset_type", "split", "in_outage",
    "next_failure_date", "next_failure_mode", "next_failure_wo", "days_to_next_failure",
    "fail_in_7d", "fault_confirmed_7d", "fail_in_14d", "health_band", "health_main_driver",
    # Partial-outage hours mark the first / last day of an outage. They say "the asset is
    # entering or leaving an outage", not anything about its condition, so they are left out.
    "outage_hours",
}

# Risk bands on the calibrated 7-day failure probability.
BANDS = [(0.30, "Critical"), (0.10, "High"), (0.03, "Elevated"), (0.0, "Low")]


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def load_model_table(path: Path) -> pd.DataFrame:
    d = pd.read_csv(path, parse_dates=["date", "next_failure_date"], low_memory=False)
    d["scored"] = ~d["in_outage"] & (d["running_hours_7d"] > 0)
    return d


def feature_matrix(d: pd.DataFrame) -> pd.DataFrame:
    num = [c for c in d.columns if c not in NON_FEATURES | {"scored"} and d[c].dtype != object]
    X = d[num].astype(float).copy()
    for t in ["BFP", "GEN", "GSU", "GT", "ST"]:
        X[f"type_{t}"] = (d["asset_type"] == t).astype(float)
    return X


# Curated condition features: health-score components, the strongest trend / level signals
# from the Phase 3 EDA, oil and insulation tests, history and asset type. Used by the linear
# model, where a short, interpretable list matters more than for trees.
CURATED = [
    "health_score", "hs_thermal", "hs_vibration", "hs_trend", "hs_electrical", "hs_process",
    "bearing_dev_7d", "bearing_dev_max", "bearing_dev_delta_7v30", "bearing_dev_slope_14d",
    "vib_p95_7d", "vib_p95_delta_7v30", "vib_p95_slope_14d", "vib_std_7d", "vib_iso_zone_num",
    "winding_dev_7d", "winding_dev_max_7d", "winding_dev_delta_7v30", "winding_dev_slope_14d",
    "top_oil_dev_max_7d", "hotspot_spike_hours_7d", "pressure_dev_7d",
    "tdcg_ppm", "acetylene_ppm", "oil_moisture_ppm", "oil_dielectric_kv", "tdcg_rate_per_30d",
    "polarization_index", "thd_pct_7d", "forced_outages_prev_365d", "asset_age_years",
    "type_BFP", "type_GEN", "type_GSU", "type_GT", "type_ST",
]

HGB_PARAMS = dict(max_iter=300, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=40,
                  l2_regularization=1.0, random_state=SEED)


def _logreg():
    return make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler(),
                         LogisticRegression(C=0.05, max_iter=5000))


class Ensemble(ClassifierMixin, BaseEstimator):
    """Average of the curated logistic regression and gradient boosting on all features."""

    def __init__(self, curated_idx):
        self.curated_idx = curated_idx

    def fit(self, X, y):
        self.lr = _logreg().fit(X.iloc[:, self.curated_idx], y)
        self.gb = HistGradientBoostingClassifier(**HGB_PARAMS).fit(X, y)
        self.classes_ = np.array([0, 1])
        return self

    def predict_proba(self, X):
        return 0.5 * self.lr.predict_proba(X.iloc[:, self.curated_idx]) + 0.5 * self.gb.predict_proba(X)


class OnColumns(ClassifierMixin, BaseEstimator):
    """Wraps a model so it sees only a subset of columns (keeps one feature matrix everywhere)."""

    def __init__(self, model, idx):
        self.model, self.idx = model, idx

    def fit(self, X, y):
        self.model.fit(X.iloc[:, self.idx], y)
        self.classes_ = np.array([0, 1])
        return self

    def predict_proba(self, X):
        return self.model.predict_proba(X.iloc[:, self.idx])


def candidates(columns: list[str]) -> dict:
    cur = [columns.index(c) for c in CURATED if c in columns]
    return {
        "logistic_regression_curated": lambda: OnColumns(_logreg(), cur),
        "gradient_boosting": lambda: HistGradientBoostingClassifier(**HGB_PARAMS),
        "gradient_boosting_balanced": lambda: HistGradientBoostingClassifier(class_weight="balanced", **HGB_PARAMS),
        "ensemble_lr_plus_gb": lambda: Ensemble(cur),
    }


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------
def failure_events(d: pd.DataFrame, split: str) -> pd.DataFrame:
    """One row per forced outage in the split (asset, reported date)."""
    f = d[(d["split"] == split) & d["days_to_next_failure"].eq(1)]
    return f[["asset_id", "next_failure_date", "next_failure_mode"]].drop_duplicates().reset_index(drop=True)


def event_metrics(rows: pd.DataFrame, alert: np.ndarray, events: pd.DataFrame) -> dict:
    """Event-level hit rate + alert precision, same definitions as the Phase 3 health score."""
    r = rows.assign(alert=alert)
    warned, lead = 0, []
    for _, f in events.iterrows():
        w = r[(r.asset_id == f.asset_id) & r.date.between(f.next_failure_date - pd.Timedelta(days=7),
                                                          f.next_failure_date - pd.Timedelta(days=1))]
        if w.alert.any():
            warned += 1
            lead.append((f.next_failure_date - w.loc[w.alert, "date"].min()).days)
    a = r[r.alert]
    early = (a["fault_confirmed_7d"].astype(bool) | a["days_to_next_failure"].between(0, 21))
    return dict(failures=len(events), warned=warned, hit_rate_pct=round(100 * warned / max(len(events), 1), 1),
                alert_days=int(len(a)),
                alert_precision_pct=round(100 * a[LABEL].mean(), 1) if len(a) else None,
                alert_precision_incl_cbm_pct=round(100 * a["fault_confirmed_7d"].mean(), 1) if len(a) else None,
                alerts_followed_by_fault_21d_pct=round(100 * early.mean(), 1) if len(a) else None,
                median_lead_days=float(np.median(lead)) if lead else None)


def top_budget(score: np.ndarray, budget: int) -> np.ndarray:
    """Alert on the `budget` highest-risk asset-days (ties broken by order)."""
    order = np.argsort(-score, kind="stable")
    alert = np.zeros(len(score), dtype=bool)
    alert[order[:budget]] = True
    return alert


def daily_topk_capture(rows: pd.DataFrame, score: np.ndarray, k: int = 3) -> dict:
    """On each pre-failure day, is the failing asset among the fleet's top-k riskiest?"""
    r = rows.assign(score=score)
    r["rank"] = r.groupby("date")["score"].rank(ascending=False, method="first")
    pre = r[r[LABEL] == 1]
    return dict(prefailure_days=int(len(pre)), in_top_k=int((pre["rank"] <= k).sum()),
                pct=round(100 * (pre["rank"] <= k).mean(), 1))


# --------------------------------------------------------------------------
# Training
# --------------------------------------------------------------------------
def time_folds(dates: pd.Series) -> list[tuple[np.ndarray, np.ndarray]]:
    """Expanding window inside the training year: fit on months 1..k, validate on k+1..k+2."""
    month = (dates.dt.year - dates.min().year) * 12 + dates.dt.month - dates.min().month
    folds = []
    for k in (4, 6, 8, 10):
        fit, val = (month < k).to_numpy(), ((month >= k) & (month < k + 2)).to_numpy()
        folds.append((fit, val))
    return folds


def cross_validate(X: pd.DataFrame, y: pd.Series, dates: pd.Series) -> tuple[dict, dict]:
    res, oof = {}, {}
    for name, make in candidates(list(X.columns)).items():
        p = np.full(len(y), np.nan)
        for fit, val in time_folds(dates):
            if y[fit].sum() < 5 or y[val].sum() == 0:
                continue
            m = make().fit(X[fit], y[fit])
            p[val] = m.predict_proba(X[val])[:, 1]
        ok = ~np.isnan(p)
        res[name] = dict(cv_roc_auc=round(roc_auc_score(y[ok], p[ok]), 3),
                         cv_avg_precision=round(average_precision_score(y[ok], p[ok]), 3),
                         cv_rows=int(ok.sum()), cv_positives=int(y[ok].sum()))
        oof[name] = p
    return res, oof


class PlattCalibrator:
    """Maps a raw model score to a probability: sigmoid(a * logit(score) + b)."""

    def fit(self, raw: np.ndarray, y: np.ndarray):
        self.lr = LogisticRegression(C=1e6, max_iter=1000).fit(self._z(raw), y)
        return self

    @staticmethod
    def _z(raw):
        p = np.clip(raw, 1e-6, 1 - 1e-6)
        return np.log(p / (1 - p)).reshape(-1, 1)

    def predict(self, raw: np.ndarray) -> np.ndarray:
        return self.lr.predict_proba(self._z(raw))[:, 1]


def risk_band(p: pd.Series) -> pd.Series:
    out = pd.Series("Low", index=p.index, dtype=object)
    for thr, name in reversed(BANDS):
        out[p >= thr] = name
    return out.where(p.notna(), "Not scored")


def calibration_table(p: np.ndarray, y: np.ndarray) -> pd.DataFrame:
    bins = [0, 0.01, 0.03, 0.10, 0.30, 1.0]
    cut = pd.cut(p, bins, include_lowest=True)
    t = pd.DataFrame({"bin": cut, "p": p, "y": y}).groupby("bin", observed=True).agg(
        asset_days=("y", "size"), mean_predicted=("p", "mean"), observed_rate=("y", "mean"))
    return t.round(4).reset_index().astype({"bin": str})


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Train and evaluate the 7-day failure prediction model.")
    root = Path(__file__).resolve().parents[1]
    ap.add_argument("--data", default=str(root / "data"))
    args = ap.parse_args()
    data = Path(args.data)
    out = data / "models"
    out.mkdir(parents=True, exist_ok=True)
    (root / "models").mkdir(exist_ok=True)

    print("Loading the Phase 3 feature table ...")
    d = load_model_table(data / "features" / "asset_daily_features.csv")
    X_all = feature_matrix(d)
    tr = (d["split"] == "train") & d["scored"]
    te = (d["split"] == "test") & d["scored"]
    trd = d[tr].sort_values("date")
    Xtr, ytr = X_all.loc[trd.index], trd[LABEL].astype(int)
    print(f"  features: {X_all.shape[1]}  train rows: {len(trd):,} ({ytr.sum()} positive)  "
          f"hold-out rows: {te.sum():,} ({int(d.loc[te, LABEL].sum())} positive)")

    print("Time-series cross-validation on the training year ...")
    cv, oof = cross_validate(Xtr.reset_index(drop=True), ytr.reset_index(drop=True), trd["date"].reset_index(drop=True))
    for k, v in cv.items():
        print(f"  {k:28s} CV ROC-AUC {v['cv_roc_auc']:.3f}  CV avg precision {v['cv_avg_precision']:.3f}")
    best = max(cv, key=lambda k: cv[k]["cv_avg_precision"])
    print(f"  selected: {best} (highest CV average precision)")

    # Calibrate on cross-fitted predictions: six 2-month blocks, each scored by a model fitted on
    # the other ten months. These models see almost as much data as the final model, so their
    # scores sit on the same scale (forward-only folds start from 4 months and are too weak,
    # which made the calibrated probabilities run high). Still training-year data only.
    make = candidates(list(Xtr.columns))[best]
    Xr, yr = Xtr.reset_index(drop=True), ytr.reset_index(drop=True)
    block = (((trd["date"].dt.year - trd["date"].min().year) * 12 + trd["date"].dt.month
              - trd["date"].min().month) // 2).to_numpy()
    xfit = np.zeros(len(yr))
    for b in np.unique(block):
        m = make().fit(Xr[block != b], yr[block != b])
        xfit[block == b] = m.predict_proba(Xr[block == b])[:, 1]
    cal = PlattCalibrator().fit(xfit, yr.to_numpy())
    model = make().fit(Xtr, ytr)

    # Alert threshold: the Critical band (p >= 0.30). Its alert volume on the training
    # out-of-fold predictions sets the budget used for the like-for-like comparison.
    crit_thr = BANDS[0][0]

    print("Scoring every asset-day ...")
    raw = np.full(len(d), np.nan)
    raw[d["scored"].to_numpy()] = model.predict_proba(X_all[d["scored"]])[:, 1]
    d["failure_prob_7d"] = np.where(d["scored"], cal.predict(np.nan_to_num(raw, nan=0.5)), np.nan)
    d["risk_band"] = risk_band(d["failure_prob_7d"])
    d["fleet_risk_rank"] = d.groupby("date")["failure_prob_7d"].rank(ascending=False, method="first")
    d["prediction_type"] = np.where(d["split"] == "train", "in_sample", "out_of_sample")

    # ---------------- Hold-out evaluation ----------------
    print("Evaluating on the hold-out year ...")
    rows = d[te]
    p, y = rows["failure_prob_7d"].to_numpy(), rows[LABEL].astype(int).to_numpy()
    hs_risk = (100 - rows["health_score"].fillna(100)).to_numpy() / 100
    events = failure_events(d, "test")
    model_alert = p >= crit_thr
    budget = int(model_alert.sum())
    holdout = {
        "rows": int(len(rows)), "positives": int(y.sum()), "failures": len(events),
        "model": dict(roc_auc=round(roc_auc_score(y, p), 3), avg_precision=round(average_precision_score(y, p), 3),
                      brier=round(brier_score_loss(y, p), 4)),
        "health_score_v1": dict(roc_auc=round(roc_auc_score(y, hs_risk), 3),
                                avg_precision=round(average_precision_score(y, hs_risk), 3)),
        "base_rate": round(float(y.mean()), 4),
        "critical_threshold": crit_thr,
        "model_at_critical": event_metrics(rows, model_alert, events),
        "health_score_below_40": event_metrics(rows, (rows["health_score"] < 40).to_numpy(), events),
        "same_budget_comparison": {},
        "daily_top3_capture": dict(model=daily_topk_capture(rows, p), health_score_v1=daily_topk_capture(rows, hs_risk)),
    }
    for b in sorted({budget, 100, 186, 300}):
        holdout["same_budget_comparison"][str(b)] = dict(
            model=event_metrics(rows, top_budget(p, b), events),
            health_score_v1=event_metrics(rows, top_budget(hs_risk + 1e-9 * np.arange(len(hs_risk)), b), events))

    # Which failures were missed, and why
    miss = []
    for _, f in events.iterrows():
        w = rows[(rows.asset_id == f.asset_id) & rows.date.between(f.next_failure_date - pd.Timedelta(days=7),
                                                                   f.next_failure_date - pd.Timedelta(days=1))]
        miss.append(dict(asset_id=f.asset_id, failure_date=str(f.next_failure_date.date()), failure_mode=f.next_failure_mode,
                         max_prob_7d_before=round(float(w["failure_prob_7d"].max()), 3) if len(w) else None,
                         min_health_7d_before=round(float(w["health_score"].min()), 1) if len(w) else None,
                         warned_by_model=bool((w["failure_prob_7d"] >= crit_thr).any())))
    pd.DataFrame(miss).to_csv(out / "holdout_failure_events.csv", index=False)

    cal_tbl = calibration_table(p, y)
    cal_tbl.to_csv(out / "calibration_table.csv", index=False)

    print("Permutation importance on the hold-out year (average precision drop) ...")
    Xte = X_all[te]
    pi = permutation_importance(model, Xte, y, scoring="average_precision", n_repeats=5, random_state=SEED, n_jobs=-1)
    imp = pd.DataFrame({"feature": Xte.columns, "importance_mean": pi.importances_mean, "importance_std": pi.importances_std})
    imp = imp.sort_values("importance_mean", ascending=False).round(4)
    imp.to_csv(out / "feature_importance.csv", index=False)

    metrics = dict(model_version="failure-v1", label=LABEL, horizon_days=7, train_end=str(TRAIN_END.date()),
                   n_features=int(X_all.shape[1]), cross_validation=cv, selected_model=best,
                   risk_bands={name: thr for thr, name in BANDS}, holdout=holdout)
    (out / "failure_model_metrics.json").write_text(json.dumps(metrics, indent=2))
    with open(root / "models" / "failure_model.pkl", "wb") as fh:
        pickle.dump(dict(model=model, calibrator=cal, features=list(X_all.columns), version="failure-v1"), fh)

    keep = ["asset_id", "date", "unit_id", "asset_type", "split", "prediction_type", "failure_prob_7d", "risk_band",
            "fleet_risk_rank", "health_score", "health_band", "health_main_driver", "hs_thermal", "hs_vibration",
            "hs_trend", "hs_electrical", "hs_process", "vib_p95_7d", "bearing_dev_7d", "winding_dev_7d",
            "top_oil_dev_7d", "fail_in_7d", "days_to_next_failure"]
    d[keep].to_csv(out / "failure_predictions_daily.csv", index=False, float_format="%.5g")

    m, h = holdout["model_at_critical"], holdout["health_score_below_40"]
    print(f"\nHold-out ROC-AUC {holdout['model']['roc_auc']}  avg precision {holdout['model']['avg_precision']} "
          f"(health score {holdout['health_score_v1']['roc_auc']} / {holdout['health_score_v1']['avg_precision']})")
    print(f"Critical (p >= {crit_thr}): warned {m['warned']}/{m['failures']} with {m['alert_days']} alert days, "
          f"precision {m['alert_precision_pct']}%  | health < 40: {h['warned']}/{h['failures']}, "
          f"{h['alert_days']} days, {h['alert_precision_pct']}%")
    last = d[d.date == d.date.max()].sort_values("fleet_risk_rank").head(5)
    print("\nMost likely to fail next (last day of data):")
    print(last[["asset_id", "failure_prob_7d", "risk_band", "health_score", "health_main_driver"]].to_string(index=False))
    print(f"\nOutputs written to {out}")


if __name__ == "__main__":
    main()
