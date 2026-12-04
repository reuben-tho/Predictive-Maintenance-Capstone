# 4. Data Quality Report

**Scope:** the six raw extracts produced by `src/generate_data.py` (seed 42, 2024-12-01 to 2026-11-30).
**Tooling:** `src/clean_data.py` (checks + cleaning), `notebooks/02_data_cleaning_and_quality.ipynb` (walkthrough with charts).
**Evidence files** (written to `data/processed/` on every run):

| File | Content |
|---|---|
| `dq_summary.json` | Every check with records affected and action taken, DQ dimension scores, reconciliation results |
| `dq_issue_log.csv` | One row per affected record (key, column, detail, action) |
| `dq_profile.csv` | Column profile (rows, nulls, null %, distinct, min, max) for every file, raw and clean |
| `dq_detection_scorecard.csv` | Checks scored against the generator's answer key |

All numbers below come from those files for seed 42.

---

## 4.1 Executive summary

- **All 23 types of injected flaw were found.** 21 were caught in full. The other two show small gaps that come from how the data was injected, not from missed records (section 4.4).
- **Every fix is traceable.** Raw files are never edited. Each cleaned row has a `dq_issue_code` saying what was done to it, and each fix is also in the issue log.
- **The cleaned data is complete and consistent.**
  - The SCADA hourly grid is complete: 27 assets x 17,520 hours = **473,040 rows, with no gaps** after de-duplication.
  - Production now has a row for every unit and day: 7 units x 730 days = **5,110 rows**.
  - Every work order and test report maps to a known asset.
- **The sources agree with each other.** Daily MWh from the production system matches MWh rebuilt from the generators' SCADA load tags within a **median of 0.13%** (95th percentile 0.45%). That gives confidence in both sources, and it allowed the 59 missing production days to be rebuilt instead of dropped.
- **The cleaned data loads into the warehouse** (PostgreSQL 16) with every primary key, foreign key and CHECK constraint switched on, and the control totals match to the cent and to the MWh (section 4.7).

## 4.2 Data profile (raw)

| Source | Raw rows | Clean rows | Change | Main issues |
|---|---|---|---|---|
| `scada_sensor_readings.csv` | 474,695 | 473,040 | -1,655 | duplicates, dropouts, sentinels, spikes, stuck sensor, deg F tag |
| `maintenance_work_orders.csv` | 313 | 308 | -5 | duplicates, label variants, date formats, missing values, swapped dates |
| `production_daily.csv` | 5,076 | 5,110 | +34 | 59 missing unit-days (rebuilt), 25 duplicates, null / negative MWh, hours > 24 |
| `quality_reliability_reports.csv` | 4,019 | 3,979 | -40 | duplicates, label variants, malformed IDs, impossible THD |
| `asset_registry.csv` | 27 | 27 | 0 | one missing manufacturer |
| `failure_mode_catalog.csv` | 15 | 15 | 0 | none |

**SCADA null rate for the tags that apply to each asset type** (blank tags that do not apply, such as RPM on a transformer, are by design and excluded):

| Tag | Raw null % | Clean null % | Note |
|---|---|---|---|
| load_mw | 0.87 | 0.47 | Gaps of 3 hours or less interpolated; longer gaps left NULL |
| rpm | 0.92 | 0.53 | |
| bearing_temp_c | 0.92 | 0.53 | |
| shaft_vibration_mm_s | 0.92 | 0.61 | Higher after cleaning because 254 stuck values were removed |
| winding_temp_c | 0.82 | 0.42 | |
| top_oil_temp_c | 0.70 | 0.29 | |
| process_pressure_bar | 0.99 | 0.57 | |
| ambient_temp_c | 0.87 | 0.47 | |

What is still NULL after cleaning is almost all **long sensor dropouts (more than 3 hours)**. Filling those would mean inventing data. The modelling phases handle them with daily aggregates, which need only some of a day's hours.

## 4.3 Checks performed and results

DQ dimensions follow the standard set: **Completeness, Validity, Uniqueness, Consistency, Accuracy, Integrity**.

### SCADA / IoT sensors

| # | Check | Dimension | Records | Action |
|---|---|---|---|---|
| S1 | Asset ID exists in the registry | Integrity | 0 | None needed |
| S2 | Timestamp parses (ISO 8601) | Validity | 0 | None needed |
| S3 | Exact duplicate rows (re-sent records) | Uniqueness | 1,182 | Dropped the copy |
| S4 | `-9999` sentinel values (historian export of comms loss) | Validity | 405 rows | Converted to NULL, coded `SENTINEL` |
| S5 | Conflicting duplicates (same asset and hour, values about 1.5% apart) | Uniqueness | 473 keys | Collapsed to one row: numeric tags averaged, first non-null state kept, coded `DUPLICATE_RESOLVED` |
| S6 | Values in tags that do not apply to the asset type | Consistency | 0 | None needed |
| S7 | Physically impossible values: bearing temp outside -30 to 200 C, vibration outside 0 to 50 mm/s, rpm above 7,000, load below 0 or above 110% of capacity, top oil outside -30 to 150 C, winding above 250 C | Validity | 592 cells (load 140, rpm 104, bearing 104, vibration 104, winding 104, top oil 36) | Set to NULL, coded `OUT_OF_RANGE` |
| S8 | **Bearing temperature recorded in Fahrenheit** (see method below) | Accuracy | 499 rows (BFP-201B, 2025-10-12 23:00 to 2025-11-02 22:00) | Converted F to C, coded `UOM_F_TO_C` |
| S9 | **Stuck (flat-lined) sensor**: 6 or more identical consecutive values while the machine is running | Accuracy | 254 rows (GT-203: 114 h, ST-202: 140 h) | Set to NULL and **not** interpolated, coded `STUCK_SENSOR` |
| S10 | Sensor dropout: every applicable tag missing | Completeness | 2,236 rows in 121 blocks | Coded `DROPOUT`; gaps of 3 hours or less interpolated |
| S11 | Missing operating state | Completeness | 1,831 | 7 inferred from neighbours or rpm/load; the rest are inside long dropouts and left NULL |
| S12 | Short-gap interpolation (gaps of 3 hours or less in any tag) | Completeness | 11,167 rows | Linear interpolation, `is_imputed = TRUE`, coded `IMPUTED` |
| S13 | Hourly grid completeness after de-duplication | Completeness | 0 missing hours | None needed |
| S14 | ISO 10816 vibration zone derived for running hours | (enrichment) | all running rows | Zone A/B/C/D added |

**How the Fahrenheit tag was found (S8).** A fixed threshold would also flag real overheating, so the check compares each reading with the asset's normal temperature rise over ambient *for the same operating state*. A reading is a candidate when:

1. it is more than 30 C above the asset's usual rise, **and**
2. converting it from Fahrenheit puts it back within 20 C of normal.

Only blocks of at least 24 candidate hours (allowing gaps of up to 12 hours) are converted. A failing bearing can run 20-25 C hot, but it never matches the F-to-C pattern for 24 hours or more, so real faults are left alone. The check found exactly the injected 3-week window.

**Why stuck values are not interpolated (S9).** A frozen sensor hides the very signal we want to predict from. Interpolating across it would invent a smooth trend that never happened. Leaving it NULL keeps the gap honest.

### Maintenance work orders

| # | Check | Dimension | Records | Action |
|---|---|---|---|---|
| W1 | Exact duplicate rows | Uniqueness | 5 | Dropped the copy |
| W2 | Same `work_order_id` with different content | Uniqueness | 0 | None found |
| W3 | Malformed asset IDs (lower case, padding spaces, missing hyphen) | Consistency | 7 | Trimmed, upper-cased, hyphen restored, coded `ID_FIXED` |
| W4 | Non-standard `wo_type` labels: `FO`, `Forced`, `forced outage`, `PM`, `Preventive Maint.`, `planned`, `CBM`, `Predictive` ... | Consistency | 21 | Mapped to 4 standard codes, coded `TYPE_MAPPED` |
| W5 | Non-ISO dates (`MM/DD/YYYY HH:MM`) in `start_ts` | Validity | 14 | Parsed and rewritten as ISO 8601, coded `DATE_FORMAT` |
| W6 | `end_ts` earlier than `start_ts` | Validity | 4 | Dates swapped back, coded `DATES_SWAPPED` |
| W7 | Missing `end_ts` | Completeness | 6 | 1 condition-based repair recovered from SCADA (first hour the asset is back in service); 5 routine PMs left NULL, coded `END_TS_MISSING` and excluded from MTTR |
| W8 | `repair_duration_hrs` disagrees with the timestamps | Consistency | 4 (the swapped rows) | Duration always recomputed from `end_ts - start_ts` |
| W9 | Missing `total_cost_usd` | Completeness | 10 | Recomputed as labor + parts, coded `COST_RECOMPUTED` |
| W10 | Total cost not equal to labor + parts | Consistency | 0 | None found |
| W11 | Asset ID unknown after the fix | Integrity | 0 | None remaining |

### Production

| # | Check | Dimension | Records | Action |
|---|---|---|---|---|
| P1 | Duplicate unit-day | Uniqueness | 25 (all exact copies) | Dropped |
| P2 | **Missing unit-days** in the 7 x 730 grid | Completeness | 59 | **Rebuilt from SCADA** (see method below), coded `RECONSTRUCTED_FROM_SCADA` |
| P3 | Null `mwh_generated` | Completeness | 19 | Filled from SCADA, coded `MWH_FROM_SCADA` |
| P4 | Negative `mwh_generated` | Validity | 6 | Sign flipped. All 6 matched SCADA within 5% after the flip, which confirms a sign error. Coded `SIGN_FIXED` |
| P5 | Hours do not add up (`available + planned + forced` is not 24) | Validity | 5 (`available_hours` above 24) | `available_hours` = 24 - planned - forced, coded `HOURS_RECOMPUTED` |
| P6 | Reported MWh differs from SCADA by more than 2% | Accuracy | 38 of 3,624 running days | Reported for review; the production figure was kept (it is the system of record) |

**How missing production days are rebuilt.** Each generator's SCADA tags give the unit's hourly output and operating state:

- **MWh** = mean running load x running hours. This tolerates the occasional missing hour.
- **Service hours** = number of RUNNING hours.
- **Outage hours** = OUTAGE hours, split into forced and planned using the forced-outage work-order windows of the unit's assets.
- **Derated hours** = hours inside a boiler-feed-pump repair window.

### Quality and reliability reports

| # | Check | Dimension | Records | Action |
|---|---|---|---|---|
| Q1 | Exact duplicate rows | Uniqueness | 40 | Dropped the copy |
| Q2 | Malformed asset IDs | Consistency | 95 | Normalized, coded `ID_FIXED` |
| Q3 | Non-standard result labels: `Pass`, `pass`, `P`, `Warning`, `warn`, `Fail`, `failed`, `F` ... | Consistency | 388 | Mapped to PASS / WARN / FAIL, coded `RESULT_MAPPED` |
| Q4 | Impossible THD (85%, 120.5%, -2%) | Validity | 4 | Set to NULL (the lab's result label is kept), coded `OUT_OF_RANGE` |
| Q5 | Measures missing for the report type | Completeness | 156 reports | Left NULL, coded `MEASURE_MISSING` |
| Q6 | Result label disagrees with grading by IEEE 519 / C57.104 / IEEE 43 limits | Consistency | 1 | Only on a row whose measure was missing; no real disagreement |
| Q7 | Asset ID unknown after the fix | Integrity | 0 | None remaining |

### Asset registry

| # | Check | Dimension | Records | Action |
|---|---|---|---|---|
| R1 | Missing manufacturer (BFP-202B) | Completeness | 1 | Set to `Unknown` |
| R2 | Duplicate asset ID | Uniqueness | 0 | None needed |

## 4.4 Detection scorecard (vs. the generator's answer key)

The generator logs every flaw it injects in `data/ground_truth/generation_manifest.json`. The cleaning code **never reads this file to decide what to fix**. It is used only to grade the checks.

| Injected flaw | Injected | Detected | Rate |
|---|---|---|---|
| SCADA exact duplicate rows | 1,182 | 1,182 | 100% |
| SCADA conflicting duplicate timestamps | 473 | 473 | 100% |
| SCADA dropout rows | 2,236 | 2,236 | 100% |
| SCADA dropout blocks | 122 | 121 | 99.2% * |
| SCADA impossible value cells | 592 | 592 | 100% |
| SCADA stuck-sensor hours | 254 | 254 | 100% |
| SCADA Fahrenheit hours | 504 | 499 | 99.0% * |
| WO duplicate rows | 5 | 5 | 100% |
| WO non-standard type labels | 21 | 21 | 100% |
| WO US date format | 14 | 14 | 100% |
| WO missing total cost | 10 | 10 | 100% |
| WO missing end_ts | 6 | 6 | 100% |
| WO start after end | 4 | 4 | 100% |
| WO malformed asset IDs | 7 | 7 | 100% |
| Production missing unit-days | 59 | 59 | 100% |
| Production null MWh | 19 | 19 | 100% |
| Production negative MWh | 6 | 6 | 100% |
| Production available hours > 24 | 5 | 5 | 100% |
| Production duplicate rows | 25 | 25 | 100% |
| Test result label variants | 388 | 388 | 100% |
| Test impossible THD values | 4 | 4 | 100% |
| Test malformed asset IDs | 95 | 95 | 100% |
| Test duplicate rows | 40 | 40 | 100% |

\* These are not missed records:
- **Dropout blocks:** two injected blocks on the same asset touch each other, so they form one continuous gap. Every dropout *row* is caught.
- **Fahrenheit hours:** the 5 hours in the 504-hour window that had no bearing value at all (a random null or a dropout) had nothing to convert.

**Random single-cell nulls** (10,731 injected cells, about 0.4% per tag) are not a defect to "detect" one by one. They show up in the null-rate profile (section 4.2), and those in short gaps were interpolated (check S12).

## 4.5 DQ dimension scores (raw data)

Share of records in each source that passed every check for that dimension, before cleaning. Short-gap interpolation, the 2% production reconciliation flag and the regrading cross-check are excluded because they are not defects in the source.

| Source | Completeness | Validity | Uniqueness | Consistency | Accuracy | Integrity |
|---|---|---|---|---|---|---|
| SCADA | 99.14% | 99.79% | 99.65% | 100% | 99.84% | 100% |
| Work orders | 94.89% | 94.25% | 98.40% | 91.05% | 100% | 100% |
| Production | 98.46% | 99.78% | 99.51% | 100% | 100% | 100% |
| Quality reports | 96.12% | 99.90% | 99.00% | 87.98% | 100% | 100% |
| Asset registry | 96.30% | 100% | 100% | 100% | 100% | 100% |

After cleaning, every remaining NULL is either documented (long dropouts, 5 routine-PM end times, 156 missing lab measures) or by design, and every row loads with all warehouse constraints switched on.

## 4.6 Cross-source reconciliation

| Reconciliation | Result |
|---|---|
| Production MWh vs. generator SCADA MWh (3,624 reported unit-days with generation) | Median absolute difference 0.13%, 95th percentile 0.45%, fleet total +0.46%; 38 days above 2% are listed for review |
| Work-order asset IDs vs. registry | 100% match after ID normalization |
| Test-report asset IDs vs. registry | 100% match after ID normalization |
| SCADA hourly grid | 473,040 of 473,040 expected asset-hours present |
| Production hour identity (`available + planned + forced = 24`) | Holds for all 5,110 rows (enforced by a CHECK constraint) |

## 4.7 Warehouse load validation

`sql/etl/03_load_warehouse.sql` prints these checks after every load:

| Target | Staged | Loaded |
|---|---|---|
| fact_sensor_reading_hourly | 473,040 | 473,040 |
| fact_maintenance_work_order | 308 | 308 |
| fact_production_daily | 5,110 | 5,110 |
| fact_reliability_test | 3,979 | 3,979 |
| dim_asset (excluding unknown) | 27 | 27 |
| Work orders mapped to UNKNOWN type | - | 0 |

Control totals match the cleaned CSVs exactly: maintenance cost **$83,291,447.89**, MWh lost **2,271,335.6**, MWh generated **14,166,555.4**.

## 4.8 Recommendations for the source systems

| Issue | Root cause (likely in a real plant) | Recommendation |
|---|---|---|
| Duplicate and conflicting SCADA rows | Historian store-and-forward re-sends after a comms drop | De-duplicate on (tag, timestamp) at ingestion; keep the latest value |
| `-9999` sentinels | Historian export setting | Export NULL plus a quality flag instead of a magic number |
| Fahrenheit tag | Tag configuration changed after a firmware update | Engineering-unit check on tag changes; alert when the median of a tag jumps |
| Stuck sensor | Transmitter fault | Flat-line alarm in SCADA (no change in N samples while running) |
| Free-text work-order types and dates | CMMS fields not enforced | Drop-down lists and date pickers in the CMMS; required end time on close-out |
| Missing production days | Manual daily report not filed | Generate the daily production report automatically from the generator meter / SCADA |
| Lab result label variants | Results typed by hand | Lab system writes coded PASS / WARN / FAIL |
