/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Phase 2: staging schema (stg)

   One table per cleaned file in data/processed/. Columns mirror the CSV
   headers exactly so the bulk copy needs no column list. Types are permissive enough
   that a bad row fails loudly in 03_load_warehouse.sql (where keys are
   resolved and constraints apply), not silently here.

   Re-runnable: drops and recreates the stg schema.
   ============================================================================= */

DROP SCHEMA IF EXISTS stg CASCADE;
CREATE SCHEMA stg;
SET search_path TO stg;

CREATE TABLE asset_registry (
    asset_id            TEXT, asset_name TEXT, asset_type TEXT, asset_type_name TEXT,
    plant_id            TEXT, plant_name TEXT, unit_id TEXT, unit_name TEXT,
    dispatch_profile    TEXT, unit_capacity_mw NUMERIC, manufacturer TEXT, model TEXT,
    nameplate_rating    NUMERIC, nameplate_unit TEXT, rated_speed_rpm INTEGER, pressure_tag TEXT,
    commission_date     DATE, criticality TEXT, iso_10816_group TEXT, asset_class TEXT,
    vib_zone_ab_mm_s    NUMERIC, vib_zone_bc_mm_s NUMERIC, vib_zone_cd_mm_s NUMERIC
);

CREATE TABLE failure_mode_catalog (
    failure_mode_code TEXT, failure_mode_desc TEXT, asset_type TEXT,
    component TEXT, typical_replacement TEXT, leading_signals TEXT
);

CREATE TABLE scada_sensor (
    asset_id TEXT, reading_ts TIMESTAMP, operating_state TEXT,
    load_mw NUMERIC, rpm NUMERIC, bearing_temp_c NUMERIC, shaft_vibration_mm_s NUMERIC,
    winding_temp_c NUMERIC, top_oil_temp_c NUMERIC, process_pressure_bar NUMERIC, ambient_temp_c NUMERIC,
    vibration_iso_zone TEXT, is_imputed BOOLEAN, dq_issue_code TEXT
);

CREATE TABLE maintenance_work_orders (
    work_order_id TEXT, asset_id TEXT, unit_id TEXT, wo_type_code TEXT, priority TEXT, outage_id TEXT,
    failure_mode_code TEXT, component_replaced TEXT, description TEXT,
    reported_ts TIMESTAMP, start_ts TIMESTAMP, end_ts TIMESTAMP, repair_duration_hrs NUMERIC,
    crew_size INTEGER, labor_hours NUMERIC, labor_cost_usd NUMERIC, parts_cost_usd NUMERIC,
    total_cost_usd NUMERIC, mwh_lost NUMERIC, dispatch_penalty_usd NUMERIC,
    is_forced_outage BOOLEAN, status TEXT, dq_issue_code TEXT
);

CREATE TABLE production_daily (
    production_date DATE, unit_id TEXT, plant_id TEXT, net_capacity_mw NUMERIC, mwh_generated NUMERIC,
    service_hours INTEGER, available_hours INTEGER, reserve_shutdown_hours INTEGER,
    planned_outage_hours INTEGER, forced_outage_hours INTEGER, derated_hours INTEGER,
    unit_starts INTEGER, load_cycles INTEGER, dq_issue_code TEXT
);

CREATE TABLE quality_reliability_reports (
    report_id TEXT, asset_id TEXT, report_date DATE, report_type TEXT,
    thd_pct NUMERIC, voltage_deviation_pct NUMERIC, frequency_deviation_hz NUMERIC,
    tdcg_ppm NUMERIC, acetylene_ppm NUMERIC, oil_dielectric_kv NUMERIC, oil_moisture_ppm NUMERIC,
    insulation_resistance_mohm NUMERIC, polarization_index NUMERIC,
    test_result TEXT, defect_type TEXT, is_defect BOOLEAN, is_triggered_test BOOLEAN, dq_issue_code TEXT
);
