/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Deliverable 7a: KPI views (PostgreSQL, schema dw)

   Views
     vw_kpi_unit_monthly           unit x month: availability, forced outage rate,
                                   cost per MWh, defect rate (Power BI source)
     vw_kpi_fleet_summary          one row: headline KPIs for the whole period
     vw_kpi_asset_type_reliability failures, MTBF, MTTR, cost by asset type
     vw_kpi_maintenance_mix        reactive vs planned vs predictive cost by year

   KPI definitions (see docs/01_problem_statement.md):
     Forced Outage Hours         SUM(forced_outage_hours)
     Forced Outage Rate (FOR)    FO hours / (service hours + FO hours)
     Availability Factor         available hours / period hours
     Defect Rate                 tests graded WARN or FAIL / all tests
     Maintenance Cost per MWh    maintenance cost / MWh generated
   Maintenance cost is attributed to the month in which the work started.
   ============================================================================= */
SET search_path TO dw;

-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_kpi_unit_monthly AS
WITH prod AS (
    SELECT p.unit_key, d.year_month, MIN(d.full_date) AS month_start,
           SUM(p.mwh_generated)        AS mwh_generated,
           SUM(p.period_hours)         AS period_hours,
           SUM(p.service_hours)        AS service_hours,
           SUM(p.available_hours)      AS available_hours,
           SUM(p.forced_outage_hours)  AS forced_outage_hours,
           SUM(p.planned_outage_hours) AS planned_outage_hours,
           SUM(p.derated_hours)        AS derated_hours,
           SUM(p.unit_starts)          AS unit_starts,
           SUM(p.load_cycles)          AS load_cycles,
           MAX(p.net_capacity_mw)      AS net_capacity_mw
    FROM fact_production_daily p
    JOIN dim_date d USING (date_key)
    GROUP BY p.unit_key, d.year_month
),
maint AS (
    SELECT w.unit_key, d.year_month,
           SUM(w.total_cost_usd)                                       AS maintenance_cost_usd,
           SUM(w.total_cost_usd) FILTER (WHERE w.is_forced_outage)     AS forced_outage_cost_usd,
           COUNT(*)              FILTER (WHERE w.is_forced_outage)     AS forced_outages,
           SUM(w.dispatch_penalty_usd)                                 AS dispatch_penalty_usd,
           SUM(w.mwh_lost)       FILTER (WHERE w.is_forced_outage)     AS forced_mwh_lost
    FROM fact_maintenance_work_order w
    JOIN dim_date d ON d.date_key = w.start_date_key
    GROUP BY w.unit_key, d.year_month
),
tests AS (
    SELECT t.unit_key, d.year_month,
           COUNT(*)                          AS tests,
           COUNT(*) FILTER (WHERE t.is_defect) AS defective_tests
    FROM fact_reliability_test t
    JOIN dim_date d USING (date_key)
    GROUP BY t.unit_key, d.year_month
)
SELECT u.plant_id, u.plant_name, u.unit_id, u.unit_name, u.dispatch_profile,
       p.year_month, p.month_start,
       ROUND(p.mwh_generated, 1)                                                   AS mwh_generated,
       ROUND(p.mwh_generated / NULLIF(p.net_capacity_mw * p.period_hours, 0), 4)   AS capacity_factor,
       ROUND(p.available_hours::NUMERIC / p.period_hours, 4)                       AS availability_factor,
       p.forced_outage_hours, p.planned_outage_hours, p.derated_hours,
       ROUND(p.forced_outage_hours::NUMERIC
             / NULLIF(p.service_hours + p.forced_outage_hours, 0), 4)              AS forced_outage_rate,
       p.unit_starts, p.load_cycles,
       COALESCE(m.forced_outages, 0)                                               AS forced_outages,
       ROUND(COALESCE(m.maintenance_cost_usd, 0), 2)                               AS maintenance_cost_usd,
       ROUND(COALESCE(m.forced_outage_cost_usd, 0), 2)                             AS forced_outage_cost_usd,
       ROUND(COALESCE(m.dispatch_penalty_usd, 0), 2)                               AS dispatch_penalty_usd,
       ROUND(COALESCE(m.forced_mwh_lost, 0), 1)                                    AS forced_mwh_lost,
       ROUND(COALESCE(m.maintenance_cost_usd, 0) / NULLIF(p.mwh_generated, 0), 2)  AS maintenance_cost_per_mwh,
       COALESCE(t.tests, 0)                                                        AS tests,
       COALESCE(t.defective_tests, 0)                                              AS defective_tests,
       ROUND(t.defective_tests::NUMERIC / NULLIF(t.tests, 0), 4)                   AS defect_rate
FROM prod p
JOIN dim_unit u USING (unit_key)
LEFT JOIN maint m USING (unit_key, year_month)
LEFT JOIN tests t USING (unit_key, year_month);

-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_kpi_fleet_summary AS
WITH p AS (
    SELECT SUM(mwh_generated) AS mwh, SUM(period_hours) AS period_hours,
           SUM(service_hours) AS service_hours, SUM(available_hours) AS available_hours,
           SUM(forced_outage_hours) AS fo_hours, SUM(planned_outage_hours) AS po_hours
    FROM fact_production_daily
),
w AS (
    SELECT SUM(total_cost_usd) AS cost,
           SUM(total_cost_usd) FILTER (WHERE is_forced_outage) AS fo_cost,
           SUM(dispatch_penalty_usd) AS penalty,
           SUM(mwh_lost) FILTER (WHERE is_forced_outage) AS fo_mwh_lost,
           COUNT(*) FILTER (WHERE is_forced_outage) AS forced_outages
    FROM fact_maintenance_work_order
),
t AS (
    SELECT COUNT(*) AS tests, COUNT(*) FILTER (WHERE is_defect) AS defects,
           COUNT(*) FILTER (WHERE is_defect AND test_type_key = 1) AS pq_defects,
           COUNT(*) FILTER (WHERE test_type_key = 1) AS pq_tests
    FROM fact_reliability_test
)
SELECT ROUND(p.mwh, 0)                                             AS mwh_generated,
       p.fo_hours                                                  AS forced_outage_hours,
       p.po_hours                                                  AS planned_outage_hours,
       ROUND(p.fo_hours::NUMERIC / NULLIF(p.service_hours + p.fo_hours, 0), 4) AS forced_outage_rate,
       ROUND(p.available_hours::NUMERIC / p.period_hours, 4)        AS availability_factor,
       w.forced_outages,
       ROUND(w.cost, 0)                                            AS maintenance_cost_usd,
       ROUND(w.cost / NULLIF(p.mwh, 0), 2)                         AS maintenance_cost_per_mwh,
       ROUND(w.fo_cost, 0)                                         AS forced_outage_repair_cost_usd,
       ROUND(w.penalty, 0)                                         AS dispatch_penalty_usd,
       ROUND(w.fo_mwh_lost, 0)                                     AS forced_outage_mwh_lost,
       ROUND(w.fo_cost + w.penalty, 0)                             AS cost_of_unreliability_usd,
       ROUND(t.defects::NUMERIC / t.tests, 4)                      AS defect_rate_all_tests,
       ROUND(t.pq_defects::NUMERIC / t.pq_tests, 4)                AS power_quality_defect_rate
FROM p, w, t;

-- -----------------------------------------------------------------------------
-- MTBF = operating (RUNNING) hours / number of forced outages
-- MTTR = mean repair duration of forced outages
CREATE OR REPLACE VIEW vw_kpi_asset_type_reliability AS
WITH run_hours AS (
    SELECT asset_key, COUNT(*) FILTER (WHERE operating_state = 'RUNNING') AS running_hours
    FROM fact_sensor_reading_hourly
    GROUP BY asset_key
),
fo AS (
    SELECT asset_key, COUNT(*) AS failures, AVG(repair_duration_hrs) AS avg_repair_hrs,
           SUM(total_cost_usd) AS repair_cost, SUM(dispatch_penalty_usd) AS penalty, SUM(mwh_lost) AS mwh_lost
    FROM fact_maintenance_work_order
    WHERE is_forced_outage
    GROUP BY asset_key
)
SELECT a.asset_type_code, a.asset_type_name,
       COUNT(*)                                             AS assets,
       SUM(r.running_hours)                                 AS running_hours,
       COALESCE(SUM(fo.failures), 0)                        AS forced_outages,
       ROUND(SUM(r.running_hours)::NUMERIC / NULLIF(SUM(fo.failures), 0), 0) AS mtbf_running_hours,
       ROUND(SUM(fo.avg_repair_hrs * fo.failures) / NULLIF(SUM(fo.failures), 0), 1) AS mttr_hours,
       ROUND(COALESCE(SUM(fo.repair_cost), 0), 0)           AS repair_cost_usd,
       ROUND(COALESCE(SUM(fo.penalty), 0), 0)               AS dispatch_penalty_usd,
       ROUND(COALESCE(SUM(fo.mwh_lost), 0), 0)              AS mwh_lost,
       ROUND(COALESCE(SUM(fo.repair_cost + fo.penalty), 0) / NULLIF(SUM(fo.failures), 0), 0) AS cost_per_failure_usd
FROM dim_asset a
JOIN run_hours r USING (asset_key)
LEFT JOIN fo USING (asset_key)
WHERE a.asset_key > 0
GROUP BY a.asset_type_code, a.asset_type_name;

-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_kpi_maintenance_mix AS
SELECT d.year_num,
       mt.maintenance_strategy,
       mt.wo_type_name,
       COUNT(*)                                     AS work_orders,
       ROUND(SUM(w.total_cost_usd), 0)              AS cost_usd,
       ROUND(100 * SUM(w.total_cost_usd)
             / SUM(SUM(w.total_cost_usd)) OVER (PARTITION BY d.year_num), 1) AS pct_of_year_cost,
       ROUND(SUM(w.repair_duration_hrs), 0)         AS work_hours_elapsed,
       ROUND(SUM(w.mwh_lost), 0)                    AS mwh_lost
FROM fact_maintenance_work_order w
JOIN dim_maintenance_type mt USING (maintenance_type_key)
JOIN dim_date d ON d.date_key = w.start_date_key
GROUP BY d.year_num, mt.maintenance_strategy, mt.wo_type_name;
