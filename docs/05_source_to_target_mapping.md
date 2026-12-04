# 5. Source-to-Target Mapping

**Flow:** `data/raw/*.csv` (source) → `src/clean_data.py` → `data/processed/*_clean.csv` → `stg.*` (staging, 1:1 with the cleaned files) → `dw.*` star schema (target).

| Script | Step |
|---|---|
| `src/clean_data.py` | Cleaning and standardization rules (section 5.2). Rule IDs such as S7 and W4 refer to `docs/04_data_quality_report.md`. |
| `sql/etl/02_create_staging.sql` | Staging tables, one per cleaned file, columns named as in the CSV header |
| `sql/etl/03_load_warehouse.sql` | Surrogate keys, key lookups, derived columns, load into `dw` |

Notation: **Direct** = copied unchanged. **Lookup** = natural key resolved to a surrogate key. **Derived** = calculated.

---

## 5.1 Load order and keys

| Order | Target | Load type | Grain / key | Source |
|---|---|---|---|---|
| 0 | `dim_date`, `dim_time_of_day`, `dim_maintenance_type`, `dim_reliability_test`, unknown members (key 0) | Seeded by the DDL | static | `01_create_star_schema.sql` |
| 1 | `dim_unit` | Full reload | `unit_key` = ROW_NUMBER over `unit_id` | distinct units in `asset_registry` |
| 2 | `dim_asset` | Full reload (SCD2 columns set) | `asset_key` = ROW_NUMBER over (`unit_id`, `asset_id`) | `asset_registry` |
| 3 | `dim_failure_mode` | Full reload | `failure_mode_key` = ROW_NUMBER over (`asset_type`, code) | `failure_mode_catalog` |
| 4 | `fact_sensor_reading_hourly` | Truncate and insert | (`asset_key`, `reading_ts`) unique | `scada_sensor_readings` |
| 5 | `fact_maintenance_work_order` | Truncate and insert | `work_order_id` unique | `maintenance_work_orders` |
| 6 | `fact_production_daily` | Truncate and insert | (`unit_key`, `date_key`) PK | `production_daily` (+ SCADA for rebuilt days) |
| 7 | `fact_reliability_test` | Truncate and insert | `report_id` unique | `quality_reliability_reports` |
| 8 | `fact_asset_risk_daily` | Phases 3-4 (ML output) | (`asset_key`, `date_key`) PK | health score + model scores |

Key lookups use inner joins, so a row whose key cannot be resolved would be dropped. The post-load reconciliation in `03_load_warehouse.sql` compares staged and loaded row counts to prove that none were dropped. All counts match (`04_data_quality_report.md`, section 4.7).

---

## 5.2 Column mappings

### `dim_unit` ← `asset_registry.csv`

| Target column | Source | Transformation |
|---|---|---|
| unit_key | — | Derived: ROW_NUMBER() ordered by `unit_id` |
| unit_id, unit_name, plant_id, plant_name, dispatch_profile | same names | Direct (DISTINCT per unit) |
| dispatch_profile_desc | dispatch_profile | Derived: BASE → "Base-load steam", CC_GT → "Combined-cycle gas turbine", CC_ST → "Combined-cycle steam turbine", PEAKER → "Simple-cycle peaker" |
| net_capacity_mw | unit_capacity_mw | Direct |

### `dim_asset` ← `asset_registry.csv`

| Target column | Source | Transformation |
|---|---|---|
| asset_key | — | Derived: ROW_NUMBER() ordered by `unit_id`, `asset_id` |
| asset_id, asset_name, asset_type_name, model, nameplate_rating, nameplate_unit, rated_speed_rpm, pressure_tag, commission_date, criticality, iso_10816_group, plant_id, plant_name, unit_id | same names | Direct |
| asset_type_code | asset_type | Direct (GT / ST / GEN / GSU / BFP) |
| asset_class | asset_type | Derived in cleaning: GSU → Static, otherwise Rotating |
| unit_key | unit_id | Lookup → `dim_unit` |
| manufacturer | manufacturer | NULL → 'Unknown' (rule R1) |
| vib_zone_ab_mm_s / bc / cd | — | Derived: ISO 10816-3 rigid-foundation limits 2.3 / 4.5 / 7.1 mm/s for rotating assets, NULL for transformers |
| effective_from | commission_date | Derived (SCD2 start) |
| effective_to, is_current | — | '9999-12-31', TRUE |

### `dim_failure_mode` ← `failure_mode_catalog.csv`

| Target column | Source | Transformation |
|---|---|---|
| failure_mode_key | — | ROW_NUMBER() ordered by asset type, code |
| failure_mode_code, failure_mode_desc, component, typical_replacement, leading_signals | same names | Direct |
| asset_type_code | asset_type | Direct |

### `fact_sensor_reading_hourly` ← `scada_sensor_readings.csv`

| Target column | Source column | Transformation (cleaning rule → load) |
|---|---|---|
| asset_key, unit_key | asset_id | Normalize the ID → Lookup `dim_asset` (`unit_key` taken from the asset) |
| date_key | reading_ts | Derived: `TO_CHAR(reading_ts,'YYYYMMDD')::INT` |
| hour_key | reading_ts | Derived: `EXTRACT(HOUR)` |
| reading_ts | reading_ts | Parse ISO timestamp (S2). Exact duplicates dropped (S3). Conflicting duplicates collapsed to one row (S5) |
| operating_state | operating_state | Short gaps filled from neighbours, else inferred from rpm/load (S11); NULL inside long dropouts |
| load_mw | load_mw | -9999 → NULL (S4); below 0 or above 110% of unit capacity (BFP: above 10 MW) → NULL (S7); gaps of 3 h or less interpolated (S12) |
| rpm | rpm | -9999 → NULL; above 7,000 → NULL; short-gap interpolation |
| bearing_temp_c | bearing_temp_c | -9999 → NULL; outside -30 to 200 → NULL; **Fahrenheit block → (F - 32) / 1.8** (S8); stuck runs → NULL (S9); short-gap interpolation |
| shaft_vibration_mm_s | shaft_vibration_mm_s | -9999 → NULL; outside 0 to 50 → NULL; **stuck runs → NULL, not interpolated** (S9); short-gap interpolation |
| winding_temp_c | winding_temp_c | -9999 → NULL; outside -30 to 250 → NULL; stuck check; short-gap interpolation |
| top_oil_temp_c | top_oil_temp_c | -9999 → NULL; outside -30 to 150 → NULL; stuck check; short-gap interpolation |
| process_pressure_bar | process_pressure_bar | -9999 → NULL; outside 0 to 250 → NULL; stuck check; short-gap interpolation |
| ambient_temp_c | ambient_temp_c | -9999 → NULL; outside -40 to 50 → NULL; short-gap interpolation |
| vibration_iso_zone | shaft_vibration_mm_s, operating_state | Derived: A ≤ 2.3 < B ≤ 4.5 < C ≤ 7.1 < D, RUNNING hours only |
| dq_issue_code | — | Derived: pipe-separated list of SENTINEL, DUPLICATE_RESOLVED, OUT_OF_RANGE, UOM_F_TO_C, STUCK_SENSOR, DROPOUT, IMPUTED |
| is_imputed | — | Derived: TRUE if any tag was interpolated |
| sensor_reading_key | — | Identity |

Rule applied to every tag: values in tags that do not apply to the asset type (for example RPM on a transformer) must be NULL (S6).

### `fact_maintenance_work_order` ← `maintenance_work_orders.csv`

| Target column | Source column | Transformation |
|---|---|---|
| work_order_id | work_order_id | Direct; exact duplicates dropped (W1) |
| asset_key, unit_key | asset_id | Trim, upper-case, restore hyphen (W3) → Lookup `dim_asset` |
| maintenance_type_key | wo_type | Map variants to FORCED_OUTAGE / PLANNED_OUTAGE / PREVENTIVE / CONDITION_BASED (W4) → Lookup `dim_maintenance_type` (unmapped → 0) |
| failure_mode_key | failure_mode_code | Lookup `dim_failure_mode`; NULL → 0 (N/A) |
| reported_date_key, start_date_key, end_date_key | reported_ts, start_ts, end_ts | Derived YYYYMMDD; `end_date_key` NULL when `end_ts` is NULL |
| reported_ts, start_ts | same | Parse ISO or `MM/DD/YYYY HH:MM` (W5); swap back when end < start (W6) |
| end_ts | end_ts | As above; missing → recovered from the outage group or SCADA return-to-service (W7), else NULL |
| repair_duration_hrs | — | Derived: `end_ts - start_ts` in hours (W8) |
| outage_id, priority, crew_size, labor_hours, labor_cost_usd, parts_cost_usd, component_replaced | same | Direct |
| total_cost_usd | total_cost_usd | NULL → labor + parts (W9) |
| mwh_lost, dispatch_penalty_usd | same | Direct; NULL → 0 |
| is_forced_outage | wo_type | Derived: standardized type = FORCED_OUTAGE |
| dq_issue_code | — | ID_FIXED, TYPE_MAPPED, DATE_FORMAT, DATES_SWAPPED, END_TS_RECOVERED, END_TS_MISSING, COST_RECOMPUTED |
| *(not loaded)* | description, status | Kept in the cleaned CSV for reference |

### `fact_production_daily` ← `production_daily.csv` (+ SCADA)

| Target column | Source column | Transformation |
|---|---|---|
| unit_key | unit_id | Lookup `dim_unit` |
| date_key | production_date | Derived YYYYMMDD; full unit x day grid enforced, duplicates dropped (P1) |
| net_capacity_mw | net_capacity_mw | Direct (from the registry for rebuilt days) |
| mwh_generated | mwh_generated | NULL → SCADA MWh (P3); negative → sign flipped after SCADA confirmation (P4); missing day → SCADA MWh (P2) |
| service_hours, reserve_shutdown_hours, planned_outage_hours, forced_outage_hours, derated_hours, unit_starts, load_cycles | same | Direct; missing day → rebuilt from the generator's SCADA state and the work-order windows (P2) |
| available_hours | available_hours | If `available + planned + forced` is not 24 → 24 - planned - forced (P5) |
| period_hours | — | Constant 24 |
| dq_issue_code | — | RECONSTRUCTED_FROM_SCADA, MWH_FROM_SCADA, SIGN_FIXED, HOURS_RECOMPUTED |
| *(not loaded)* | plant_id | Available through `dim_unit` |

### `fact_reliability_test` ← `quality_reliability_reports.csv`

| Target column | Source column | Transformation |
|---|---|---|
| report_id | report_id | Direct; duplicates dropped (Q1) |
| asset_key, unit_key | asset_id | Normalize the ID (Q2) → Lookup `dim_asset` |
| date_key | report_date | Derived YYYYMMDD |
| test_type_key | report_type | Lookup `dim_reliability_test` (POWER_QUALITY 1, OIL_DGA 2, INSULATION 3) |
| thd_pct | thd_pct | Outside 0 to 50 → NULL (Q4) |
| voltage_deviation_pct, frequency_deviation_hz, tdcg_ppm, acetylene_ppm, oil_dielectric_kv, oil_moisture_ppm, insulation_resistance_mohm, polarization_index | same | Direct (NULL kept, Q5) |
| test_result | test_result | Map variants to PASS / WARN / FAIL (Q3) |
| defect_type | defect_type | Direct |
| is_defect | test_result | Derived: result in (WARN, FAIL) |
| is_triggered_test | is_triggered_test | Direct; NULL → FALSE |
| dq_issue_code | — | ID_FIXED, RESULT_MAPPED, OUT_OF_RANGE, MEASURE_MISSING |

---

## 5.3 Derived analytical objects (built on the star schema)

| Object | Built from | Purpose |
|---|---|---|
| `vw_kpi_unit_monthly`, `vw_kpi_fleet_summary`, `vw_kpi_asset_type_reliability`, `vw_kpi_maintenance_mix` | facts + dims | The four KPIs plus MTBF / MTTR and the maintenance mix |
| `vw_sensor_stable_running` | `fact_sensor_reading_hourly` | Running hours more than 3 h after a start |
| `mv_thermal_baseline` | stable running hours | Normal temperature rise and pressure per asset x 10% load band |
| `mv_asset_daily_condition` | stable running hours + baseline | Asset x day load-adjusted deviations, vibration p95, ISO zone |
| `vw_asset_health_score_daily` | daily condition + lab tests | Rule-based Health Score 0-100 |
| `vw_failure_events`, `vw_failure_mode_summary`, `vw_prefailure_signature`, `vw_cost_of_unreliability_pareto` | work orders + health score | Failure analytics |

See `docs/07_sql_analytics.md` for definitions and results.
