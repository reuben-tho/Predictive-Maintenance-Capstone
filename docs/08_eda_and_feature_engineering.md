# 08 - EDA, Feature Engineering & Asset Health Score

**Phase 3 deliverable** (part of Deliverable 8, Python notebooks)

| Artifact | Purpose |
|---|---|
| [src/features.py](../src/features.py) | Builds the asset-by-day feature table and the Asset Health Score (about 13 s) |
| [notebooks/03_eda.ipynb](../notebooks/03_eda.ipynb) | Exploratory analysis: thermal behaviour, transformer spikes, pre-failure signatures, ISO 10816 zones |
| [notebooks/04_feature_engineering.ipynb](../notebooks/04_feature_engineering.ipynb) | Feature families, baselines, health score calibration and hold-out validation |
| [sql/etl/04_load_asset_health.sql](../sql/etl/04_load_asset_health.sql) | Loads the daily score into `dw.fact_asset_risk_daily` (model_version `health-v1`) |
| `data/features/` (generated) | `asset_daily_features.csv`, `thermal_baseline_coefficients.csv`, `health_score_weights.json`, `feature_dictionary.csv`, `asset_health_daily.csv` |

## 1. Method in one paragraph

Hourly SCADA (473,040 rows) is cleaned in Phase 2, then condensed to one row per **asset per day** (27 assets x 730 days = 19,710 rows, 89 columns). Every temperature is turned into a **load-adjusted deviation**: the gap between the measured rise over ambient and what a healthy copy of the same asset would show at that load and ambient. Vibration is mapped to **ISO 10816-3 zones**. Rolling 3/7/30-day means, 14-day slopes and 7-vs-30-day deltas add the time dimension. Lab tests, maintenance history and unit stress fill in context. Five condition components feed a composite **Asset Health Score (0-100)**, whose weights come from the training year only. The score is then tested on a full hold-out year.

| Split | Dates | Used for |
|---|---|---|
| Train | 1 Dec 2024 - 30 Nov 2025 | Thermal baselines, vibration baselines, score weights |
| Hold-out | 1 Dec 2025 - 30 Nov 2026 | Evaluation only (and the Phase 4 ML test set) |

## 2. EDA findings

| # | Finding | Evidence (notebook 03) | Consequence for features |
|---|---|---|---|
| 1 | Load and ambient drive most temperature variation, so fixed alarm limits fail | GT-101 bearing rise changes by about 4 C across its normal 66-100% load range; baseline residual scatter is 2-4 C per hour by asset type | Per-asset baseline `rise ~ 1 + load + load² + ambient`, fitted with MAD trimming on the training year; first 3 hours after a start excluded |
| 2 | Rotating equipment (GT, ST, BFP) shows a precursor of about 2 weeks | Average bearing deviation goes from about 0 C at day -21 to +2.9 C at day -7 and +8 C at day -1; p95 vibration goes from 2.7 to 6.3 mm/s | 7-day prediction horizon (`fail_in_7d`); trailing means, slopes and deltas |
| 3 | Vibration crosses ISO zone B/C about 5 days before a trip | Healthy days: 99% in zones A/B. Last 7 days before failure: 36% in zone C and 16% in zone D | `vib_iso_zone_num`; vibration component uses both absolute zone and rise above the asset's own baseline |
| 4 | Transformers fail differently: spikes under load, not a steady drift | GSU-203 (cooling failure): hot-spot rise jumps 20-35 C above normal at 80-90% load in the final week, while daily means move little until then | `hotspot_spike_hours` (hours above 60% load with winding dev > 10 C or top-oil dev > 8 C) and daily maxima |
| 5 | Trend features rank highest for rotating equipment | Single-feature training AUC: `vib_p95_delta_7v30` 0.90, `vib_p95_slope_14d` 0.88, `bearing_dev_max` 0.86 | Dedicated trend component in the health score |
| 6 | Lab tests matter for transformers only | Oil moisture reaches AUC 0.93 on GSU days, but fleet-wide the electrical component has AUC 0.54 because most assets have no oil tests | Kept as a component; Phase 4 ML should learn a separate transformer signal |
| 7 | About 30% of failures give no usable warning | 12 of 64 fault episodes are sudden by design, and a few fail right after a start | Caps achievable recall; reported honestly in validation |

## 3. Feature families

The full list with definitions is in `data/features/feature_dictionary.csv` (also shown in notebook 04).

| Family | Examples | Notes |
|---|---|---|
| Operating context | `running_hours`, `stable_hours`, `starts`, `avg_load_pct`, `avg_load_mw` | Condition features use stable hours only (more than 3 h after a start) |
| Load-adjusted thermal | `bearing_dev`, `winding_dev`, `top_oil_dev`, `*_max`, `pressure_dev`, `hotspot_spike_hours` | Deviation in deg C (pressure in %) versus the per-asset baseline |
| Vibration (ISO 10816-3) | `vib_mean`, `vib_std`, `vib_p95`, `vib_iso_zone_num` | Zones A/B 2.3, B/C 4.5, C/D 7.1 mm/s |
| Time windows | `*_3d`, `*_7d`, `*_30d`, `*_slope_14d`, `*_delta_7v30` | Windows **restart after every forced outage, CBM repair or planned outage**, so a repaired asset does not inherit its pre-repair trend |
| Oil and insulation tests | `tdcg_ppm`, `acetylene_ppm`, `oil_moisture_ppm`, `oil_dielectric_kv`, `tdcg_rate_per_30d`, `polarization_index`, `ir_ratio_to_first` | Latest result as of the day (no look-ahead) |
| Power quality | `thd_pct_7d`, `vdev_abs_7d`, `pq_defects_30d` | Unit-level, applied to GEN and GSU |
| Maintenance history | `days_since_overhaul`, `days_since_pm`, `days_since_repair`, `forced_outages_prev_365d`, `asset_age_years` | From cleaned work orders and the asset registry |
| Unit stress | `unit_load_cycles_30d`, `unit_capacity_factor_30d`, `starts_30d` | From daily production |
| Labels | `fail_in_7d`, `fault_confirmed_7d`, `fail_in_14d`, `days_to_next_failure` | Future information: never used as inputs |

**Labels.** `fail_in_7d` is true when a forced outage is reported 1-7 days after the day (294 positive asset-days, 42 forced outages). `fault_confirmed_7d` also counts condition-based repairs, because those were real faults that were caught in time. Days where the asset or its unit was in outage all day (`in_outage`) are excluded from training and scoring.

## 4. Asset Health Score (0-100)

### 4.1 Components (each 0 = healthy, 1 = severe)

| Component | Built from | Train AUC | Weight |
|---|---|---|---|
| **Trend** | 14-day slope of bearing / winding deviation or p95 vibration, counted only when the 7-day level also sits above the 30-day norm | 0.809 | 0.338 |
| **Thermal** | Worst 7-day load-adjusted deviation (bearing, winding / hot-spot, top oil) in multiples of the asset's normal scatter | 0.762 | 0.286 |
| **Vibration** | Worse of: 7-day p95 rise above the asset's own baseline, and absolute ISO zone (zone C partly, zone D fully) | 0.759 | 0.283 |
| **Process** | Loss of compressor, steam or pump discharge pressure versus expected at that load | 0.547 | 0.052 |
| **Electrical** | GEN / GSU only: hot-spot spike hours, DGA (TDCG, acetylene), polarization index, harmonic distortion | 0.538 | 0.041 |

Weights are proportional to (training AUC - 0.5), so a component earns weight only by separating pre-failure days in the training year.

### 4.2 Formula and bands

```
risk  = 0.5 x (weighted blend of components) + 0.5 x (worst single component)
score = 100 x (1 - risk)
```

The "worst component" half makes sure one severe signal (for example zone D vibration) pulls the score down even if everything else is normal. Assets with no running hours in the last 7 days get no score ("No recent run").

| Band | Score | Meaning for the reliability engineer |
|---|---|---|
| Good | 80-100 | Normal operation |
| Watch | 60-80 | Review at the next routine inspection |
| Alert | 40-60 | Plan a condition check in the next maintenance window |
| **Critical** | < 40 | **Action threshold**: inspect within days; candidate for an early planned outage |

Each day also carries `health_main_driver`, the component with the highest value, so the dashboard can say *why* an asset is red.

## 5. Validation on the hold-out year

Hold-out: 8,514 scored asset-days, 125 pre-failure days, 18 forced outages.

| Threshold | Failures warned | Hit rate | Alert days | Precision (FO in 7 d) | Precision incl. CBM | Alerts followed by any fault in 21 d |
|---|---|---|---|---|---|---|
| **< 40 (Critical)** | **13 of 18** | **72.2%** | **186** | **45.2%** | **65.6%** | **87.1%** |
| < 60 | 14 of 18 | 77.8% | 293 | 31.4% | 45.4% | 68.6% |
| < 80 | 14 of 18 | 77.8% | 441 | 21.1% | 31.5% | 50.3% |

**ROC-AUC 0.906** (training year 0.853, so there is no sign of over-fitting). The median warning lead time at < 60 is 7 days.

How to read it:

- **Hit rate** is the share of forced outages where the score dropped below the threshold in the 7 days before the trip.
- **Precision** is the share of alert days followed by a forced outage within 7 days. "Incl. CBM" also counts condition-based repairs as confirmed faults.
- **Followed by any fault in 21 days** shows that most "false" alerts are really early warnings. At the Critical threshold, 87% of alert days precede a real fault within three weeks.

### 5.1 Comparison with the Phase 2 SQL rule-based score

The SQL score in `sql/analytics/11_health_score.sql` uses fixed rules on raw readings. On the same hold-out year:

| Metric | SQL rules (alert < 80) | Health score v1 (alert < 40) |
|---|---|---|
| ROC-AUC | 0.901 | **0.906** |
| Hit rate | 72.2% | 72.2% |
| Alert days | 134 | 186 |
| Precision (FO in 7 d) | 49.3% | 45.2% |
| Precision incl. CBM | 58.2% | **65.6%** |

The new score catches the same failures at its action threshold, with more of its alerts confirmed by a real fault and earlier warnings. It is also explainable component by component, which the SQL rules are not. It is the baseline the Phase 4 ML model must beat.

### 5.2 Example: "Which assets are most likely to fail next?" (25 Aug 2026)

| Rank | Asset | Score | Band | Main driver | What actually happened |
|---|---|---|---|---|---|
| 1 | ST-201 | 5.6 | Critical | thermal | Forced outage the next day |
| 2 | GSU-102 | 45.0 | Alert | electrical | Forced outage 11 days later (dropped to Critical 6 days before) |
| 3 | GSU-103 | 47.2 | Alert | electrical | No failure in the hold-out year |

## 6. Warehouse load

`sql/etl/04_load_asset_health.sql` stages `data/features/asset_health_daily.csv` and replaces the `health-v1` rows in `dw.fact_asset_risk_daily` (19,710 rows). The fact gained one column, `health_main_driver VARCHAR(12)`, added to the DDL and the ERD in [06_star_schema.md](06_star_schema.md). `fleet_risk_rank` ranks all assets by score for each date, ready for a Power BI "next to fail" table.

## 7. Limitations and hand-off to Phase 4

- About 5 of 18 hold-out failures give no usable warning (sudden failures). No condition-based model can catch them.
- The electrical component is weak fleet-wide. A per-asset-type model should use transformer oil and spike features better.
- The thresholds and component scaling are engineering judgement, checked only on the training year. The Phase 4 classifier will learn them from data.
- For Phase 4, `asset_daily_features.csv` is the model table, with `split` already set. The classifier must beat ROC-AUC 0.906 and 72% hit rate at a comparable alert volume to justify replacing the health score.
