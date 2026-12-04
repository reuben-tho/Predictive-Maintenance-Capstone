/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Deliverable 7b: condition monitoring and rule-based Asset Health Score

   Objects
     mv_thermal_baseline        per asset x load band: normal temperature rise over
                                ambient and normal process pressure (medians)
     mv_asset_daily_condition   asset x day: running hours, load-adjusted thermal
                                deviations, vibration p95 + ISO 10816 zone, pressure deviation
     vw_asset_health_score_daily  7-day rolling condition -> Health Score 0-100 + band
     (queries at the end)       "Which assets are most likely to fail next?" ranking

   Method
     Load-adjusted thermal deviation = (temperature - ambient) - median rise for the
     same asset in the same 10% load band. This removes the normal effect of load
     and weather, so a bearing running 8 C hotter than it usually does at 80% load
     stands out even on a cold day at part load.

     Health Score (0-100) = 100 - penalties, using 7-day rolling averages:
       thermal   up to 35 pts  2.5 pts per C of the worst thermal deviation above 2 C
       vibration up to 35 pts  ISO zone of 7-day mean daily p95: A/B 0 (acceptable for
                               long-term operation per ISO 10816-3), C 20, D 35
       pressure  up to 15 pts  1.5 pts per % below the normal pressure beyond 2 %
       lab tests up to 15 pts  latest test in 30 days: FAIL 15, WARN 8
     Bands: >= 80 Good, 60-79 Watch, 40-59 Alert, < 40 Critical.
     The first 3 running hours after every start are excluded: temperatures and
     steam pressure are still settling after a start and would look like faults.
     This is the transparent, rule-based baseline. Phase 3 refines the score and
     Phase 4 adds an ML failure probability; both write to fact_asset_risk_daily.

   Refresh after each load:
     REFRESH MATERIALIZED VIEW dw.mv_thermal_baseline;
     REFRESH MATERIALIZED VIEW dw.mv_asset_daily_condition;
   ============================================================================= */
SET search_path TO dw;

DROP VIEW IF EXISTS vw_asset_health_score_daily CASCADE;
DROP MATERIALIZED VIEW IF EXISTS mv_asset_daily_condition CASCADE;
DROP MATERIALIZED VIEW IF EXISTS mv_thermal_baseline CASCADE;

-- -----------------------------------------------------------------------------
-- Stable running hours: RUNNING with load, at least 3 h after the last start
-- -----------------------------------------------------------------------------
DROP VIEW IF EXISTS vw_sensor_stable_running;
CREATE VIEW vw_sensor_stable_running AS
WITH runs AS (
    SELECT s.*,
           SUM(CASE WHEN s.operating_state = 'RUNNING' THEN 0 ELSE 1 END)
               OVER (PARTITION BY s.asset_key ORDER BY s.reading_ts) AS run_id
    FROM fact_sensor_reading_hourly s
),
numbered AS (
    SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.asset_key, r.run_id ORDER BY r.reading_ts) - 1 AS hours_since_start
    FROM runs r
)
SELECT * FROM numbered
WHERE operating_state = 'RUNNING' AND load_mw > 0 AND hours_since_start > 3;

-- -----------------------------------------------------------------------------
-- Normal behaviour per asset and load band (stable running hours only)
-- -----------------------------------------------------------------------------
CREATE MATERIALIZED VIEW mv_thermal_baseline AS
WITH ref AS (   -- 99th percentile load = "full load" for this asset (works for MW and pump motor MW)
    SELECT asset_key, PERCENTILE_CONT(0.99) WITHIN GROUP (ORDER BY load_mw) AS full_load_mw
    FROM vw_sensor_stable_running
    GROUP BY asset_key
),
banded AS (
    SELECT s.asset_key,
           LEAST(10, GREATEST(1, CEIL(10 * s.load_mw / r.full_load_mw)))::SMALLINT AS load_band,
           s.bearing_temp_c - s.ambient_temp_c AS bearing_rise,
           s.winding_temp_c - s.ambient_temp_c AS winding_rise,
           s.top_oil_temp_c - s.ambient_temp_c AS top_oil_rise,
           s.process_pressure_bar
    FROM vw_sensor_stable_running s
    JOIN ref r USING (asset_key)
)
SELECT b.asset_key, b.load_band, r.full_load_mw,
       COUNT(*)                                                        AS hours,
       PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY b.bearing_rise)      AS bearing_rise_med,
       PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY b.winding_rise)      AS winding_rise_med,
       PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY b.top_oil_rise)      AS top_oil_rise_med,
       PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY b.process_pressure_bar) AS pressure_med
FROM banded b
JOIN ref r USING (asset_key)
GROUP BY b.asset_key, b.load_band, r.full_load_mw;

CREATE UNIQUE INDEX ux_thermal_baseline ON mv_thermal_baseline (asset_key, load_band);

-- -----------------------------------------------------------------------------
-- Asset x day condition features
-- -----------------------------------------------------------------------------
CREATE MATERIALIZED VIEW mv_asset_daily_condition AS
WITH hourly AS (
    SELECT s.asset_key, s.unit_key, s.date_key, s.load_mw, s.shaft_vibration_mm_s,
           (s.bearing_temp_c - s.ambient_temp_c) - b.bearing_rise_med AS bearing_dev,
           (s.winding_temp_c - s.ambient_temp_c) - b.winding_rise_med AS winding_dev,
           (s.top_oil_temp_c - s.ambient_temp_c) - b.top_oil_rise_med AS top_oil_dev,
           100.0 * (s.process_pressure_bar - b.pressure_med) / NULLIF(b.pressure_med, 0) AS pressure_dev_pct
    FROM vw_sensor_stable_running s
    JOIN mv_thermal_baseline b
      ON b.asset_key = s.asset_key
     AND b.load_band = LEAST(10, GREATEST(1, CEIL(10 * s.load_mw / b.full_load_mw)))
),
daily AS (
    SELECT asset_key, unit_key, date_key,
           COUNT(*)                                     AS running_hours,
           AVG(load_mw)                                 AS avg_load_mw,
           AVG(bearing_dev)                             AS bearing_temp_dev_c,
           AVG(winding_dev)                             AS winding_temp_dev_c,
           AVG(top_oil_dev)                             AS top_oil_temp_dev_c,
           MAX(top_oil_dev)                             AS top_oil_temp_dev_max_c,
           MAX(winding_dev)                             AS winding_temp_dev_max_c,
           AVG(shaft_vibration_mm_s)                    AS vibration_avg_mm_s,
           PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY shaft_vibration_mm_s) AS vibration_p95_mm_s,
           AVG(pressure_dev_pct)                        AS pressure_dev_pct
    FROM hourly
    GROUP BY asset_key, unit_key, date_key
)
SELECT d.*,
       CASE WHEN d.vibration_p95_mm_s IS NULL THEN NULL
            WHEN d.vibration_p95_mm_s <= a.vib_zone_ab_mm_s THEN 'A'
            WHEN d.vibration_p95_mm_s <= a.vib_zone_bc_mm_s THEN 'B'
            WHEN d.vibration_p95_mm_s <= a.vib_zone_cd_mm_s THEN 'C'
            ELSE 'D' END AS vibration_iso_zone
FROM daily d
JOIN dim_asset a USING (asset_key);

CREATE UNIQUE INDEX ux_daily_condition ON mv_asset_daily_condition (asset_key, date_key);

-- -----------------------------------------------------------------------------
-- Health score: one row per asset per calendar day (non-running days carry the
-- 7-day rolling condition; NULL score = no operation in the last 7 days)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_asset_health_score_daily AS
WITH grid AS (
    SELECT a.asset_key, a.unit_key, a.asset_id, a.asset_type_code, a.vib_zone_ab_mm_s, a.vib_zone_bc_mm_s,
           a.vib_zone_cd_mm_s, d.date_key, d.full_date
    FROM dim_asset a
    CROSS JOIN dim_date d
    WHERE a.asset_key > 0
      AND d.date_key BETWEEN (SELECT MIN(date_key) FROM fact_production_daily)
                         AND (SELECT MAX(date_key) FROM fact_production_daily)
),
rolling AS (
    SELECT g.*, c.running_hours, c.avg_load_mw, c.vibration_iso_zone AS vibration_iso_zone_day,
           c.bearing_temp_dev_c, c.winding_temp_dev_c, c.top_oil_temp_dev_c, c.vibration_p95_mm_s,
           AVG(c.bearing_temp_dev_c)  OVER w7 AS bearing_dev_7d,
           AVG(c.winding_temp_dev_c)  OVER w7 AS winding_dev_7d,
           AVG(c.top_oil_temp_dev_c)  OVER w7 AS top_oil_dev_7d,
           AVG(c.vibration_p95_mm_s)  OVER w7 AS vibration_p95_7d,
           AVG(c.pressure_dev_pct)    OVER w7 AS pressure_dev_7d,
           SUM(c.running_hours)       OVER w7 AS running_hours_7d
    FROM grid g
    LEFT JOIN mv_asset_daily_condition c USING (asset_key, date_key)
    WINDOW w7 AS (PARTITION BY g.asset_key ORDER BY g.full_date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)
),
with_tests AS (
    SELECT r.*,
           (SELECT t.test_result
              FROM fact_reliability_test t
              JOIN dim_date td ON td.date_key = t.date_key
             WHERE t.asset_key = r.asset_key
               AND td.full_date BETWEEN r.full_date - 30 AND r.full_date
               AND t.test_type_key IN (2, 3)          -- oil DGA and insulation are asset-specific
             ORDER BY td.full_date DESC, t.is_defect DESC
             LIMIT 1) AS latest_lab_result
    FROM rolling r
),
scored AS (
    SELECT w.*,
           GREATEST(w.bearing_dev_7d, w.winding_dev_7d, w.top_oil_dev_7d)                 AS worst_thermal_dev_7d,
           CASE WHEN w.vibration_p95_7d IS NULL THEN NULL
                WHEN w.vibration_p95_7d <= w.vib_zone_ab_mm_s THEN 'A'
                WHEN w.vibration_p95_7d <= w.vib_zone_bc_mm_s THEN 'B'
                WHEN w.vibration_p95_7d <= w.vib_zone_cd_mm_s THEN 'C'
                ELSE 'D' END                                                               AS vibration_zone_7d
    FROM with_tests w
),
penalties AS (
    SELECT s.*,
           LEAST(35, GREATEST(0, COALESCE(s.worst_thermal_dev_7d, 0) - 2) * 2.5)            AS thermal_penalty,
           CASE s.vibration_zone_7d WHEN 'C' THEN 20 WHEN 'D' THEN 35 ELSE 0 END AS vibration_penalty,
           LEAST(15, GREATEST(0, -COALESCE(s.pressure_dev_7d, 0) - 2) * 1.5)                AS pressure_penalty,
           CASE s.latest_lab_result WHEN 'FAIL' THEN 15 WHEN 'WARN' THEN 8 ELSE 0 END       AS lab_penalty
    FROM scored s
)
SELECT p.asset_key, p.unit_key, p.date_key, p.full_date, p.asset_id, p.asset_type_code,
       p.running_hours, ROUND(p.avg_load_mw::NUMERIC, 2) AS avg_load_mw,
       ROUND(p.bearing_dev_7d::NUMERIC, 2)   AS bearing_temp_dev_7d_c,
       ROUND(p.winding_dev_7d::NUMERIC, 2)   AS winding_temp_dev_7d_c,
       ROUND(p.top_oil_dev_7d::NUMERIC, 2)   AS top_oil_temp_dev_7d_c,
       ROUND(p.vibration_p95_7d::NUMERIC, 2) AS vibration_p95_7d_mm_s,
       p.vibration_zone_7d,
       ROUND(p.pressure_dev_7d::NUMERIC, 2)  AS pressure_dev_7d_pct,
       p.latest_lab_result,
       ROUND(p.thermal_penalty::NUMERIC, 1)  AS thermal_penalty,
       p.vibration_penalty,
       ROUND(p.pressure_penalty::NUMERIC, 1) AS pressure_penalty,
       p.lab_penalty,
       CASE WHEN p.running_hours_7d IS NULL THEN NULL
            ELSE ROUND(GREATEST(0, 100 - p.thermal_penalty - p.vibration_penalty
                                       - p.pressure_penalty - p.lab_penalty)::NUMERIC, 1) END AS health_score,
       CASE WHEN p.running_hours_7d IS NULL THEN 'No recent run'
            WHEN 100 - p.thermal_penalty - p.vibration_penalty - p.pressure_penalty - p.lab_penalty >= 80 THEN 'Good'
            WHEN 100 - p.thermal_penalty - p.vibration_penalty - p.pressure_penalty - p.lab_penalty >= 60 THEN 'Watch'
            WHEN 100 - p.thermal_penalty - p.vibration_penalty - p.pressure_penalty - p.lab_penalty >= 40 THEN 'Alert'
            ELSE 'Critical' END AS health_band
FROM penalties p;

-- The fleet risk ranking that answers "which assets fail next?" is query Q1 in
-- sql/analytics/12_failure_analysis.sql.
