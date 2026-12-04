/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Phase 2: load cleaned files into the star schema

   Run from the REPOSITORY ROOT (the copy paths are relative):
       psql -d powerplant_pdm -f sql/ddl/01_create_star_schema.sql
       psql -d powerplant_pdm -f sql/etl/02_create_staging.sql
       psql -d powerplant_pdm -f sql/etl/03_load_warehouse.sql

   Steps: (1) bulk-load the cleaned CSVs in data/processed into stg, (2) build dimensions
   with surrogate keys, (3) load facts by resolving natural keys to surrogate
   keys, (4) post-load reconciliation checks. Re-runnable: facts and the
   loaded dimension rows are cleared first; the unknown (key 0) members and
   the static dimensions seeded by the DDL are kept.
   The column-by-column rules are documented in docs/05_source_to_target_mapping.md.
   ============================================================================= */
\set ON_ERROR_STOP on
\timing off

-- -----------------------------------------------------------------------------
-- 1. Extract: bulk-load cleaned CSVs into staging
-- -----------------------------------------------------------------------------
TRUNCATE stg.asset_registry, stg.failure_mode_catalog, stg.scada_sensor,
         stg.maintenance_work_orders, stg.production_daily, stg.quality_reliability_reports;

\copy stg.asset_registry              FROM 'data/processed/asset_registry_clean.csv'              WITH (FORMAT csv, HEADER true)
\copy stg.failure_mode_catalog        FROM 'data/processed/failure_mode_catalog_clean.csv'        WITH (FORMAT csv, HEADER true)
\copy stg.scada_sensor                FROM 'data/processed/scada_sensor_clean.csv'                WITH (FORMAT csv, HEADER true)
\copy stg.maintenance_work_orders     FROM 'data/processed/maintenance_work_orders_clean.csv'     WITH (FORMAT csv, HEADER true)
\copy stg.production_daily            FROM 'data/processed/production_daily_clean.csv'            WITH (FORMAT csv, HEADER true)
\copy stg.quality_reliability_reports FROM 'data/processed/quality_reliability_reports_clean.csv' WITH (FORMAT csv, HEADER true)

BEGIN;
SET search_path TO dw;

-- Clear previous load (children first)
TRUNCATE fact_sensor_reading_hourly, fact_maintenance_work_order, fact_production_daily,
         fact_reliability_test, fact_asset_risk_daily;
DELETE FROM dim_asset        WHERE asset_key > 0;
DELETE FROM dim_unit         WHERE unit_key > 0;
DELETE FROM dim_failure_mode WHERE failure_mode_key > 0;

-- -----------------------------------------------------------------------------
-- 2. Dimensions
-- -----------------------------------------------------------------------------
INSERT INTO dim_unit (unit_key, unit_id, unit_name, plant_id, plant_name, dispatch_profile,
                      dispatch_profile_desc, net_capacity_mw)
SELECT ROW_NUMBER() OVER (ORDER BY unit_id),
       unit_id, unit_name, plant_id, plant_name, dispatch_profile,
       CASE dispatch_profile
            WHEN 'BASE'   THEN 'Base-load steam'
            WHEN 'CC_GT'  THEN 'Combined-cycle gas turbine'
            WHEN 'CC_ST'  THEN 'Combined-cycle steam turbine'
            WHEN 'PEAKER' THEN 'Simple-cycle peaker'
            ELSE 'Other' END,
       unit_capacity_mw
FROM (SELECT DISTINCT unit_id, unit_name, plant_id, plant_name, dispatch_profile, unit_capacity_mw
      FROM stg.asset_registry) u;

INSERT INTO dim_asset (asset_key, asset_id, asset_name, asset_type_code, asset_type_name, asset_class,
                       unit_key, unit_id, plant_id, plant_name, manufacturer, model, nameplate_rating,
                       nameplate_unit, rated_speed_rpm, pressure_tag, commission_date, criticality,
                       iso_10816_group, vib_zone_ab_mm_s, vib_zone_bc_mm_s, vib_zone_cd_mm_s,
                       effective_from, effective_to, is_current)
SELECT ROW_NUMBER() OVER (ORDER BY r.unit_id, r.asset_id),
       r.asset_id, r.asset_name, r.asset_type, r.asset_type_name, r.asset_class,
       u.unit_key, r.unit_id, r.plant_id, r.plant_name, COALESCE(r.manufacturer, 'Unknown'), r.model,
       r.nameplate_rating, r.nameplate_unit, r.rated_speed_rpm, r.pressure_tag, r.commission_date,
       r.criticality, r.iso_10816_group, r.vib_zone_ab_mm_s, r.vib_zone_bc_mm_s, r.vib_zone_cd_mm_s,
       r.commission_date, DATE '9999-12-31', TRUE
FROM stg.asset_registry r
JOIN dim_unit u ON u.unit_id = r.unit_id;

INSERT INTO dim_failure_mode (failure_mode_key, failure_mode_code, failure_mode_desc, asset_type_code,
                              component, typical_replacement, leading_signals)
SELECT ROW_NUMBER() OVER (ORDER BY asset_type, failure_mode_code),
       failure_mode_code, failure_mode_desc, asset_type, component, typical_replacement, leading_signals
FROM stg.failure_mode_catalog;

-- -----------------------------------------------------------------------------
-- 3. Facts
-- -----------------------------------------------------------------------------

-- 3a. SCADA hourly readings
INSERT INTO fact_sensor_reading_hourly (asset_key, unit_key, date_key, hour_key, reading_ts, operating_state,
       load_mw, rpm, bearing_temp_c, shaft_vibration_mm_s, winding_temp_c, top_oil_temp_c,
       process_pressure_bar, ambient_temp_c, vibration_iso_zone, dq_issue_code, is_imputed)
SELECT a.asset_key, a.unit_key,
       TO_CHAR(s.reading_ts, 'YYYYMMDD')::INT,
       EXTRACT(HOUR FROM s.reading_ts)::SMALLINT,
       s.reading_ts, s.operating_state,
       s.load_mw, s.rpm, s.bearing_temp_c, s.shaft_vibration_mm_s, s.winding_temp_c, s.top_oil_temp_c,
       s.process_pressure_bar, s.ambient_temp_c, s.vibration_iso_zone, s.dq_issue_code, COALESCE(s.is_imputed, FALSE)
FROM stg.scada_sensor s
JOIN dim_asset a ON a.asset_id = s.asset_id AND a.is_current;

-- 3b. Maintenance work orders
INSERT INTO fact_maintenance_work_order (work_order_id, asset_key, unit_key, maintenance_type_key, failure_mode_key,
       reported_date_key, start_date_key, end_date_key, outage_id, priority, reported_ts, start_ts, end_ts,
       repair_duration_hrs, crew_size, labor_hours, labor_cost_usd, parts_cost_usd, total_cost_usd,
       mwh_lost, dispatch_penalty_usd, component_replaced, is_forced_outage, dq_issue_code)
SELECT w.work_order_id, a.asset_key, a.unit_key,
       COALESCE(mt.maintenance_type_key, 0),
       COALESCE(fm.failure_mode_key, 0),
       TO_CHAR(w.reported_ts, 'YYYYMMDD')::INT,
       TO_CHAR(w.start_ts, 'YYYYMMDD')::INT,
       TO_CHAR(w.end_ts, 'YYYYMMDD')::INT,
       w.outage_id, w.priority, w.reported_ts, w.start_ts, w.end_ts,
       w.repair_duration_hrs, w.crew_size, w.labor_hours, w.labor_cost_usd, w.parts_cost_usd, w.total_cost_usd,
       COALESCE(w.mwh_lost, 0), COALESCE(w.dispatch_penalty_usd, 0), w.component_replaced,
       w.wo_type_code = 'FORCED_OUTAGE', w.dq_issue_code
FROM stg.maintenance_work_orders w
JOIN dim_asset a                  ON a.asset_id = w.asset_id AND a.is_current
LEFT JOIN dim_maintenance_type mt ON mt.wo_type_code = w.wo_type_code
LEFT JOIN dim_failure_mode fm     ON fm.failure_mode_code = w.failure_mode_code;

-- 3c. Daily production
INSERT INTO fact_production_daily (unit_key, date_key, net_capacity_mw, mwh_generated, period_hours, service_hours,
       available_hours, reserve_shutdown_hours, planned_outage_hours, forced_outage_hours, derated_hours,
       unit_starts, load_cycles, dq_issue_code)
SELECT u.unit_key, TO_CHAR(p.production_date, 'YYYYMMDD')::INT, p.net_capacity_mw, p.mwh_generated, 24,
       p.service_hours, p.available_hours, p.reserve_shutdown_hours, p.planned_outage_hours,
       p.forced_outage_hours, p.derated_hours, p.unit_starts, p.load_cycles, p.dq_issue_code
FROM stg.production_daily p
JOIN dim_unit u ON u.unit_id = p.unit_id;

-- 3d. Quality / reliability tests
INSERT INTO fact_reliability_test (report_id, asset_key, unit_key, date_key, test_type_key, thd_pct,
       voltage_deviation_pct, frequency_deviation_hz, tdcg_ppm, acetylene_ppm, oil_dielectric_kv, oil_moisture_ppm,
       insulation_resistance_mohm, polarization_index, test_result, defect_type, is_defect, is_triggered_test,
       dq_issue_code)
SELECT q.report_id, a.asset_key, a.unit_key, TO_CHAR(q.report_date, 'YYYYMMDD')::INT, t.test_type_key,
       q.thd_pct, q.voltage_deviation_pct, q.frequency_deviation_hz, q.tdcg_ppm, q.acetylene_ppm,
       q.oil_dielectric_kv, q.oil_moisture_ppm, q.insulation_resistance_mohm, q.polarization_index,
       q.test_result, q.defect_type, q.is_defect, COALESCE(q.is_triggered_test, FALSE), q.dq_issue_code
FROM stg.quality_reliability_reports q
JOIN dim_asset a            ON a.asset_id = q.asset_id AND a.is_current
JOIN dim_reliability_test t ON t.test_type_code = q.report_type;

COMMIT;

ANALYZE dw.fact_sensor_reading_hourly;
ANALYZE dw.fact_maintenance_work_order;
ANALYZE dw.fact_production_daily;
ANALYZE dw.fact_reliability_test;

-- -----------------------------------------------------------------------------
-- 4. Post-load reconciliation: staging rows vs loaded rows (any rejects = key lookup failures)
-- -----------------------------------------------------------------------------
SELECT 'fact_sensor_reading_hourly'  AS target, (SELECT COUNT(*) FROM stg.scada_sensor) AS staged,
       (SELECT COUNT(*) FROM dw.fact_sensor_reading_hourly) AS loaded
UNION ALL
SELECT 'fact_maintenance_work_order', (SELECT COUNT(*) FROM stg.maintenance_work_orders),
       (SELECT COUNT(*) FROM dw.fact_maintenance_work_order)
UNION ALL
SELECT 'fact_production_daily', (SELECT COUNT(*) FROM stg.production_daily),
       (SELECT COUNT(*) FROM dw.fact_production_daily)
UNION ALL
SELECT 'fact_reliability_test', (SELECT COUNT(*) FROM stg.quality_reliability_reports),
       (SELECT COUNT(*) FROM dw.fact_reliability_test)
UNION ALL
SELECT 'dim_asset (excl. unknown)', (SELECT COUNT(*) FROM stg.asset_registry),
       (SELECT COUNT(*) FROM dw.dim_asset WHERE asset_key > 0)
UNION ALL
SELECT 'work orders mapped to UNKNOWN type', 0,
       (SELECT COUNT(*) FROM dw.fact_maintenance_work_order WHERE maintenance_type_key = 0);

-- Control totals: must match the cleaned CSVs to the cent / MWh
SELECT ROUND(SUM(total_cost_usd), 2) AS total_maintenance_cost_usd,
       ROUND(SUM(mwh_lost), 1)       AS total_mwh_lost
FROM dw.fact_maintenance_work_order;
SELECT ROUND(SUM(mwh_generated), 1)  AS total_mwh_generated FROM dw.fact_production_daily;
