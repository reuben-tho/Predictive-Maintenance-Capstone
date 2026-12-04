# Raw Data Dictionary (output of `src/generate_data.py`)

All files are written to `data/raw/` and are treated as immutable source extracts. Default run: seed `42`, **2024-12-01 to 2026-11-30** (730 days), 27 assets, 7 units.

| File | Source system | Grain | Rows (seed 42) |
|---|---|---|---|
| `asset_registry.csv` | Asset registry | one asset | 27 |
| `failure_mode_catalog.csv` | Reliability engineering reference | one failure mode | 15 |
| `scada_sensor_readings.csv` | **1. IoT / SCADA historian** | asset x hour (with duplicates) | ~475k |
| `maintenance_work_orders.csv` | **2. Maintenance logs (CMMS)** | one work order (with duplicates) | ~310 |
| `production_daily.csv` | **3. Production data** | unit x day | ~5.1k |
| `quality_reliability_reports.csv` | **4. Quality / reliability reports** | one test report | ~4.0k |

The answer key lives in `data/ground_truth/` and **must not be used as a model input**:

| File | Purpose |
|---|---|
| `failure_episodes.csv` | True degradation start, failure time, mode and outcome (`FAILURE_WITH_PRECURSOR`, `SUDDEN_FAILURE`, `INTERCEPTED_BY_CBM`) for every fault the simulator injected. Used to grade the ML model's lead time. |
| `generation_manifest.json` | Run parameters, row counts, failure counts and an exact count of every injected data-quality flaw. Used to grade the Data Quality Report. |

---

## 1. `asset_registry.csv`

| Column | Type | Description |
|---|---|---|
| asset_id | text | Natural key, e.g. `GT-101`, `GSU-201`, `BFP-103A` |
| asset_name | text | Descriptive name |
| asset_type / asset_type_name | text | `GT` Gas Turbine, `ST` Steam Turbine, `GEN` Power Generator, `GSU` Step-Up Power Transformer, `BFP` Boiler Feed Pump |
| plant_id / plant_name | text | `PLT01` Northridge Combined-Cycle Station, `PLT02` Lakeshore Thermal Station |
| unit_id / unit_name | text | Generating unit the asset belongs to |
| dispatch_profile | text | `BASE`, `CC_GT`, `CC_ST`, `PEAKER` (drives how the unit is loaded) |
| unit_capacity_mw | number | Net unit capacity |
| manufacturer / model | text | Fictional OEMs. **One manufacturer is missing on purpose.** |
| nameplate_rating / nameplate_unit | number / text | MW for turbines and generators, MVA for transformers, motor MW for pumps |
| rated_speed_rpm | int | 3,600 (60 Hz) for turbines and generators, 5,700 max for pumps, blank for transformers |
| pressure_tag | text | What `process_pressure_bar` means for this asset (see SCADA below) |
| commission_date | date | In-service date |
| criticality | text | `A` = failure trips the unit; `B` = redundant (pumps: losing one derates the unit to 60%) |
| iso_10816_group | text | ISO 10816-3 machine group (Group 1 large machines, Group 3 pumps), used for vibration zones |

## 2. `failure_mode_catalog.csv`

`failure_mode_code`, `failure_mode_desc`, `asset_type`, `component`, `typical_replacement`, `leading_signals` (pipe-separated). Three modes per asset type:

| Asset | Failure modes (leading signals) |
|---|---|
| GT | Bearing wear (bearing temp, vibration), rotor imbalance (vibration), compressor fouling (pressure drop) |
| ST | Bearing wear, shaft misalignment (vibration, bearing temp), LP blade erosion (pressure, vibration) |
| GEN | Stator insulation breakdown (winding temp under load, THD, voltage, insulation tests), bearing wear, cooling fault (winding temp under load) |
| GSU | Cooling failure (top-oil and winding temp spikes under load, DGA), winding insulation failure (winding temp, DGA, acetylene, insulation), bushing deterioration (DGA, voltage; weak temperature signal) |
| BFP | Bearing wear, cavitation / impeller wear (discharge pressure drop, noisy vibration), mechanical seal failure |

## 3. `scada_sensor_readings.csv` (IoT / SCADA)

| Column | Unit | Applies to | Notes |
|---|---|---|---|
| asset_id | | all | |
| reading_ts | `YYYY-MM-DD HH:MM:SS` | all | Hourly. Local plant time, no DST shift. |
| operating_state | | all | `RUNNING`, `STANDBY` (reserve shutdown, turbine on turning gear, transformer energized), `OUTAGE` (planned or forced). Blank during comms dropouts. |
| load_mw | MW | all | Unit gross output for GT / ST / GEN / GSU; **pump motor input power** for BFP |
| rpm | rpm | GT, ST, GEN, BFP | ~3,600 running, ~4 on turning gear, 0 in outage; pumps are variable speed (~3,800-5,700) |
| bearing_temp_c | deg C | GT, ST, GEN, BFP | Rises with load and ambient; **drifts up before bearing / alignment / seal failures** |
| shaft_vibration_mm_s | mm/s RMS | GT, ST, GEN, BFP | Baseline 1.5-3 mm/s (ISO zone A/B); **grows into zone C/D before mechanical failures** with widening noise and impact bursts |
| winding_temp_c | deg C | GEN (stator), GSU (hot-spot), BFP (motor stator) | Rises with load squared; **rises faster under load before insulation / cooling failures** |
| top_oil_temp_c | deg C | GSU | IEEE C57.91 top-oil model with thermal lag; **intermittent spikes under high load before failure** |
| process_pressure_bar | bar | GT, ST, BFP | GT: compressor discharge (~15 bar). ST: main steam (~125-165 bar). BFP: discharge (~140-190 bar). **Drops with fouling, blade erosion, cavitation.** |
| ambient_temp_c | deg C | all | Plant ambient (seasonal + daily cycle + weather fronts) |

Blank cells for columns that do not apply to an asset type (for example `rpm` for a transformer) are **by design**, not data-quality issues.

## 4. `maintenance_work_orders.csv` (CMMS)

| Column | Notes |
|---|---|
| work_order_id | `WO-YYYY-NNNNN` |
| asset_id, unit_id | |
| wo_type | `FORCED_OUTAGE`, `PLANNED_OUTAGE`, `PREVENTIVE`, `CONDITION_BASED` (plus messy variants, see below) |
| priority | P1 emergency, P2 urgent, P3 planned outage, P4 routine |
| outage_id | Groups work orders done in the same outage: `PO-<unit>-<year>`, `FO-EP-nnnn`, `MO-EP-nnnn` |
| failure_mode_code, component_replaced | Filled for forced-outage and condition-based work |
| description | Free text |
| reported_ts, start_ts, end_ts | For forced outages `reported_ts` is the trip time |
| repair_duration_hrs, crew_size, labor_hours | |
| labor_cost_usd, parts_cost_usd, total_cost_usd | USD |
| mwh_lost | Generation lost versus what the unit would have been dispatched to (split evenly across WOs of one planned outage) |
| dispatch_penalty_usd | Replacement-power / penalty cost, forced outages only |
| status | `COMPLETED` |

## 5. `production_daily.csv`

`production_date`, `unit_id`, `plant_id`, `net_capacity_mw`, `mwh_generated`, `service_hours`, `available_hours`, `reserve_shutdown_hours`, `planned_outage_hours` (includes condition-based maintenance outages), `forced_outage_hours`, `derated_hours` (unit capped at 60% after losing a feed pump), `unit_starts`, `load_cycles` (starts plus ramps over 15% of capacity in an hour). Identity: `available + planned_outage + forced_outage = 24`.

## 6. `quality_reliability_reports.csv`

One row per test; columns that do not apply to a `report_type` are blank.

| report_type | Asset | Frequency | Measures | Limits used for `test_result` |
|---|---|---|---|---|
| `POWER_QUALITY` | GSU (point of interconnection) | Daily when the unit ran | `thd_pct`, `voltage_deviation_pct`, `frequency_deviation_hz` | THD WARN > 3%, FAIL > 5% (IEEE 519); voltage WARN > 3%, FAIL > 5% (ANSI C84.1 range) |
| `OIL_DGA` | GSU | Monthly + triggered | `tdcg_ppm`, `acetylene_ppm`, `oil_dielectric_kv`, `oil_moisture_ppm` | TDCG WARN > 720, FAIL > 1,920 ppm; C2H2 WARN > 35, FAIL > 50 ppm (IEEE C57.104 conditions); dielectric WARN < 40, FAIL < 30 kV |
| `INSULATION` | GEN, GSU | Quarterly + triggered | `insulation_resistance_mohm`, `polarization_index` | PI WARN < 2.0, FAIL < 1.5; IR WARN < 1,000, FAIL < 300 MOhm (IEEE 43) |

`is_triggered_test` marks extra tests ordered after an alarm. `test_result` is `PASS` / `WARN` / `FAIL`; `defect_type` names the first limit breached.

---

## Built-in physics and failure behaviour

- **Dispatch.** Base-load steam units run at 50-100% load with occasional reserve shutdowns; combined-cycle GTs cycle with demand and two-shift on some shoulder-season weekends; the steam train follows the GTs; peakers start on hot summer afternoons and cold winter mornings and evenings (~0.09 capacity factor).
- **Outages.** Each unit takes one major planned outage per year in spring or autumn. A forced outage of a turbine, generator or GSU trips the unit; a feed-pump failure derates it to 60%.
- **Degradation.** Each fault has a precursor window of 10-35 days in which severity grows roughly quadratically (`s = x^2.2`) toward failure. Thermal effects are load-weighted, so they must be judged against load (a "load-adjusted thermal deviation"), not against a fixed threshold.
- **Realistic labels.** About 10% of failures are sudden (no precursor). About 20-35% of developing faults are caught by existing condition-based maintenance before they fail, so they show a partial precursor and no forced outage.

## Intentional data-quality flaws

| Source | Flaw | How to detect |
|---|---|---|
| SCADA | Random null cells (~0.4% per sensor) | Null profiling |
| SCADA | Sensor dropouts: 2-36 h blocks of nulls, about 20% exported as `-9999` sentinels | Gap detection, sentinel scan |
| SCADA | Exact duplicate rows (re-sent records) | Duplicate on all columns |
| SCADA | Conflicting duplicates (same asset + timestamp, values differ ~1.5%) | Duplicate on (asset_id, reading_ts) |
| SCADA | Physically impossible values (850 deg C bearing, 65,535 rpm, negative vibration or MW, 612 deg C oil) | Range checks |
| SCADA | Stuck vibration sensor (identical value for 4-6 days) on two assets | Rolling standard deviation = 0 while running |
| SCADA | Bearing temperature tag exported in **Fahrenheit** for 21 days on one pump | Level shift of about +50 with no load change |
| Work orders | Inconsistent `wo_type` labels (`FO`, `Forced Outage`, `PM`, `CBM` ...) | Domain check against the 4 valid codes |
| Work orders | Mixed date formats (`MM/DD/YYYY HH:MM` in some `start_ts`) | Parse failures with the ISO format |
| Work orders | Missing `total_cost_usd`; missing `end_ts` | Null profiling (recompute cost from labor + parts) |
| Work orders | `start_ts` and `end_ts` swapped (negative duration) | `end_ts < start_ts` |
| Work orders, tests | Malformed asset IDs (lower case, extra spaces, missing hyphen) | Referential check against the registry |
| Work orders, production, tests | Duplicate rows | Duplicate keys |
| Production | Missing unit-days, null MWh, negative MWh, `available_hours` > 24 | Completeness and range checks |
| Tests | Inconsistent result labels (`Pass`, `pass`, `P`, `Fail`, `F` ...); null measures; impossible THD (85%, 120%, -2%) | Domain and range checks |
| Registry | Missing manufacturer | Null profiling |

The exact counts for a given seed are in `data/ground_truth/generation_manifest.json`.
