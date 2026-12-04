# 7. SQL Scripts: KPIs, Health Score and Failure Analytics

All scripts target PostgreSQL 14+ (tested on 16). Run them in order from the repository root:

```bash
createdb powerplant_pdm
psql -d powerplant_pdm -f sql/ddl/01_create_star_schema.sql      # star schema + static dimensions
psql -d powerplant_pdm -f sql/etl/02_create_staging.sql          # staging tables
psql -d powerplant_pdm -f sql/etl/03_load_warehouse.sql          # load cleaned CSVs (prints reconciliation)
psql -d powerplant_pdm -f sql/analytics/10_kpi_views.sql
psql -d powerplant_pdm -f sql/analytics/11_health_score.sql      # ~5 s, builds materialized views
psql -d powerplant_pdm -f sql/analytics/12_failure_analysis.sql  # views + Q1-Q3 result sets
psql -d powerplant_pdm -v as_of=2026-08-25 -f sql/analytics/12_failure_analysis.sql   # Q1 on any date
```

| Script | Objects | Answers |
|---|---|---|
| `10_kpi_views.sql` | `vw_kpi_unit_monthly`, `vw_kpi_fleet_summary`, `vw_kpi_asset_type_reliability`, `vw_kpi_maintenance_mix` | Forced outage hours and rate, availability, cost per MWh, defect rate, MTBF / MTTR, reactive vs. planned mix |
| `11_health_score.sql` | `vw_sensor_stable_running`, `mv_thermal_baseline`, `mv_asset_daily_condition`, `vw_asset_health_score_daily` | Load-adjusted thermal deviation, ISO 10816 zone, rule-based Asset Health Score 0-100 |
| `12_failure_analysis.sql` | `vw_failure_events`, `vw_failure_mode_summary`, `vw_prefailure_signature`, `vw_cost_of_unreliability_pareto`; queries Q1-Q3 | Which assets fail next, what failures cost, what the signals look like before a failure |

The results below are for the seed-42 dataset.

---

## 7.1 Fleet KPIs (`vw_kpi_fleet_summary`)

| KPI | Value (Dec 2024 - Nov 2026) |
|---|---|
| MWh generated | 14,166,555 |
| **Forced outage hours** | **7,903** (vs. 6,073 planned outage hours) |
| Forced outage rate | 9.18% |
| Availability factor | 88.6% |
| Forced outages | 42 |
| **Maintenance cost per MWh** | **$5.88** ($83.3 M total) |
| Forced-outage repair cost + dispatch penalties | $55.4 M + $56.7 M = **$112.1 M cost of unreliability** |
| MWh lost to forced outages | 1,272,063 |
| **Defect rate** (all reliability tests) | **2.49%** |
| Power quality defect rate | 2.10% |
| Failure prediction accuracy | Baseline in Q3 below. ML model in Phase 4 |

**Reactive work dominates the budget.** Forced-outage repairs were 68% of maintenance cost in 2025 and 65% in 2026. Condition-based repairs were about 2%, at an average of about $80k each against about $1.3 M for a forced outage (`vw_kpi_maintenance_mix`).

## 7.2 Reliability by asset type (`vw_kpi_asset_type_reliability`)

| Asset type | Assets | Forced outages | MTBF (running h) | MTTR (h) | Cost per failure (repair + penalty) |
|---|---|---|---|---|---|
| Step-Up Transformer | 7 | 11 | 7,080 | 497 | **$5.82 M** |
| Steam Turbine | 3 | 3 | 14,977 | 157 | $4.23 M |
| Power Generator | 7 | 5 | 15,566 | 217 | $3.64 M |
| Gas Turbine | 4 | 7 | 4,686 | 113 | $1.40 M |
| Boiler Feed Pump | 6 | 16 | 5,527 | 75 | $0.46 M |

Pumps fail most often but are cheap, because the redundant pump keeps the unit at 60%. **Transformers fail less often but cost the most**: a GSU failure takes the whole unit off line for about 3 weeks.

## 7.3 Where the money goes

**By failure mode** (`vw_failure_mode_summary`): the three transformer modes make up **57% of the cost of unreliability**:

- GSU cooling failure: 27.5%
- GSU winding insulation: 16.0%
- GSU bushing: 13.6%

**By asset** (`vw_cost_of_unreliability_pareto`): 5 of the 27 assets carry 60% of the cost.

| Rank | Asset | Forced outages | Cost of failure | Cumulative % |
|---|---|---|---|---|
| 1 | GSU-201 | 2 | $18.2 M | 16.2% |
| 2 | GSU-102 | 3 | $16.4 M | 30.8% |
| 3 | ST-201 | 3 | $12.7 M | 42.2% |
| 4 | GSU-202 | 1 | $10.8 M | 51.8% |
| 5 | GEN-202 | 2 | $8.9 M | 59.7% |

## 7.4 Pre-failure signature (`vw_prefailure_signature`)

These are averages over all forced outages, by days before the trip. Deviations are load-adjusted: a reading minus that asset's normal value at the same load band and ambient.

| Days before failure | Rotating: bearing temp dev (C) | Rotating: vibration p95 (mm/s) | Transformer: winding hot-spot dev (C) | Transformer: top-oil dev (C) |
|---|---|---|---|---|
| 30 | +0.1 | 2.76 (zone B) | +0.6 | +0.5 |
| 14 | +0.8 | 3.03 | +2.3 | +1.3 |
| 7 | +3.1 | 3.89 | +8.7 | +4.2 |
| 3 | +5.0 | 5.02 (zone C) | +11.8 | +5.2 |
| 1 | +8.2 | 6.27 | +15.7 | +7.1 |

The signals rise steadily over the last 2 weeks: bearings heat up and vibration crosses from ISO zone B into zone C. Transformers show a sharp hot-spot rise in the final week. On average this gives **about 7 days of usable warning**. Phase 3 turns these signals into model features.

## 7.5 Rule-based Asset Health Score (`vw_asset_health_score_daily`)

Health Score = 100 minus penalties, computed on 7-day rolling averages:

| Component | Penalty |
|---|---|
| Thermal | 2.5 points per C of the worst load-adjusted deviation above 2 C, up to 35 |
| Vibration (ISO 10816-3 zone of the daily p95) | A/B 0, C 20, D 35 |
| Process pressure | 1.5 points per % below normal beyond 2%, up to 15 |
| Lab tests (DGA / insulation, latest in 30 days) | WARN 8, FAIL 15 |

Bands: Good (80 or more), Watch (60-79), Alert (40-59), Critical (below 40). The first 3 running hours after each start are excluded so that warm-up transients are not scored as faults.

## 7.6 Q1: "Which power plant assets are most likely to fail next?"

Q1 ranks the fleet on any date by health score. Ties are broken by vibration margin to the zone C limit and by thermal deviation. It also shows the main driver of each score.

**Back-test on 25 Aug 2026** (`-v as_of=2026-08-25`):

| Rank | Asset | Health score | Band | Main driver | What happened next |
|---|---|---|---|---|---|
| 1 | ST-201 | 45.0 | Alert | thermal deviation (bearing +17.5 C, vibration 6.75 mm/s) | **Forced outage the next day** (26 Aug) |
| 2 | GSU-102 | 90.8 | Good | thermal deviation (hot spot +5.7 C) | **Forced outage 11 days later** (5 Sep) |
| 3 | GSU-103 | 98.4 | Good | thermal deviation | no failure |

On the last day of the data (30 Nov 2026), no asset is above Good. The ranking is led by ST-202 (pressure slightly below normal) and the feed pumps with the least vibration margin.

## 7.7 Q3: baseline early-warning performance

Q3 asks two questions:

- **Hit rate:** how many of the 42 forced outages had the score below a threshold during the 7 days before the trip?
- **Alert precision:** of all the asset-days below that threshold, what share were followed by a forced outage within 7 days?

| Alert when score is below | Outages warned | Hit rate | Alert days | Alert precision |
|---|---|---|---|---|
| 40 | 2 / 42 | 4.8% | 26 | 7.7% |
| 60 | 14 / 42 | 33.3% | 150 | 32.0% |
| 80 | 28 / 42 | 66.7% | 365 | 34.0% |

The hand-built score catches two-thirds of failures at the "below 80" threshold, but only one alert in three is followed by a failure. This is the **baseline the Phase 4 ML model has to beat**. Two limits to keep in mind:

- 12 of the 42 failures are sudden by design (no precursor), so no model can warn of them. That caps the achievable hit rate at about 71%.
- Several transformer failures show only a hot-spot rise under load and a slow rise in dissolved gas. Rules with fixed weights miss these.
