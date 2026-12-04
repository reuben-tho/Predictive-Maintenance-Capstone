/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Deliverable 6: Star Schema DDL  (target: PostgreSQL 14+)

   Schema  : dw   (analytics / presentation layer that Power BI connects to)
   Design  : Kimball star schema with conformed dimensions
             - dim_date, dim_time_of_day, dim_unit, dim_asset,
               dim_maintenance_type, dim_failure_mode, dim_reliability_test
             - 5 fact tables:
               fact_sensor_reading_hourly      (grain: asset x hour)          SCADA / IoT
               fact_maintenance_work_order     (grain: one work order)        CMMS logs
               fact_production_daily           (grain: generating unit x day) Production
               fact_reliability_test           (grain: one test / report)     Quality & reliability
               fact_asset_risk_daily           (grain: asset x day)           ML output (Phases 3-4)

   Every fact carries unit_key as well as asset_key (where relevant) so that
   dim_unit acts as a single conformed plant/unit slicer in Power BI.
   Key 0 in each dimension is the "Unknown / Not applicable" member.

   Re-runnable: drops and recreates the dw schema.
   ============================================================================= */

DROP SCHEMA IF EXISTS dw CASCADE;
CREATE SCHEMA dw;
SET search_path TO dw;

/* -----------------------------------------------------------------------------
   DIMENSIONS
   ----------------------------------------------------------------------------- */

-- Calendar dimension (one row per day).
CREATE TABLE dim_date (
    date_key               INTEGER      PRIMARY KEY,          -- YYYYMMDD
    full_date              DATE         NOT NULL UNIQUE,
    day_of_month           SMALLINT     NOT NULL,
    day_name               VARCHAR(9)   NOT NULL,
    day_of_week_iso        SMALLINT     NOT NULL,             -- 1 = Monday
    is_weekend             BOOLEAN      NOT NULL,
    iso_week               SMALLINT     NOT NULL,
    month_num              SMALLINT     NOT NULL,
    month_name             VARCHAR(9)   NOT NULL,
    month_short            CHAR(3)      NOT NULL,
    year_month             CHAR(7)      NOT NULL,             -- 2025-07
    quarter_num            SMALLINT     NOT NULL,
    year_num               SMALLINT     NOT NULL,
    season                 VARCHAR(6)   NOT NULL,             -- Winter / Spring / Summer / Autumn
    is_peak_demand_season  BOOLEAN      NOT NULL,             -- Jun-Sep and Dec-Feb
    is_outage_season       BOOLEAN      NOT NULL              -- spring / autumn shoulder months
);

-- Hour-of-day dimension for the hourly SCADA fact.
CREATE TABLE dim_time_of_day (
    hour_key               SMALLINT     PRIMARY KEY CHECK (hour_key BETWEEN 0 AND 23),
    hour_label             CHAR(5)      NOT NULL,             -- 14:00
    day_period             VARCHAR(9)   NOT NULL,             -- Night / Morning / Afternoon / Evening
    is_on_peak             BOOLEAN      NOT NULL              -- 07:00-22:59 market on-peak block
);

-- Generating unit (conformed plant/unit dimension).
CREATE TABLE dim_unit (
    unit_key               SMALLINT     PRIMARY KEY,
    unit_id                VARCHAR(12)  NOT NULL UNIQUE,      -- PLT01-U1
    unit_name              VARCHAR(80)  NOT NULL,
    plant_id               VARCHAR(8)   NOT NULL,
    plant_name             VARCHAR(80)  NOT NULL,
    dispatch_profile       VARCHAR(10)  NOT NULL,             -- BASE / CC_GT / CC_ST / PEAKER
    dispatch_profile_desc  VARCHAR(40)  NOT NULL,
    net_capacity_mw        NUMERIC(8,2) NOT NULL
);

-- Asset master (SCD Type 2 ready: one current row per asset_id).
CREATE TABLE dim_asset (
    asset_key              SMALLINT     PRIMARY KEY,
    asset_id               VARCHAR(12)  NOT NULL,             -- natural key, e.g. GT-101
    asset_name             VARCHAR(120) NOT NULL,
    asset_type_code        VARCHAR(4)   NOT NULL,             -- GT / ST / GEN / GSU / BFP
    asset_type_name        VARCHAR(40)  NOT NULL,
    asset_class            VARCHAR(10)  NOT NULL,             -- Rotating / Static
    unit_key               SMALLINT     NOT NULL REFERENCES dim_unit(unit_key),
    unit_id                VARCHAR(12)  NOT NULL,
    plant_id               VARCHAR(8)   NOT NULL,
    plant_name             VARCHAR(80)  NOT NULL,
    manufacturer           VARCHAR(60)  NOT NULL DEFAULT 'Unknown',
    model                  VARCHAR(60),
    nameplate_rating       NUMERIC(8,2),
    nameplate_unit         VARCHAR(12),                       -- MW / MVA / MW (motor)
    rated_speed_rpm        INTEGER,
    pressure_tag           VARCHAR(40),                       -- what process_pressure_bar measures
    commission_date        DATE,
    criticality            CHAR(1)      NOT NULL,             -- A (unit-tripping) / B (redundant)
    iso_10816_group        VARCHAR(40),
    vib_zone_ab_mm_s       NUMERIC(5,2),                      -- ISO 10816-3 zone boundaries (rigid mount)
    vib_zone_bc_mm_s       NUMERIC(5,2),
    vib_zone_cd_mm_s       NUMERIC(5,2),
    effective_from         DATE         NOT NULL DEFAULT DATE '1900-01-01',
    effective_to           DATE         NOT NULL DEFAULT DATE '9999-12-31',
    is_current             BOOLEAN      NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_dim_asset_version UNIQUE (asset_id, effective_from)
);

CREATE TABLE dim_maintenance_type (
    maintenance_type_key   SMALLINT     PRIMARY KEY,
    wo_type_code           VARCHAR(20)  NOT NULL UNIQUE,      -- FORCED_OUTAGE, PLANNED_OUTAGE, ...
    wo_type_name           VARCHAR(40)  NOT NULL,
    maintenance_strategy   VARCHAR(12)  NOT NULL,             -- Reactive / Preventive / Predictive / Planned
    is_planned             BOOLEAN      NOT NULL,
    is_unscheduled_outage  BOOLEAN      NOT NULL
);

CREATE TABLE dim_failure_mode (
    failure_mode_key       SMALLINT     PRIMARY KEY,
    failure_mode_code      VARCHAR(20)  NOT NULL UNIQUE,
    failure_mode_desc      VARCHAR(80)  NOT NULL,
    asset_type_code        VARCHAR(4)   NOT NULL,
    component              VARCHAR(40)  NOT NULL,
    typical_replacement    VARCHAR(60),
    leading_signals        VARCHAR(80)                        -- pipe-separated signal list
);

CREATE TABLE dim_reliability_test (
    test_type_key          SMALLINT     PRIMARY KEY,
    test_type_code         VARCHAR(16)  NOT NULL UNIQUE,      -- POWER_QUALITY / OIL_DGA / INSULATION
    test_type_name         VARCHAR(60)  NOT NULL,
    reference_standard     VARCHAR(60)  NOT NULL,
    scheduled_frequency    VARCHAR(30)  NOT NULL
);

/* -----------------------------------------------------------------------------
   FACTS
   ----------------------------------------------------------------------------- */

-- 1. SCADA / IoT sensors. Grain: one asset, one hour (after de-duplication).
CREATE TABLE fact_sensor_reading_hourly (
    sensor_reading_key     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    asset_key              SMALLINT     NOT NULL REFERENCES dim_asset(asset_key),
    unit_key               SMALLINT     NOT NULL REFERENCES dim_unit(unit_key),
    date_key               INTEGER      NOT NULL REFERENCES dim_date(date_key),
    hour_key               SMALLINT     NOT NULL REFERENCES dim_time_of_day(hour_key),
    reading_ts             TIMESTAMP    NOT NULL,
    operating_state        VARCHAR(8),                        -- RUNNING / STANDBY / OUTAGE / NULL (comms loss)
    load_mw                NUMERIC(8,2),
    rpm                    NUMERIC(8,1),
    bearing_temp_c         NUMERIC(6,2),
    shaft_vibration_mm_s   NUMERIC(6,2),
    winding_temp_c         NUMERIC(6,2),
    top_oil_temp_c         NUMERIC(6,2),
    process_pressure_bar   NUMERIC(7,2),
    ambient_temp_c         NUMERIC(5,2),
    vibration_iso_zone     CHAR(1),                           -- A / B / C / D (rotating assets only)
    dq_issue_code          VARCHAR(60),                       -- NULL = clean; pipe-separated codes, e.g. DUPLICATE_RESOLVED|IMPUTED
    is_imputed             BOOLEAN      NOT NULL DEFAULT FALSE,
    CONSTRAINT uq_sensor_asset_ts UNIQUE (asset_key, reading_ts),
    CONSTRAINT ck_sensor_state CHECK (operating_state IN ('RUNNING','STANDBY','OUTAGE')),
    CONSTRAINT ck_sensor_zone  CHECK (vibration_iso_zone IN ('A','B','C','D'))
);

-- 2. Maintenance logs. Grain: one work order.
CREATE TABLE fact_maintenance_work_order (
    work_order_key         INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    work_order_id          VARCHAR(16)  NOT NULL UNIQUE,      -- degenerate dimension
    asset_key              SMALLINT     NOT NULL REFERENCES dim_asset(asset_key),
    unit_key               SMALLINT     NOT NULL REFERENCES dim_unit(unit_key),
    maintenance_type_key   SMALLINT     NOT NULL REFERENCES dim_maintenance_type(maintenance_type_key),
    failure_mode_key       SMALLINT     NOT NULL DEFAULT 0 REFERENCES dim_failure_mode(failure_mode_key),
    reported_date_key      INTEGER      NOT NULL REFERENCES dim_date(date_key),
    start_date_key         INTEGER      NOT NULL REFERENCES dim_date(date_key),
    end_date_key           INTEGER               REFERENCES dim_date(date_key),
    outage_id              VARCHAR(24),                       -- groups WOs executed in one outage
    priority               CHAR(2)      NOT NULL,             -- P1 (emergency) .. P4 (routine)
    reported_ts            TIMESTAMP    NOT NULL,
    start_ts               TIMESTAMP    NOT NULL,
    end_ts                 TIMESTAMP,
    repair_duration_hrs    NUMERIC(8,2),
    crew_size              SMALLINT,
    labor_hours            NUMERIC(8,1),
    labor_cost_usd         NUMERIC(14,2),
    parts_cost_usd         NUMERIC(14,2),
    total_cost_usd         NUMERIC(14,2),
    mwh_lost               NUMERIC(12,1) NOT NULL DEFAULT 0,
    dispatch_penalty_usd   NUMERIC(14,2) NOT NULL DEFAULT 0,
    component_replaced     VARCHAR(60),
    is_forced_outage       BOOLEAN      NOT NULL,
    dq_issue_code          VARCHAR(60),                       -- cleaning lineage, NULL = clean
    CONSTRAINT ck_wo_dates CHECK (end_ts IS NULL OR end_ts >= start_ts),
    CONSTRAINT ck_wo_costs CHECK (total_cost_usd IS NULL OR total_cost_usd >= 0)
);

-- 3. Production. Grain: one generating unit, one day.
CREATE TABLE fact_production_daily (
    unit_key               SMALLINT     NOT NULL REFERENCES dim_unit(unit_key),
    date_key               INTEGER      NOT NULL REFERENCES dim_date(date_key),
    net_capacity_mw        NUMERIC(8,2) NOT NULL,
    mwh_generated          NUMERIC(12,1),
    period_hours           SMALLINT     NOT NULL DEFAULT 24,
    service_hours          SMALLINT     NOT NULL,
    available_hours        SMALLINT     NOT NULL,
    reserve_shutdown_hours SMALLINT     NOT NULL,
    planned_outage_hours   SMALLINT     NOT NULL,
    forced_outage_hours    SMALLINT     NOT NULL,
    derated_hours          SMALLINT     NOT NULL,
    unit_starts            SMALLINT     NOT NULL,
    load_cycles            SMALLINT     NOT NULL,
    dq_issue_code          VARCHAR(60),                       -- e.g. RECONSTRUCTED_FROM_SCADA
    PRIMARY KEY (unit_key, date_key),
    CONSTRAINT ck_prod_hours CHECK (available_hours BETWEEN 0 AND 24
                                    AND service_hours <= available_hours
                                    AND planned_outage_hours + forced_outage_hours + available_hours = period_hours),
    CONSTRAINT ck_prod_mwh   CHECK (mwh_generated IS NULL OR mwh_generated >= 0)
);

-- 4. Quality / reliability reports. Grain: one test or report.
CREATE TABLE fact_reliability_test (
    reliability_test_key   INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report_id              VARCHAR(12)  NOT NULL UNIQUE,      -- degenerate dimension
    asset_key              SMALLINT     NOT NULL REFERENCES dim_asset(asset_key),
    unit_key               SMALLINT     NOT NULL REFERENCES dim_unit(unit_key),
    date_key               INTEGER      NOT NULL REFERENCES dim_date(date_key),
    test_type_key          SMALLINT     NOT NULL REFERENCES dim_reliability_test(test_type_key),
    thd_pct                NUMERIC(6,2),
    voltage_deviation_pct  NUMERIC(6,2),
    frequency_deviation_hz NUMERIC(6,3),
    tdcg_ppm               NUMERIC(8,0),
    acetylene_ppm          NUMERIC(7,1),
    oil_dielectric_kv      NUMERIC(5,1),
    oil_moisture_ppm       NUMERIC(6,1),
    insulation_resistance_mohm NUMERIC(9,0),
    polarization_index     NUMERIC(4,2),
    test_result            VARCHAR(4)   NOT NULL,             -- PASS / WARN / FAIL
    defect_type            VARCHAR(30),
    is_defect              BOOLEAN      NOT NULL,             -- WARN or FAIL
    is_triggered_test      BOOLEAN      NOT NULL DEFAULT FALSE,
    dq_issue_code          VARCHAR(60),
    CONSTRAINT ck_test_result CHECK (test_result IN ('PASS','WARN','FAIL'))
);

-- 5. Asset health and failure risk (populated by the Phase 3 health score and
--    Phase 4 ML models). Grain: one asset, one day. Answers
--    "Which power plant assets are most likely to fail next?"
CREATE TABLE fact_asset_risk_daily (
    asset_key              SMALLINT     NOT NULL REFERENCES dim_asset(asset_key),
    unit_key               SMALLINT     NOT NULL REFERENCES dim_unit(unit_key),
    date_key               INTEGER      NOT NULL REFERENCES dim_date(date_key),
    running_hours          SMALLINT,
    avg_load_mw            NUMERIC(8,2),
    bearing_temp_dev_c     NUMERIC(6,2),                      -- load-adjusted thermal deviation
    winding_temp_dev_c     NUMERIC(6,2),
    top_oil_temp_dev_c     NUMERIC(6,2),
    vibration_p95_mm_s     NUMERIC(6,2),
    vibration_iso_zone     CHAR(1),
    health_score           NUMERIC(5,2) CHECK (health_score BETWEEN 0 AND 100),
    health_main_driver     VARCHAR(12),                       -- thermal / vibration / trend / electrical / process / none
    failure_probability_7d NUMERIC(5,4) CHECK (failure_probability_7d BETWEEN 0 AND 1),
    risk_band              VARCHAR(10),                       -- Low / Elevated / High / Critical (Phase 4 model)
    fleet_risk_rank        SMALLINT,                          -- 1 = most likely to fail next
    recommended_action     VARCHAR(40),                       -- from the scheduling model
    recommended_start_date DATE,
    expected_cost_avoided_usd NUMERIC(14,2),
    model_version          VARCHAR(20),
    PRIMARY KEY (asset_key, date_key)
);

/* -----------------------------------------------------------------------------
   INDEXES (foreign keys and common filters)
   ----------------------------------------------------------------------------- */
CREATE INDEX ix_sensor_date      ON fact_sensor_reading_hourly (date_key);
CREATE INDEX ix_sensor_unit      ON fact_sensor_reading_hourly (unit_key);
CREATE INDEX ix_wo_asset         ON fact_maintenance_work_order (asset_key);
CREATE INDEX ix_wo_type          ON fact_maintenance_work_order (maintenance_type_key);
CREATE INDEX ix_wo_start_date    ON fact_maintenance_work_order (start_date_key);
CREATE INDEX ix_prod_date        ON fact_production_daily (date_key);
CREATE INDEX ix_test_asset_date  ON fact_reliability_test (asset_key, date_key);
CREATE INDEX ix_risk_date        ON fact_asset_risk_daily (date_key);

/* -----------------------------------------------------------------------------
   STATIC DIMENSION SEEDS
   (dim_unit, dim_asset, dim_failure_mode are loaded from the cleaned CSVs in Phase 2)
   ----------------------------------------------------------------------------- */

-- dim_date: 2024-01-01 .. 2027-12-31 covers the simulation window with margin.
INSERT INTO dim_date
SELECT
    TO_CHAR(d, 'YYYYMMDD')::INT,
    d::DATE,
    EXTRACT(DAY FROM d)::SMALLINT,
    TRIM(TO_CHAR(d, 'Day')),
    EXTRACT(ISODOW FROM d)::SMALLINT,
    EXTRACT(ISODOW FROM d) IN (6, 7),
    EXTRACT(WEEK FROM d)::SMALLINT,
    EXTRACT(MONTH FROM d)::SMALLINT,
    TRIM(TO_CHAR(d, 'Month')),
    TO_CHAR(d, 'Mon'),
    TO_CHAR(d, 'YYYY-MM'),
    EXTRACT(QUARTER FROM d)::SMALLINT,
    EXTRACT(YEAR FROM d)::SMALLINT,
    CASE WHEN EXTRACT(MONTH FROM d) IN (12, 1, 2) THEN 'Winter'
         WHEN EXTRACT(MONTH FROM d) IN (3, 4, 5)  THEN 'Spring'
         WHEN EXTRACT(MONTH FROM d) IN (6, 7, 8)  THEN 'Summer'
         ELSE 'Autumn' END,
    EXTRACT(MONTH FROM d) IN (6, 7, 8, 9, 12, 1, 2),
    EXTRACT(MONTH FROM d) IN (3, 4, 5, 9, 10, 11)
FROM generate_series(DATE '2024-01-01', DATE '2027-12-31', INTERVAL '1 day') AS g(d);

INSERT INTO dim_time_of_day
SELECT h,
       LPAD(h::TEXT, 2, '0') || ':00',
       CASE WHEN h < 6 THEN 'Night' WHEN h < 12 THEN 'Morning' WHEN h < 18 THEN 'Afternoon' ELSE 'Evening' END,
       h BETWEEN 7 AND 22
FROM generate_series(0, 23) AS g(h);

INSERT INTO dim_unit VALUES
    (0, 'UNKNOWN', 'Unknown unit', 'UNK', 'Unknown plant', 'UNKNOWN', 'Unknown', 0);

INSERT INTO dim_asset (asset_key, asset_id, asset_name, asset_type_code, asset_type_name, asset_class,
                       unit_key, unit_id, plant_id, plant_name, criticality)
VALUES (0, 'UNKNOWN', 'Unknown asset', 'UNK', 'Unknown', 'Unknown', 0, 'UNKNOWN', 'UNK', 'Unknown plant', 'C');

INSERT INTO dim_maintenance_type VALUES
    (0, 'UNKNOWN',         'Unknown',                     'Unknown',    FALSE, FALSE),
    (1, 'FORCED_OUTAGE',   'Forced outage (corrective)',  'Reactive',   FALSE, TRUE),
    (2, 'PLANNED_OUTAGE',  'Planned major outage',        'Planned',    TRUE,  FALSE),
    (3, 'PREVENTIVE',      'Routine preventive maintenance','Preventive', TRUE,  FALSE),
    (4, 'CONDITION_BASED', 'Condition-based / predictive repair','Predictive', TRUE, FALSE);

INSERT INTO dim_failure_mode VALUES
    (0, 'N/A', 'Not applicable (no failure)', 'ALL', 'N/A', NULL, NULL);

INSERT INTO dim_reliability_test VALUES
    (1, 'POWER_QUALITY', 'Power quality at point of interconnection', 'IEEE 519 / ANSI C84.1',     'Daily'),
    (2, 'OIL_DGA',       'Transformer oil dissolved gas analysis',   'IEEE C57.104 / ASTM D877', 'Monthly + triggered'),
    (3, 'INSULATION',    'Insulation resistance & polarization index','IEEE 43',                  'Quarterly + triggered');
