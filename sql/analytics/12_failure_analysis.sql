/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Deliverable 7c: failure aggregations and analytical queries

   Views
     vw_failure_events               one row per forced outage with cost, MWh lost and
                                     the condition of the asset in the 7 days before
     vw_failure_mode_summary         failures, repair time and cost by asset type x mode
     vw_prefailure_signature         average condition by days-before-failure (-30..-1)
     vw_cost_of_unreliability_pareto assets ranked by repair cost + penalties (Pareto)

   Queries (run with psql; results summarized in docs/07_sql_analytics.md)
     Q1  Which assets are most likely to fail next? (fleet risk ranking, latest day)
     Q2  Monthly forced-outage trend for the fleet
     Q3  Early-warning check of the rule-based health score (hit rate and alert load)

   Requires 10_kpi_views.sql and 11_health_score.sql.
   ============================================================================= */
SET search_path TO dw;

-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_failure_events AS
SELECT w.work_order_id, w.outage_id,
       a.asset_id, a.asset_type_code, a.asset_type_name, u.unit_id, u.plant_id,
       fm.failure_mode_code, fm.failure_mode_desc, fm.component,
       w.reported_ts                         AS failure_ts,
       w.reported_ts::DATE                   AS failure_date,
       w.end_ts                              AS returned_to_service_ts,
       w.repair_duration_hrs, w.total_cost_usd, w.dispatch_penalty_usd, w.mwh_lost,
       w.total_cost_usd + w.dispatch_penalty_usd AS cost_of_failure_usd,
       pre.min_health_score_7d,
       pre.max_thermal_dev_7d_c,
       pre.max_vibration_p95_7d_mm_s,
       pre.min_pressure_dev_7d_pct,
       pre.worst_lab_result
FROM fact_maintenance_work_order w
JOIN dim_asset a        USING (asset_key)
JOIN dim_unit u         ON u.unit_key = w.unit_key
JOIN dim_failure_mode fm USING (failure_mode_key)
LEFT JOIN LATERAL (
    SELECT MIN(h.health_score)                                         AS min_health_score_7d,
           MAX(GREATEST(h.bearing_temp_dev_7d_c, h.winding_temp_dev_7d_c, h.top_oil_temp_dev_7d_c)) AS max_thermal_dev_7d_c,
           MAX(h.vibration_p95_7d_mm_s)                                AS max_vibration_p95_7d_mm_s,
           MIN(h.pressure_dev_7d_pct)                                  AS min_pressure_dev_7d_pct,
           CASE MAX(CASE h.latest_lab_result WHEN 'FAIL' THEN 2 WHEN 'WARN' THEN 1 WHEN 'PASS' THEN 0 END)
                WHEN 2 THEN 'FAIL' WHEN 1 THEN 'WARN' WHEN 0 THEN 'PASS' END AS worst_lab_result
    FROM vw_asset_health_score_daily h
    WHERE h.asset_key = w.asset_key
      AND h.full_date BETWEEN w.reported_ts::DATE - 7 AND w.reported_ts::DATE - 1
) pre ON TRUE
WHERE w.is_forced_outage;

-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_failure_mode_summary AS
SELECT asset_type_name, failure_mode_code, failure_mode_desc, component,
       COUNT(*)                                   AS failures,
       ROUND(AVG(repair_duration_hrs), 1)         AS avg_repair_hrs,
       ROUND(SUM(total_cost_usd), 0)              AS repair_cost_usd,
       ROUND(SUM(dispatch_penalty_usd), 0)        AS dispatch_penalty_usd,
       ROUND(SUM(mwh_lost), 0)                    AS mwh_lost,
       ROUND(AVG(cost_of_failure_usd), 0)         AS avg_cost_per_failure_usd,
       ROUND(100.0 * SUM(cost_of_failure_usd) / SUM(SUM(cost_of_failure_usd)) OVER (), 1) AS pct_of_total_cost
FROM vw_failure_events
GROUP BY asset_type_name, failure_mode_code, failure_mode_desc, component;

-- -----------------------------------------------------------------------------
-- How the condition features move in the 30 days before a forced outage.
-- days_before = 1 is the day before the trip.
CREATE OR REPLACE VIEW vw_prefailure_signature AS
SELECT CASE WHEN a.asset_type_code = 'GSU' THEN 'Transformer' ELSE 'Rotating' END AS asset_group,
       (f.failure_date - d.full_date)                         AS days_before_failure,
       COUNT(DISTINCT f.work_order_id)                        AS failures_with_data,
       ROUND(AVG(c.bearing_temp_dev_c)::NUMERIC, 2)           AS avg_bearing_temp_dev_c,
       ROUND(AVG(c.winding_temp_dev_c)::NUMERIC, 2)           AS avg_winding_temp_dev_c,
       ROUND(AVG(c.top_oil_temp_dev_c)::NUMERIC, 2)           AS avg_top_oil_temp_dev_c,
       ROUND(AVG(c.top_oil_temp_dev_max_c)::NUMERIC, 2)       AS avg_daily_max_top_oil_dev_c,
       ROUND(AVG(c.vibration_p95_mm_s)::NUMERIC, 2)           AS avg_vibration_p95_mm_s,
       ROUND(AVG(c.pressure_dev_pct)::NUMERIC, 2)             AS avg_pressure_dev_pct
FROM vw_failure_events f
JOIN dim_asset a ON a.asset_id = f.asset_id
JOIN mv_asset_daily_condition c ON c.asset_key = a.asset_key
JOIN dim_date d ON d.date_key = c.date_key
WHERE d.full_date BETWEEN f.failure_date - 30 AND f.failure_date - 1
GROUP BY 1, 2;

-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_cost_of_unreliability_pareto AS
WITH by_asset AS (
    SELECT asset_id, asset_type_name, unit_id,
           COUNT(*)                     AS forced_outages,
           SUM(repair_duration_hrs)     AS outage_hours,
           SUM(cost_of_failure_usd)     AS cost_of_failure_usd,
           SUM(mwh_lost)                AS mwh_lost
    FROM vw_failure_events
    GROUP BY asset_id, asset_type_name, unit_id
)
SELECT RANK() OVER (ORDER BY cost_of_failure_usd DESC) AS cost_rank,
       asset_id, asset_type_name, unit_id, forced_outages,
       ROUND(outage_hours, 0)        AS outage_hours,
       ROUND(cost_of_failure_usd, 0) AS cost_of_failure_usd,
       ROUND(mwh_lost, 0)            AS mwh_lost,
       ROUND(100.0 * SUM(cost_of_failure_usd) OVER (ORDER BY cost_of_failure_usd DESC)
             / SUM(cost_of_failure_usd) OVER (), 1) AS cumulative_pct_of_cost
FROM by_asset;


-- =============================================================================
-- Q1. Which power plant assets are most likely to fail next?
--     Fleet risk ranking on one day, with the signal driving each score.
--     Defaults to the latest day; pick another with:
--         psql -v as_of=2026-08-25 -f sql/analytics/12_failure_analysis.sql
-- =============================================================================
\if :{?as_of}
\else
    SELECT MAX(full_date) AS as_of FROM vw_asset_health_score_daily WHERE health_score IS NOT NULL \gset
\endif
WITH latest AS (SELECT DATE :'as_of' AS d)
SELECT RANK() OVER (ORDER BY h.health_score,
                           h.vibration_p95_7d_mm_s / NULLIF(a.vib_zone_bc_mm_s, 0) DESC NULLS LAST,
                           GREATEST(h.bearing_temp_dev_7d_c, h.winding_temp_dev_7d_c, h.top_oil_temp_dev_7d_c) DESC NULLS LAST,
                           h.asset_id)                    AS fleet_risk_rank,
       h.asset_id, h.asset_type_code, h.health_score, h.health_band,
       CASE GREATEST(h.thermal_penalty, h.vibration_penalty, h.pressure_penalty, h.lab_penalty)
            WHEN 0 THEN 'none (ranked by vibration and thermal margin)'
            WHEN h.thermal_penalty   THEN 'thermal deviation'
            WHEN h.vibration_penalty THEN 'vibration zone ' || h.vibration_zone_7d
            WHEN h.pressure_penalty  THEN 'pressure loss'
            ELSE 'lab test ' || h.latest_lab_result END     AS main_driver,
       h.bearing_temp_dev_7d_c, h.winding_temp_dev_7d_c, h.top_oil_temp_dev_7d_c,
       h.vibration_p95_7d_mm_s, h.pressure_dev_7d_pct, h.latest_lab_result
FROM vw_asset_health_score_daily h
JOIN dim_asset a USING (asset_key)
CROSS JOIN latest
WHERE h.full_date = latest.d
ORDER BY fleet_risk_rank
LIMIT 10;

-- =============================================================================
-- Q2. Monthly forced-outage trend (fleet)
-- =============================================================================
SELECT d.year_month,
       COUNT(DISTINCT f.work_order_id)                       AS forced_outages,
       ROUND(SUM(f.cost_of_failure_usd) / 1e6, 2)            AS cost_of_failure_musd,
       ROUND(SUM(f.mwh_lost), 0)                             AS mwh_lost
FROM dim_date d
LEFT JOIN vw_failure_events f ON f.failure_date = d.full_date
WHERE d.full_date BETWEEN (SELECT MIN(full_date) FROM vw_asset_health_score_daily)
                      AND (SELECT MAX(full_date) FROM vw_asset_health_score_daily)
GROUP BY d.year_month
ORDER BY d.year_month;

-- =============================================================================
-- Q3. Early-warning check of the rule-based health score
--     Hit rate: share of forced outages where the score fell below the threshold
--     in the 7 days before the trip. Alert load: asset-days below the threshold
--     that were NOT followed by a forced outage within 7 days (false alarms).
--     Phase 4 must beat this baseline.
-- =============================================================================
WITH thresholds(threshold) AS (VALUES (40), (60), (80)),
fo AS (SELECT asset_id, failure_date FROM vw_failure_events),
hits AS (
    SELECT t.threshold,
           COUNT(*)                                                       AS forced_outages,
           COUNT(*) FILTER (WHERE f.min_health_score_7d < t.threshold)    AS warned
    FROM thresholds t CROSS JOIN vw_failure_events f
    GROUP BY t.threshold
),
alerts AS (
    SELECT t.threshold,
           COUNT(*) AS alert_days,
           COUNT(*) FILTER (WHERE NOT EXISTS (
                SELECT 1 FROM fo WHERE fo.asset_id = h.asset_id
                  AND fo.failure_date BETWEEN h.full_date + 1 AND h.full_date + 7)) AS false_alarm_days
    FROM thresholds t
    JOIN vw_asset_health_score_daily h ON h.health_score < t.threshold
    GROUP BY t.threshold
)
SELECT h.threshold,
       h.forced_outages, h.warned,
       ROUND(100.0 * h.warned / h.forced_outages, 1)          AS hit_rate_pct,
       a.alert_days, a.false_alarm_days,
       ROUND(100.0 * (a.alert_days - a.false_alarm_days) / NULLIF(a.alert_days, 0), 1) AS alert_precision_pct
FROM hits h JOIN alerts a USING (threshold)
ORDER BY h.threshold;
