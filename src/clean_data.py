#!/usr/bin/env python3
"""
Smart Power Plant Predictive Maintenance Platform
Phase 2: data profiling, validation and cleaning

Reads the raw extracts in data/raw/, runs data-quality checks, applies the
cleaning rules documented in docs/04_data_quality_report.md and
docs/05_source_to_target_mapping.md, and writes warehouse-ready files to
data/processed/:

    asset_registry_clean.csv
    failure_mode_catalog_clean.csv
    scada_sensor_clean.csv
    maintenance_work_orders_clean.csv
    production_daily_clean.csv
    quality_reliability_reports_clean.csv
    dq_issue_log.csv        one row per record-level issue found and the action taken
    dq_profile.csv          column profile (null %, min, max, distinct) before and after cleaning
    dq_summary.json         check-by-check counts, DQ dimension scores, reconciliation results

Raw files are never modified. Every cleaned row carries a `dq_issue_code`
(pipe-separated, empty = clean) so each fix is traceable in Power BI.

Usage:
    python src/clean_data.py                 # uses ./data
    python src/clean_data.py --data /path/to/data
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

SENTINEL = -9999.0
SENSOR_COLS = ["load_mw", "rpm", "bearing_temp_c", "shaft_vibration_mm_s", "winding_temp_c",
               "top_oil_temp_c", "process_pressure_bar", "ambient_temp_c"]

# Which SCADA tags exist for each asset type (everything else must be blank).
APPLICABLE = {
    "GT":  {"load_mw", "rpm", "bearing_temp_c", "shaft_vibration_mm_s", "process_pressure_bar", "ambient_temp_c"},
    "ST":  {"load_mw", "rpm", "bearing_temp_c", "shaft_vibration_mm_s", "process_pressure_bar", "ambient_temp_c"},
    "GEN": {"load_mw", "rpm", "bearing_temp_c", "shaft_vibration_mm_s", "winding_temp_c", "ambient_temp_c"},
    "GSU": {"load_mw", "winding_temp_c", "top_oil_temp_c", "ambient_temp_c"},
    "BFP": {"load_mw", "rpm", "bearing_temp_c", "shaft_vibration_mm_s", "winding_temp_c", "process_pressure_bar", "ambient_temp_c"},
}

# Physical plausibility limits (anything outside is a sensor / transmission fault).
PHYSICAL_LIMITS = {
    "rpm": (0, 7000), "bearing_temp_c": (-30, 200), "shaft_vibration_mm_s": (0, 50),
    "winding_temp_c": (-30, 250), "top_oil_temp_c": (-30, 150), "process_pressure_bar": (0, 250),
    "ambient_temp_c": (-40, 50),
}

# ISO 10816-3 zone boundaries (mm/s RMS, rigid foundation) for Group 1 machines
# and Group 3 pumps: A/B 2.3, B/C 4.5, C/D 7.1.
ISO_ZONES = (2.3, 4.5, 7.1)

WO_TYPE_MAP = {
    "FORCED_OUTAGE": "FORCED_OUTAGE", "FORCED OUTAGE": "FORCED_OUTAGE", "FORCED": "FORCED_OUTAGE", "FO": "FORCED_OUTAGE",
    "PLANNED_OUTAGE": "PLANNED_OUTAGE", "PLANNED OUTAGE": "PLANNED_OUTAGE", "PLANNED": "PLANNED_OUTAGE", "PO": "PLANNED_OUTAGE",
    "PREVENTIVE": "PREVENTIVE", "PREVENTIVE MAINT.": "PREVENTIVE", "PM": "PREVENTIVE",
    "CONDITION_BASED": "CONDITION_BASED", "CONDITION BASED": "CONDITION_BASED", "CBM": "CONDITION_BASED",
    "PREDICTIVE": "CONDITION_BASED",
}
RESULT_MAP = {"PASS": "PASS", "P": "PASS", "WARN": "WARN", "WARNING": "WARN", "FAIL": "FAIL", "FAILED": "FAIL", "F": "FAIL"}
ID_PATTERN = re.compile(r"^(GT|ST|GEN|GSU|BFP)-?(\d{3}[AB]?)$")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
class IssueLog:
    def __init__(self):
        self.rows: list[dict] = []
        self.counts: dict[str, dict] = {}

    def add(self, source, check, dimension, n, action, keys=None, column=None, detail=None):
        """Record a check result; optionally one log row per affected record key."""
        self.counts[f"{source}.{check}"] = dict(source=source, check=check, dq_dimension=dimension,
                                               records_affected=int(n), action=action)
        if keys is not None:
            for k in keys:
                self.rows.append(dict(source=source, check=check, dq_dimension=dimension, record_key=k,
                                      column=column, detail=detail, action=action))

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=["source", "check", "dq_dimension", "record_key", "column", "detail", "action"])


def normalize_asset_id(s: pd.Series) -> pd.Series:
    def fix(v):
        if pd.isna(v):
            return v
        v = str(v).strip().upper()
        m = ID_PATTERN.match(v)
        return f"{m.group(1)}-{m.group(2)}" if m else v
    return s.map(fix)


def add_code(codes: pd.Series, mask, code: str) -> pd.Series:
    mask = np.asarray(mask, dtype=bool)
    out = codes.copy()
    cur = out[mask]
    out[mask] = np.where(cur == "", code, cur + "|" + code)
    return out


def profile(df: pd.DataFrame, source: str, stage: str) -> pd.DataFrame:
    rows = []
    for c in df.columns:
        s = df[c]
        num = pd.to_numeric(s, errors="coerce") if s.dtype != object else pd.Series(dtype=float)
        rows.append(dict(source=source, stage=stage, column=c, rows=len(s), nulls=int(s.isna().sum()),
                         null_pct=round(100 * s.isna().mean(), 3), distinct=int(s.nunique(dropna=True)),
                         min=num.min() if len(num) else None, max=num.max() if len(num) else None))
    return pd.DataFrame(rows)


def runs(mask: np.ndarray):
    """Yield (start, end_exclusive) index pairs of consecutive True runs."""
    if not mask.any():
        return
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
        yield a, b


# --------------------------------------------------------------------------
# Asset registry and failure catalog
# --------------------------------------------------------------------------
def clean_registry(raw: pd.DataFrame, log: IssueLog) -> pd.DataFrame:
    df = raw.copy()
    miss = df["manufacturer"].isna()
    log.add("asset_registry", "missing_manufacturer", "Completeness", miss.sum(), "Set to 'Unknown'",
            keys=df.loc[miss, "asset_id"], column="manufacturer")
    df["manufacturer"] = df["manufacturer"].fillna("Unknown")
    dup = df["asset_id"].duplicated()
    log.add("asset_registry", "duplicate_asset_id", "Uniqueness", dup.sum(), "None needed" if not dup.any() else "Dropped")
    df = df[~dup]
    df["asset_class"] = np.where(df["asset_type"] == "GSU", "Static", "Rotating")
    rotating = df["asset_class"] == "Rotating"
    for col, v in zip(["vib_zone_ab_mm_s", "vib_zone_bc_mm_s", "vib_zone_cd_mm_s"], ISO_ZONES):
        df[col] = np.where(rotating, v, np.nan)
    df["rated_speed_rpm"] = df["rated_speed_rpm"].astype("Int64")
    return df


# --------------------------------------------------------------------------
# SCADA
# --------------------------------------------------------------------------
def detect_fahrenheit(df: pd.DataFrame) -> np.ndarray:
    """Find bearing-temperature rows exported in deg F instead of deg C.

    A row is a candidate when its rise over ambient is far above the asset's
    normal rise for that operating state, *and* converting it from F to C puts
    it back in the normal band. Candidates must form a sustained block (>= 24 h)
    so that genuine degradation or single spikes are not converted.
    """
    flag = np.zeros(len(df), dtype=bool)
    # ambient changes slowly: fill its own gaps so a missing ambient does not hide a row
    amb = df.groupby("asset_id")["ambient_temp_c"].transform(lambda s: s.ffill().bfill())
    x = df["bearing_temp_c"] - amb
    x_conv = (df["bearing_temp_c"] - 32) / 1.8 - amb
    base = x.groupby([df["asset_id"], df["operating_state"]]).transform("median")
    cand = ((x > base + 30) & ((x_conv - base).abs() < 20)).to_numpy()
    for asset, idx in df.groupby("asset_id").indices.items():
        c = cand[idx]
        if c.sum() < 24:
            continue
        pos = np.flatnonzero(c)
        # cluster candidates allowing gaps of up to 12 h (dropouts, transitions)
        splits = np.flatnonzero(np.diff(pos) > 12) + 1
        for cluster in np.split(pos, splits):
            if len(cluster) >= 24:
                lo, hi = cluster[0], cluster[-1] + 1
                span = idx[lo:hi]
                flag[span] = cand[span] | ((x.to_numpy()[span] > base.to_numpy()[span] + 15)
                                           & (np.abs(x_conv.to_numpy()[span] - base.to_numpy()[span]) < 25))
    return flag


def clean_scada(raw: pd.DataFrame, registry: pd.DataFrame, log: IssueLog):
    src = "scada"
    df = raw.copy()
    df["asset_id"] = normalize_asset_id(df["asset_id"])
    n0 = len(df)

    # Referential integrity
    unknown = ~df["asset_id"].isin(registry["asset_id"])
    log.add(src, "unknown_asset_id", "Integrity", unknown.sum(), "Quarantined" if unknown.any() else "None needed")
    df = df[~unknown]

    # Timestamp validity
    df["reading_ts"] = pd.to_datetime(df["reading_ts"], format="%Y-%m-%d %H:%M:%S", errors="coerce")
    bad_ts = df["reading_ts"].isna()
    log.add(src, "unparseable_timestamp", "Validity", bad_ts.sum(), "Dropped" if bad_ts.any() else "None needed")
    df = df[~bad_ts]

    # 1) exact duplicates (re-sent records)
    exact = df.duplicated(keep="first")
    log.add(src, "exact_duplicate_row", "Uniqueness", exact.sum(), "Dropped duplicate copy",
            keys=(df.loc[exact, "asset_id"] + " " + df.loc[exact, "reading_ts"].astype(str)))
    df = df[~exact].reset_index(drop=True)

    # 2) -9999 sentinels -> NULL
    sentinel_rows = np.zeros(len(df), dtype=bool)
    for c in SENSOR_COLS:
        m = df[c].eq(SENTINEL).to_numpy()
        sentinel_rows |= m
        df.loc[m, c] = np.nan
    log.add(src, "sentinel_-9999", "Validity", sentinel_rows.sum(), "Converted to NULL (dropout)")

    # 3) conflicting duplicates: same asset + timestamp, different values -> average
    key = ["asset_id", "reading_ts"]
    conflict = df.duplicated(key, keep=False).to_numpy()
    n_conflict_keys = int(df[conflict].drop_duplicates(key).shape[0])
    log.add(src, "conflicting_duplicate_timestamp", "Uniqueness", n_conflict_keys,
            "Collapsed to one row: numeric tags averaged, first non-null state kept",
            keys=(df.loc[conflict, "asset_id"] + " " + df.loc[conflict, "reading_ts"].astype(str)).unique())
    agg = {c: "mean" for c in SENSOR_COLS}
    agg["operating_state"] = "first"
    resolved = df[conflict].groupby(key, as_index=False).agg(agg)
    resolved["_dup"] = True
    resolved["_sent"] = False
    keep = df[~conflict].copy()
    keep["_dup"] = False
    keep["_sent"] = sentinel_rows[~conflict]
    # carry sentinel flag through the collapse
    sent_keys = set(zip(df.loc[conflict & sentinel_rows, "asset_id"], df.loc[conflict & sentinel_rows, "reading_ts"]))
    resolved["_sent"] = [k in sent_keys for k in zip(resolved["asset_id"], resolved["reading_ts"])]
    df = pd.concat([keep, resolved], ignore_index=True).sort_values(key).reset_index(drop=True)
    codes = pd.Series("", index=df.index, dtype=object)
    codes = add_code(codes, df["_dup"], "DUPLICATE_RESOLVED")
    codes = add_code(codes, df["_sent"], "SENTINEL")

    atype = df["asset_id"].map(registry.set_index("asset_id")["asset_type"])
    cap = df["asset_id"].map(registry.set_index("asset_id")["unit_capacity_mw"])

    # 4) tags that do not apply to the asset type must be blank
    n_na = 0
    for c in SENSOR_COLS:
        not_app = ~atype.map(lambda t: c in APPLICABLE[t]) & df[c].notna()
        n_na += int(not_app.sum())
        df.loc[not_app, c] = np.nan
    log.add(src, "value_in_non_applicable_tag", "Consistency", n_na, "Set to NULL" if n_na else "None needed")

    # 5) physically impossible values -> NULL
    out_rows = np.zeros(len(df), dtype=bool)
    limits = dict(PHYSICAL_LIMITS)
    for c in SENSOR_COLS:
        if c == "load_mw":
            hi = np.where(atype == "BFP", 10.0, cap * 1.10)
            bad = (df[c] < 0) | (df[c] > hi)
        else:
            lo, hi = limits[c]
            bad = (df[c] < lo) | (df[c] > hi)
        bad = bad.fillna(False).to_numpy()
        if bad.any():
            log.add(src, f"out_of_range_{c}", "Validity", bad.sum(), "Set to NULL",
                    keys=(df.loc[bad, "asset_id"] + " " + df.loc[bad, "reading_ts"].astype(str)), column=c,
                    detail="values: " + ", ".join(sorted({str(v) for v in df.loc[bad, c].round(2)})[:6]))
        df.loc[bad, c] = np.nan
        out_rows |= bad
    codes = add_code(codes, out_rows, "OUT_OF_RANGE")

    # 6) unit-of-measure error: bearing temperature in Fahrenheit
    f_rows = detect_fahrenheit(df)
    if f_rows.any():
        sub = df.loc[f_rows]
        detail = "; ".join(f"{a}: {g.reading_ts.min()} to {g.reading_ts.max()}" for a, g in sub.groupby("asset_id"))
        log.add(src, "bearing_temp_in_fahrenheit", "Accuracy", f_rows.sum(), "Converted F to C",
                keys=(sub["asset_id"] + " " + sub["reading_ts"].astype(str)), column="bearing_temp_c", detail=detail)
    else:
        log.add(src, "bearing_temp_in_fahrenheit", "Accuracy", 0, "None needed")
    df.loc[f_rows, "bearing_temp_c"] = ((df.loc[f_rows, "bearing_temp_c"] - 32) / 1.8).round(2)
    codes = add_code(codes, f_rows, "UOM_F_TO_C")

    # 7) stuck (flat-lined) sensors: >= 6 identical consecutive values while the machine runs
    stuck_rows = np.zeros(len(df), dtype=bool)
    stuck_detail = []
    for c in ["shaft_vibration_mm_s", "bearing_temp_c", "winding_temp_c", "top_oil_temp_c", "process_pressure_bar"]:
        for asset, idx in df.groupby("asset_id").indices.items():
            v = df[c].to_numpy()[idx]
            if np.isnan(v).all():
                continue
            same = np.concatenate([[False], (v[1:] == v[:-1]) & ~np.isnan(v[1:])])
            running = (df["operating_state"].to_numpy()[idx] == "RUNNING")
            for a, b in runs(same):
                a0 = a - 1  # include the first value of the run
                if b - a0 >= 6 and running[a0:b].any():
                    stuck_rows[idx[a0:b]] = True
                    stuck_detail.append(f"{asset} {c} {df['reading_ts'].iloc[idx[a0]]} ({b - a0} h)")
                    df.iloc[idx[a0:b], df.columns.get_loc(c)] = np.nan
    log.add(src, "stuck_sensor", "Accuracy", stuck_rows.sum(), "Set to NULL (not interpolated)",
            keys=(df.loc[stuck_rows, "asset_id"] + " " + df.loc[stuck_rows, "reading_ts"].astype(str)),
            detail="; ".join(stuck_detail))
    codes = add_code(codes, stuck_rows, "STUCK_SENSOR")

    # 8) dropouts: every applicable tag missing
    app_mask = np.column_stack([atype.map(lambda t, c=c: c in APPLICABLE[t]).to_numpy() for c in SENSOR_COLS])
    vals = df[SENSOR_COLS].to_numpy()
    all_missing = (np.isnan(vals) | ~app_mask).all(axis=1)
    n_blocks = 0
    for asset, idx in df.groupby("asset_id").indices.items():
        n_blocks += sum(1 for _ in runs(all_missing[idx]))
    log.add(src, "sensor_dropout", "Completeness", all_missing.sum(),
            f"{n_blocks} dropout blocks; gaps <= 3 h interpolated, longer gaps left NULL")
    codes = add_code(codes, all_missing & ~df["_sent"].to_numpy(), "DROPOUT")

    # 9) missing operating state -> infer from neighbours for short gaps, else from rpm/load
    state_null = df["operating_state"].isna()
    n_state_null = int(state_null.sum())

    # 10) short-gap interpolation (<= 3 consecutive hours) per asset and tag
    imputed = np.zeros(len(df), dtype=bool)
    for asset, idx in df.groupby("asset_id").indices.items():
        t = registry.set_index("asset_id").at[asset, "asset_type"]
        for c in APPLICABLE[t]:
            v = df[c].to_numpy()[idx].copy()
            nan = np.isnan(v)
            for a, b in runs(nan):
                if a == 0 or b == len(v) or (b - a) > 3:
                    continue
                v[a:b] = np.interp(np.arange(a, b), [a - 1, b], [v[a - 1], v[b]])
                imputed[idx[a:b]] = True
            df.iloc[idx, df.columns.get_loc(c)] = v
        st = df["operating_state"].to_numpy()[idx].copy()
        for a, b in runs(pd.isna(st)):
            if a > 0 and b < len(st) and (b - a) <= 3 and st[a - 1] == st[b]:
                st[a:b] = st[a - 1]
        df.iloc[idx, df.columns.get_loc("operating_state")] = st
    # state still unknown but tags present: infer from rpm / load
    still = df["operating_state"].isna() & df[["rpm", "load_mw"]].notna().any(axis=1)
    infer = np.where(df["load_mw"].fillna(0) > 0, "RUNNING", np.where(df["rpm"].fillna(0) > 0, "STANDBY", "OUTAGE"))
    df.loc[still, "operating_state"] = infer[still.to_numpy()]
    log.add(src, "missing_operating_state", "Completeness", n_state_null,
            f"{n_state_null - int(df['operating_state'].isna().sum())} inferred (neighbours or rpm/load); rest left NULL")
    log.add(src, "short_gap_interpolation", "Completeness", imputed.sum(), "Linear interpolation, is_imputed = TRUE")
    codes = add_code(codes, imputed, "IMPUTED")

    # 11) completeness of the hourly grid
    span = df.groupby("asset_id")["reading_ts"].agg(["min", "max", "count"])
    expected = ((span["max"] - span["min"]) / pd.Timedelta(hours=1) + 1).astype(int)
    missing_hours = int((expected - span["count"]).sum())
    log.add(src, "missing_hourly_timestamps", "Completeness", missing_hours, "None needed" if missing_hours == 0 else "Reported")

    # 12) ISO 10816 vibration severity zone (rotating assets, running only)
    v = df["shaft_vibration_mm_s"]
    zone = pd.cut(v, [-np.inf, *ISO_ZONES, np.inf], labels=list("ABCD")).astype(object)
    zone[(df["operating_state"] != "RUNNING") | v.isna()] = None
    df["vibration_iso_zone"] = zone
    for c in SENSOR_COLS:
        df[c] = df[c].round(2)
    df["is_imputed"] = imputed
    df["dq_issue_code"] = codes.replace("", None)
    df["reading_ts"] = df["reading_ts"].dt.strftime("%Y-%m-%d %H:%M:%S")
    df = df.drop(columns=["_dup", "_sent"])
    stats = dict(rows_in=n0, rows_out=len(df), fahrenheit_rows=int(f_rows.sum()), stuck_rows=int(stuck_rows.sum()),
                 dropout_rows=int(all_missing.sum()), dropout_blocks=n_blocks, imputed_rows=int(imputed.sum()))
    return df, stats


# --------------------------------------------------------------------------
# Maintenance work orders
# --------------------------------------------------------------------------
def parse_mixed_ts(s: pd.Series) -> tuple[pd.Series, pd.Series]:
    iso = pd.to_datetime(s, format="%Y-%m-%d %H:%M:%S", errors="coerce")
    us = pd.to_datetime(s, format="%m/%d/%Y %H:%M", errors="coerce")
    return iso.fillna(us), iso.isna() & us.notna()


def clean_work_orders(raw: pd.DataFrame, registry: pd.DataFrame, scada: pd.DataFrame, log: IssueLog):
    src = "work_orders"
    df = raw.copy()
    n0 = len(df)
    codes = pd.Series("", index=df.index, dtype=object)

    dup = df.duplicated(keep="first")
    log.add(src, "exact_duplicate_row", "Uniqueness", dup.sum(), "Dropped duplicate copy", keys=df.loc[dup, "work_order_id"])
    df, codes = df[~dup], codes[~dup]
    dup_id = df["work_order_id"].duplicated(keep=False)
    log.add(src, "duplicate_work_order_id_conflicting", "Uniqueness", dup_id.sum(), "None found" if not dup_id.any() else "Reported")

    fixed_id = normalize_asset_id(df["asset_id"])
    changed = fixed_id != df["asset_id"]
    log.add(src, "malformed_asset_id", "Consistency", changed.sum(), "Trimmed, upper-cased, hyphen restored",
            keys=df.loc[changed, "work_order_id"], column="asset_id",
            detail=", ".join(sorted(set(repr(v) for v in df.loc[changed, "asset_id"]))))
    codes = add_code(codes, changed, "ID_FIXED")
    df["asset_id"] = fixed_id
    orphan = ~df["asset_id"].isin(registry["asset_id"])
    log.add(src, "unknown_asset_id_after_fix", "Integrity", orphan.sum(), "None remaining" if not orphan.any() else "Quarantined")

    raw_type = df["wo_type"].astype(str).str.strip().str.upper()
    mapped = raw_type.map(WO_TYPE_MAP)
    relabel = mapped != df["wo_type"]
    log.add(src, "nonstandard_wo_type_label", "Consistency", relabel.sum(), "Mapped to one of 4 standard codes",
            keys=df.loc[relabel, "work_order_id"], column="wo_type",
            detail=", ".join(sorted(set(df.loc[relabel, "wo_type"]))))
    unmapped = mapped.isna()
    log.add(src, "unmappable_wo_type", "Validity", unmapped.sum(), "None remaining" if not unmapped.any() else "Set to UNKNOWN")
    codes = add_code(codes, relabel, "TYPE_MAPPED")
    df["wo_type_code"] = mapped.fillna("UNKNOWN")

    parsed = {}
    for c in ("reported_ts", "start_ts", "end_ts"):
        parsed[c], was_us = parse_mixed_ts(df[c])
        if was_us.any():
            log.add(src, f"non_iso_date_format_{c}", "Validity", was_us.sum(), "Parsed MM/DD/YYYY and re-written as ISO 8601",
                    keys=df.loc[was_us, "work_order_id"], column=c)
            codes = add_code(codes, was_us, "DATE_FORMAT")
        df[c] = parsed[c]

    swapped = df["end_ts"].notna() & (df["end_ts"] < df["start_ts"])
    log.add(src, "end_before_start", "Validity", swapped.sum(), "start_ts and end_ts swapped back",
            keys=df.loc[swapped, "work_order_id"])
    df.loc[swapped, ["start_ts", "end_ts"]] = df.loc[swapped, ["end_ts", "start_ts"]].to_numpy()
    codes = add_code(codes, swapped, "DATES_SWAPPED")

    # Missing end_ts: recover from the outage group, then from SCADA (asset returns to service).
    miss_end = df["end_ts"].isna()
    recovered_group = recovered_scada = 0
    grp_end = df.groupby("outage_id")["end_ts"].transform("max")
    scada_state = scada[["asset_id", "reading_ts", "operating_state"]].copy()
    scada_state["reading_ts"] = pd.to_datetime(scada_state["reading_ts"])
    by_asset = {a: g.set_index("reading_ts")["operating_state"] for a, g in scada_state.groupby("asset_id")}
    for i in df.index[miss_end]:
        if pd.notna(df.at[i, "outage_id"]) and pd.notna(grp_end[i]):
            df.at[i, "end_ts"] = grp_end[i]
            recovered_group += 1
            continue
        if df.at[i, "wo_type_code"] in ("FORCED_OUTAGE", "CONDITION_BASED"):
            st = by_asset[df.at[i, "asset_id"]]
            after = st[st.index > df.at[i, "start_ts"]]
            back = after[after.isin(["RUNNING", "STANDBY"])]
            if len(back):
                df.at[i, "end_ts"] = back.index[0]
                recovered_scada += 1
    still_missing = df["end_ts"].isna()
    log.add(src, "missing_end_ts", "Completeness", miss_end.sum(),
            f"{recovered_group} recovered from outage group, {recovered_scada} from SCADA return-to-service, "
            f"{int(still_missing.sum())} left NULL (routine PM, excluded from MTTR)",
            keys=df.loc[miss_end, "work_order_id"], column="end_ts")
    codes = add_code(codes, miss_end & ~still_missing, "END_TS_RECOVERED")
    codes = add_code(codes, still_missing, "END_TS_MISSING")

    dur = (df["end_ts"] - df["start_ts"]) / pd.Timedelta(hours=1)
    mismatch = df["repair_duration_hrs"].notna() & dur.notna() & ((df["repair_duration_hrs"] - dur).abs() > 0.01)
    log.add(src, "duration_inconsistent_with_timestamps", "Consistency", mismatch.sum(),
            "Recomputed from end_ts - start_ts", keys=df.loc[mismatch, "work_order_id"])
    df["repair_duration_hrs"] = dur.round(2)

    miss_cost = df["total_cost_usd"].isna()
    log.add(src, "missing_total_cost", "Completeness", miss_cost.sum(), "Recomputed as labor + parts",
            keys=df.loc[miss_cost, "work_order_id"], column="total_cost_usd")
    df.loc[miss_cost, "total_cost_usd"] = (df.loc[miss_cost, "labor_cost_usd"] + df.loc[miss_cost, "parts_cost_usd"]).round(2)
    codes = add_code(codes, miss_cost, "COST_RECOMPUTED")
    cost_gap = ((df["labor_cost_usd"] + df["parts_cost_usd"] - df["total_cost_usd"]).abs() > 1)
    log.add(src, "total_cost_not_equal_labor_plus_parts", "Consistency", cost_gap.sum(), "None found" if not cost_gap.any() else "Reported")

    df["is_forced_outage"] = df["wo_type_code"].eq("FORCED_OUTAGE")
    for c in ("reported_ts", "start_ts", "end_ts"):
        df[c] = df[c].dt.strftime("%Y-%m-%d %H:%M:%S")
    df["dq_issue_code"] = codes.replace("", None)
    out = df[["work_order_id", "asset_id", "unit_id", "wo_type_code", "priority", "outage_id", "failure_mode_code",
              "component_replaced", "description", "reported_ts", "start_ts", "end_ts", "repair_duration_hrs",
              "crew_size", "labor_hours", "labor_cost_usd", "parts_cost_usd", "total_cost_usd", "mwh_lost",
              "dispatch_penalty_usd", "is_forced_outage", "status", "dq_issue_code"]]
    return out.sort_values("work_order_id").reset_index(drop=True), dict(rows_in=n0, rows_out=len(out))


# --------------------------------------------------------------------------
# Production (with SCADA reconciliation)
# --------------------------------------------------------------------------
def scada_daily_production(scada: pd.DataFrame, registry: pd.DataFrame, wos: pd.DataFrame) -> pd.DataFrame:
    """Rebuild unit-day production from the generator's SCADA tags.

    MWh = mean running load x running hours (robust to the few missing hours);
    outage hours are split into forced vs planned using work-order windows.
    """
    gens = registry[registry["asset_type"] == "GEN"].set_index("asset_id")["unit_id"]
    s = scada[scada["asset_id"].isin(gens.index)].copy()
    s["unit_id"] = s["asset_id"].map(gens)
    s["ts"] = pd.to_datetime(s["reading_ts"])
    s["production_date"] = s["ts"].dt.strftime("%Y-%m-%d")

    # forced-outage hours: unit-tripping assets only (BFP failures derate, not trip)
    w = wos.copy()
    w["asset_type"] = w["asset_id"].map(registry.set_index("asset_id")["asset_type"])
    s["forced"] = False
    s["derate"] = False
    for _, r in w[w["end_ts"].notna() & w["wo_type_code"].isin(["FORCED_OUTAGE", "CONDITION_BASED"])].iterrows():
        a, b = pd.Timestamp(r["start_ts"]), pd.Timestamp(r["end_ts"])
        if r["wo_type_code"] == "FORCED_OUTAGE":
            a = pd.Timestamp(r["reported_ts"])  # the unit trips at the reported time
        m = (s["unit_id"] == r["unit_id"]) & (s["ts"] >= a) & (s["ts"] < b)
        if r["asset_type"] == "BFP":
            s.loc[m, "derate"] = True
        elif r["wo_type_code"] == "FORCED_OUTAGE":
            s.loc[m, "forced"] = True

    s["running"] = s["operating_state"].eq("RUNNING")
    s["outage"] = s["operating_state"].eq("OUTAGE")
    s = s.sort_values(["unit_id", "ts"])
    prev_run = s.groupby("unit_id")["running"].shift(1, fill_value=False)
    s["start"] = s["running"] & ~prev_run
    cap = s["unit_id"].map(registry.drop_duplicates("unit_id").set_index("unit_id")["unit_capacity_mw"])
    prev_load = s.groupby("unit_id")["load_mw"].shift(1)
    s["ramp"] = s["running"] & prev_run & ((s["load_mw"] - prev_load).abs() > 0.15 * cap)
    s["run_load"] = s["load_mw"].where(s["running"])
    g = s.groupby(["unit_id", "production_date"])
    d = pd.DataFrame({
        "service_hours": g["running"].sum(),
        "mean_run_load": g["run_load"].mean(),
        "forced_outage_hours": (s["outage"] & s["forced"]).groupby([s["unit_id"], s["production_date"]]).sum(),
        "outage_hours": g["outage"].sum(),
        "derated_hours": (s["derate"] & ~s["outage"]).groupby([s["unit_id"], s["production_date"]]).sum(),
        "unit_starts": g["start"].sum(),
        "ramps": g["ramp"].sum(),
    }).reset_index()
    d["mwh_generated"] = (d["mean_run_load"].fillna(0) * d["service_hours"]).round(1)
    d["planned_outage_hours"] = d["outage_hours"] - d["forced_outage_hours"]
    d["available_hours"] = 24 - d["outage_hours"]
    d["reserve_shutdown_hours"] = d["available_hours"] - d["service_hours"]
    d["load_cycles"] = d["unit_starts"] + d["ramps"]
    return d


def clean_production(raw: pd.DataFrame, registry: pd.DataFrame, scada_prod: pd.DataFrame, log: IssueLog):
    src = "production"
    df = raw.copy()
    n0 = len(df)
    dup = df.duplicated(["unit_id", "production_date"], keep="first")
    exact = df.duplicated(keep="first")
    log.add(src, "duplicate_unit_day", "Uniqueness", dup.sum(),
            f"Dropped ({int(exact.sum())} exact copies)", keys=df.loc[dup, "unit_id"] + " " + df.loc[dup, "production_date"])
    df = df[~dup]

    units = registry.drop_duplicates("unit_id").set_index("unit_id")
    dates = pd.date_range(df["production_date"].min(), df["production_date"].max(), freq="D").strftime("%Y-%m-%d")
    grid = pd.MultiIndex.from_product([units.index, dates], names=["unit_id", "production_date"]).to_frame(index=False)
    df = grid.merge(df, on=["unit_id", "production_date"], how="left", indicator=True)
    codes = pd.Series("", index=df.index, dtype=object)
    sp = df[["unit_id", "production_date"]].merge(scada_prod, on=["unit_id", "production_date"], how="left")

    missing = (df["_merge"] == "left_only").to_numpy()
    log.add(src, "missing_unit_day", "Completeness", missing.sum(), "Reconstructed from generator SCADA + work orders",
            keys=df.loc[missing, "unit_id"] + " " + df.loc[missing, "production_date"])
    fill_cols = ["mwh_generated", "service_hours", "available_hours", "reserve_shutdown_hours", "planned_outage_hours",
                 "forced_outage_hours", "derated_hours", "unit_starts", "load_cycles"]
    for c in fill_cols:
        df.loc[missing, c] = sp.loc[missing, c].to_numpy()
    df.loc[missing, "plant_id"] = df.loc[missing, "unit_id"].map(units["plant_id"]).to_numpy()
    df.loc[missing, "net_capacity_mw"] = df.loc[missing, "unit_id"].map(units["unit_capacity_mw"]).to_numpy()
    codes = add_code(codes, missing, "RECONSTRUCTED_FROM_SCADA")

    null_mwh = df["mwh_generated"].isna() & ~missing
    log.add(src, "null_mwh_generated", "Completeness", null_mwh.sum(), "Filled from generator SCADA",
            keys=df.loc[null_mwh, "unit_id"] + " " + df.loc[null_mwh, "production_date"])
    df.loc[null_mwh, "mwh_generated"] = sp.loc[null_mwh, "mwh_generated"].to_numpy()
    codes = add_code(codes, null_mwh, "MWH_FROM_SCADA")

    neg = (df["mwh_generated"] < 0).to_numpy()
    neg_abs_ok = neg & (np.abs(df["mwh_generated"].abs() - sp["mwh_generated"]) <= 0.05 * sp["mwh_generated"].clip(lower=1)).to_numpy()
    log.add(src, "negative_mwh_generated", "Validity", neg.sum(),
            f"Sign flipped ({int(neg_abs_ok.sum())} confirmed by SCADA within 5%), rest replaced by SCADA value",
            keys=df.loc[neg, "unit_id"] + " " + df.loc[neg, "production_date"])
    df.loc[neg_abs_ok, "mwh_generated"] = df.loc[neg_abs_ok, "mwh_generated"].abs()
    df.loc[neg & ~neg_abs_ok, "mwh_generated"] = sp.loc[neg & ~neg_abs_ok, "mwh_generated"].to_numpy()
    codes = add_code(codes, neg, "SIGN_FIXED")

    over = (df["available_hours"] > 24) | (df["available_hours"] + df["planned_outage_hours"] + df["forced_outage_hours"] != 24)
    over = over.to_numpy() & ~missing
    log.add(src, "hours_do_not_sum_to_24", "Validity", over.sum(), "available_hours = 24 - planned - forced",
            keys=df.loc[over, "unit_id"] + " " + df.loc[over, "production_date"])
    df.loc[over, "available_hours"] = 24 - df.loc[over, "planned_outage_hours"] - df.loc[over, "forced_outage_hours"]
    codes = add_code(codes, over, "HOURS_RECOMPUTED")

    # Reconciliation: production report vs SCADA-derived MWh (reported days only)
    rep = ~missing
    diff_pct = 100 * (df.loc[rep, "mwh_generated"] - sp.loc[rep, "mwh_generated"]) / sp.loc[rep, "mwh_generated"].where(sp.loc[rep, "mwh_generated"] > 0)
    big = (diff_pct.abs() > 2).fillna(False)
    log.add(src, "mwh_differs_from_scada_gt_2pct", "Accuracy", big.sum(), "Reported for review (production report kept)")
    recon = dict(days_compared=int(diff_pct.notna().sum()), median_abs_diff_pct=round(float(diff_pct.abs().median()), 3),
                 p95_abs_diff_pct=round(float(diff_pct.abs().quantile(0.95)), 3), days_over_2pct=int(big.sum()),
                 fleet_total_diff_pct=round(float(100 * (df.loc[rep, "mwh_generated"].sum() / sp.loc[rep, "mwh_generated"].sum() - 1)), 3))

    int_cols = [c for c in fill_cols if c != "mwh_generated"]
    df[int_cols] = df[int_cols].round().astype(int)
    df["dq_issue_code"] = codes.replace("", None)
    out = df[["production_date", "unit_id", "plant_id", "net_capacity_mw", *fill_cols, "dq_issue_code"]]
    return out.sort_values(["production_date", "unit_id"]).reset_index(drop=True), dict(rows_in=n0, rows_out=len(out)), recon


# --------------------------------------------------------------------------
# Quality / reliability reports
# --------------------------------------------------------------------------
LIMITS = [  # (column, warn test, fail test)
    ("thd_pct", lambda v: v > 3.0, lambda v: v > 5.0),
    ("voltage_deviation_pct", lambda v: v.abs() > 3.0, lambda v: v.abs() > 5.0),
    ("tdcg_ppm", lambda v: v > 720, lambda v: v > 1920),
    ("acetylene_ppm", lambda v: v > 35, lambda v: v > 50),
    ("oil_dielectric_kv", lambda v: v < 40, lambda v: v < 30),
    ("polarization_index", lambda v: v < 2.0, lambda v: v < 1.5),
    ("insulation_resistance_mohm", lambda v: v < 1000, lambda v: v < 300),
]


def clean_quality(raw: pd.DataFrame, registry: pd.DataFrame, log: IssueLog):
    src = "quality_reports"
    df = raw.copy()
    n0 = len(df)
    dup = df.duplicated(keep="first")
    log.add(src, "exact_duplicate_row", "Uniqueness", dup.sum(), "Dropped duplicate copy", keys=df.loc[dup, "report_id"])
    df = df[~dup].reset_index(drop=True)
    codes = pd.Series("", index=df.index, dtype=object)

    fixed = normalize_asset_id(df["asset_id"])
    changed = fixed != df["asset_id"]
    log.add(src, "malformed_asset_id", "Consistency", changed.sum(), "Trimmed, upper-cased, hyphen restored",
            keys=df.loc[changed, "report_id"], column="asset_id")
    df["asset_id"] = fixed
    codes = add_code(codes, changed, "ID_FIXED")

    lab = df["test_result"].astype(str).str.strip().str.upper().map(RESULT_MAP)
    relabel = lab != df["test_result"]
    log.add(src, "nonstandard_result_label", "Consistency", relabel.sum(), "Mapped to PASS / WARN / FAIL",
            keys=df.loc[relabel, "report_id"], column="test_result",
            detail=", ".join(sorted(set(df.loc[relabel, "test_result"].astype(str)))))
    df["test_result"] = lab
    codes = add_code(codes, relabel, "RESULT_MAPPED")

    bad_thd = df["thd_pct"].notna() & ~df["thd_pct"].between(0, 50)
    log.add(src, "impossible_thd_pct", "Validity", bad_thd.sum(), "Set to NULL (lab result label kept)",
            keys=df.loc[bad_thd, "report_id"], column="thd_pct",
            detail=", ".join(str(v) for v in df.loc[bad_thd, "thd_pct"]))
    df.loc[bad_thd, "thd_pct"] = np.nan
    codes = add_code(codes, bad_thd, "OUT_OF_RANGE")

    expected = {"POWER_QUALITY": ["thd_pct", "voltage_deviation_pct", "frequency_deviation_hz"],
                "OIL_DGA": ["tdcg_ppm", "acetylene_ppm", "oil_dielectric_kv", "oil_moisture_ppm"],
                "INSULATION": ["insulation_resistance_mohm", "polarization_index"]}
    miss = np.zeros(len(df), dtype=bool)
    for t, cols in expected.items():
        m = (df["report_type"] == t).to_numpy()[:, None] & df[cols].isna().to_numpy()
        miss |= m.any(axis=1)
    log.add(src, "missing_measure_value", "Completeness", miss.sum(), "Left NULL; result label from lab kept",
            keys=df.loc[miss, "report_id"])
    codes = add_code(codes, miss, "MEASURE_MISSING")

    # Re-grade from measures and compare with the lab label (consistency check)
    regrade = pd.Series("PASS", index=df.index)
    for col, warn, fail in LIMITS:
        v = df[col]
        regrade[warn(v).fillna(False) & (regrade == "PASS")] = "WARN"
        regrade[fail(v).fillna(False)] = "FAIL"
    disagree = regrade != df["test_result"]
    log.add(src, "result_label_disagrees_with_limits", "Consistency", disagree.sum(),
            "Reported; all disagreements are rows whose measure was missing or removed" if (disagree & ~(miss | bad_thd)).sum() == 0
            else "Reported for review", keys=df.loc[disagree, "report_id"])

    orphan = ~df["asset_id"].isin(registry["asset_id"])
    log.add(src, "unknown_asset_id_after_fix", "Integrity", orphan.sum(), "None remaining" if not orphan.any() else "Quarantined")
    df["is_defect"] = df["test_result"].isin(["WARN", "FAIL"])
    df["dq_issue_code"] = codes.replace("", None)
    cols = ["report_id", "asset_id", "report_date", "report_type", "thd_pct", "voltage_deviation_pct", "frequency_deviation_hz",
            "tdcg_ppm", "acetylene_ppm", "oil_dielectric_kv", "oil_moisture_ppm", "insulation_resistance_mohm",
            "polarization_index", "test_result", "defect_type", "is_defect", "is_triggered_test", "dq_issue_code"]
    return df[cols].sort_values("report_id").reset_index(drop=True), dict(rows_in=n0, rows_out=len(df))


# --------------------------------------------------------------------------
# DQ dimension scores
# --------------------------------------------------------------------------
def dimension_scores(counts: dict, totals: dict) -> list[dict]:
    """Share of records passing each DQ dimension, before cleaning, per source."""
    out = []
    for source, total in totals.items():
        for dim in ["Completeness", "Validity", "Uniqueness", "Consistency", "Accuracy", "Integrity"]:
            n = sum(v["records_affected"] for v in counts.values() if v["source"] == source and v["dq_dimension"] == dim
                    and not v["check"].startswith(("short_gap", "mwh_differs", "result_label_disagrees", "duration_inconsistent")))
            out.append(dict(source=source, dq_dimension=dim, records_checked=total, records_failed=n,
                            pass_rate_pct=round(100 * (1 - n / total), 2) if total else None))
    return out


def scorecard(manifest: dict, counts: dict, s_stats: dict) -> list[dict]:
    """Compare what the checks found with what the generator injected (answer key)."""
    inj = manifest["injected_data_quality_flaws"]
    c = {k: v["records_affected"] for k, v in counts.items()}
    oor = sum(v for k, v in c.items() if k.startswith("scada.out_of_range_"))
    stuck_injected = sum(s["hours"] for s in inj["scada_stuck_vibration_sensor"])
    fw = inj["scada_fahrenheit_window"]
    f_hours = int((pd.Timestamp(fw["end"]) - pd.Timestamp(fw["start"])) / pd.Timedelta(hours=1)) + 1
    pairs = [
        ("SCADA exact duplicate rows", inj["scada_exact_duplicate_rows"], c["scada.exact_duplicate_row"]),
        ("SCADA conflicting duplicate timestamps", inj["scada_conflicting_duplicate_rows"], c["scada.conflicting_duplicate_timestamp"]),
        ("SCADA dropout rows", inj["scada_dropout_rows"], c["scada.sensor_dropout"]),
        ("SCADA dropout blocks", inj["scada_dropout_blocks"], s_stats["dropout_blocks"]),
        ("SCADA impossible value cells", inj["scada_impossible_value_cells"], oor),
        ("SCADA stuck-sensor hours", stuck_injected, c["scada.stuck_sensor"]),
        ("SCADA Fahrenheit hours (rows with a value)", f_hours, c["scada.bearing_temp_in_fahrenheit"]),
        ("WO duplicate rows", inj["wo_duplicate_rows"], c["work_orders.exact_duplicate_row"]),
        ("WO non-standard type labels", inj["wo_inconsistent_type_labels"], c["work_orders.nonstandard_wo_type_label"]),
        ("WO US date format", inj["wo_us_date_format_start_ts"], c["work_orders.non_iso_date_format_start_ts"]),
        ("WO missing total cost", inj["wo_missing_total_cost"], c["work_orders.missing_total_cost"]),
        ("WO missing end_ts", inj["wo_missing_end_ts"], c["work_orders.missing_end_ts"]),
        ("WO start after end", inj["wo_start_after_end_rows"], c["work_orders.end_before_start"]),
        ("WO malformed asset IDs", inj["wo_malformed_asset_ids"], c["work_orders.malformed_asset_id"]),
        ("Production missing unit-days", inj["prod_missing_unit_days"], c["production.missing_unit_day"]),
        ("Production null MWh", inj["prod_null_mwh"], c["production.null_mwh_generated"]),
        ("Production negative MWh", inj["prod_negative_mwh"], c["production.negative_mwh_generated"]),
        ("Production available hours > 24", inj["prod_available_hours_gt_24"], c["production.hours_do_not_sum_to_24"]),
        ("Production duplicate rows", inj["prod_duplicate_rows"], c["production.duplicate_unit_day"]),
        ("Test result label variants", inj["qr_inconsistent_result_labels"], c["quality_reports.nonstandard_result_label"]),
        ("Test impossible THD values", inj["qr_impossible_thd_values"], c["quality_reports.impossible_thd_pct"]),
        ("Test malformed asset IDs", inj["qr_malformed_asset_ids"], c["quality_reports.malformed_asset_id"]),
        ("Test duplicate rows", inj["qr_duplicate_rows"], c["quality_reports.exact_duplicate_row"]),
    ]
    return [dict(flaw=f, injected=int(i), detected=int(d), detection_rate_pct=round(100 * min(d, i) / i, 1) if i else None)
            for f, i, d in pairs]


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Clean the raw power-plant extracts.")
    ap.add_argument("--data", default=str(Path(__file__).resolve().parents[1] / "data"))
    args = ap.parse_args()
    raw_dir, out_dir = Path(args.data) / "raw", Path(args.data) / "processed"
    out_dir.mkdir(parents=True, exist_ok=True)

    raw = {
        "asset_registry": pd.read_csv(raw_dir / "asset_registry.csv"),
        "failure_mode_catalog": pd.read_csv(raw_dir / "failure_mode_catalog.csv"),
        "scada": pd.read_csv(raw_dir / "scada_sensor_readings.csv"),
        "work_orders": pd.read_csv(raw_dir / "maintenance_work_orders.csv"),
        "production": pd.read_csv(raw_dir / "production_daily.csv"),
        "quality_reports": pd.read_csv(raw_dir / "quality_reliability_reports.csv"),
    }
    log = IssueLog()
    profiles = [profile(df, name, "raw") for name, df in raw.items()]

    print("Cleaning asset registry ...")
    registry = clean_registry(raw["asset_registry"], log)
    catalog = raw["failure_mode_catalog"].copy()
    print("Cleaning SCADA (this is the big one) ...")
    scada, s_stats = clean_scada(raw["scada"], registry, log)
    print("Cleaning work orders ...")
    wos, w_stats = clean_work_orders(raw["work_orders"], registry, scada, log)
    print("Reconciling production with SCADA ...")
    sprod = scada_daily_production(scada, registry, wos)
    prod, p_stats, recon = clean_production(raw["production"], registry, sprod, log)
    print("Cleaning quality / reliability reports ...")
    qual, q_stats = clean_quality(raw["quality_reports"], registry, log)

    clean = {"asset_registry": registry, "failure_mode_catalog": catalog, "scada": scada,
             "work_orders": wos, "production": prod, "quality_reports": qual}
    profiles += [profile(df, name, "clean") for name, df in clean.items()]

    files = {
        "asset_registry_clean.csv": registry, "failure_mode_catalog_clean.csv": catalog,
        "scada_sensor_clean.csv": scada, "maintenance_work_orders_clean.csv": wos,
        "production_daily_clean.csv": prod, "quality_reliability_reports_clean.csv": qual,
    }
    for name, df in files.items():
        df.to_csv(out_dir / name, index=False)
    log.frame().to_csv(out_dir / "dq_issue_log.csv", index=False)
    pd.concat(profiles).to_csv(out_dir / "dq_profile.csv", index=False)

    totals = {k: len(v) for k, v in raw.items()}
    summary = dict(
        row_counts={k: dict(raw=len(raw[k]), clean=len(clean[k])) for k in raw},
        scada=s_stats, work_orders=w_stats, production=p_stats, quality_reports=q_stats,
        production_vs_scada_reconciliation=recon,
        checks=list(log.counts.values()),
        dimension_scores_before_cleaning=dimension_scores(log.counts, totals),
    )
    manifest_path = Path(args.data) / "ground_truth" / "generation_manifest.json"
    if manifest_path.exists():  # grading only: the manifest is never used to drive cleaning
        summary["detection_scorecard"] = scorecard(json.loads(manifest_path.read_text()), log.counts, s_stats)
        pd.DataFrame(summary["detection_scorecard"]).to_csv(out_dir / "dq_detection_scorecard.csv", index=False)
    (out_dir / "dq_summary.json").write_text(json.dumps(summary, indent=2, default=str))

    print("\nChecks with findings:")
    for v in log.counts.values():
        if v["records_affected"]:
            print(f"  {v['source']:<16} {v['check']:<40} {v['records_affected']:>7,}  -> {v['action']}")
    print("\nRows raw -> clean:")
    for k, v in summary["row_counts"].items():
        print(f"  {k:<22} {v['raw']:>8,} -> {v['clean']:>8,}")
    print(f"\nProduction vs SCADA: {recon}")
    print(f"Wrote {out_dir}")


if __name__ == "__main__":
    main()
