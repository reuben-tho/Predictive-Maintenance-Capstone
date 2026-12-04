/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Phase 4: load the ML outputs into dw.fact_asset_risk_daily

   Run from the REPOSITORY ROOT after
       python src/model_failure_prediction.py
       python src/model_maintenance_scheduler.py
       psql -d powerplant_pdm -f sql/etl/04_load_asset_health.sql
   then
       psql -d powerplant_pdm -f sql/etl/05_load_ml_outputs.sql

   Model 1 (failure-v1) fills failure_probability_7d, risk_band and fleet_risk_rank
   for every scored asset-day. Model 2 (sched-v1) fills recommended_action,
   recommended_start_date and expected_cost_avoided_usd for the hold-out year,
   where it was back-tested day by day. recommended_action stays NULL on days the
   asset was not considered (outside the back-test year, in outage, or in the
   30-day hold after a recommended repair).
   Also loads dw.ml_policy_backtest (back-test cost by policy) and creates two
   reporting views used by Power BI:
       dw.vw_next_to_fail        fleet ranking on the latest scored day
       dw.vw_maintenance_plan    open recommendations (anything other than RUN)
   Re-runnable.
   ============================================================================= */
\set ON_ERROR_STOP on

DROP TABLE IF EXISTS stg.failure_predictions_daily;
CREATE TABLE stg.failure_predictions_daily (
    asset_id TEXT, date DATE, unit_id TEXT, asset_type TEXT, split TEXT, prediction_type TEXT,
    failure_prob_7d NUMERIC, risk_band TEXT, fleet_risk_rank NUMERIC, health_score NUMERIC, health_band TEXT,
    health_main_driver TEXT, hs_thermal NUMERIC, hs_vibration NUMERIC, hs_trend NUMERIC, hs_electrical NUMERIC,
    hs_process NUMERIC, vib_p95_7d NUMERIC, bearing_dev_7d NUMERIC, winding_dev_7d NUMERIC, top_oil_dev_7d NUMERIC,
    fail_in_7d NUMERIC, days_to_next_failure NUMERIC
);
\copy stg.failure_predictions_daily FROM 'data/models/failure_predictions_daily.csv' WITH (FORMAT csv, HEADER true)

DROP TABLE IF EXISTS stg.maintenance_recommendations_daily;
CREATE TABLE stg.maintenance_recommendations_daily (
    date DATE, asset_id TEXT, unit_id TEXT, plant_id TEXT, asset_type TEXT, failure_prob_7d NUMERIC,
    health_score NUMERIC, recommended_action TEXT, recommended_start_date DATE, note TEXT,
    e_run NUMERIC, e_inspect NUMERIC, e_intervene NUMERIC, expected_saving_usd NUMERIC
);
\copy stg.maintenance_recommendations_daily FROM 'data/models/maintenance_recommendations_daily.csv' WITH (FORMAT csv, HEADER true)

-- Model 2 back-test: one row per policy (small reference table for the dashboard)
DROP TABLE IF EXISTS dw.ml_policy_backtest;
CREATE TABLE dw.ml_policy_backtest (
    policy VARCHAR(30) PRIMARY KEY, forced_outages INTEGER, averted INTEGER, interventions INTEGER,
    interventions_unneeded INTEGER, inspections INTEGER, forced_cost_remaining_usd NUMERIC(14,0),
    intervention_cost_usd NUMERIC(14,0), inspection_cost_usd NUMERIC(14,0), total_cost_usd NUMERIC(14,0)
);
\copy dw.ml_policy_backtest FROM 'data/models/scheduler_backtest_policy.csv' WITH (FORMAT csv, HEADER true)

BEGIN;
-- Model 1: probability, band and rank (rows already exist from the Phase 3 load)
UPDATE dw.fact_asset_risk_daily f
SET failure_probability_7d = ROUND(p.failure_prob_7d, 4),
    risk_band              = p.risk_band,
    fleet_risk_rank        = p.fleet_risk_rank::SMALLINT,
    model_version          = 'failure-v1'
FROM stg.failure_predictions_daily p
JOIN dw.dim_asset a ON a.asset_id = p.asset_id AND a.is_current
WHERE f.asset_key = a.asset_key
  AND f.date_key  = TO_CHAR(p.date, 'YYYYMMDD')::INT;   -- unscored days get band 'Not scored'

-- Model 2: recommendation and the expected saving versus running on
UPDATE dw.fact_asset_risk_daily f
SET recommended_action        = r.recommended_action,
    recommended_start_date    = r.recommended_start_date,
    expected_cost_avoided_usd = ROUND(r.expected_saving_usd, 2),
    model_version             = 'failure-v1+sched-v1'
FROM stg.maintenance_recommendations_daily r
JOIN dw.dim_asset a ON a.asset_id = r.asset_id AND a.is_current
WHERE f.asset_key = a.asset_key
  AND f.date_key  = TO_CHAR(r.date, 'YYYYMMDD')::INT;
COMMIT;

-- Which assets are most likely to fail next? (latest scored day)
CREATE OR REPLACE VIEW dw.vw_next_to_fail AS
SELECT f.fleet_risk_rank, a.asset_id, a.asset_type_code, u.unit_id, d.full_date AS as_of_date,
       f.failure_probability_7d, f.risk_band, f.health_score, f.health_main_driver,
       f.recommended_action, f.recommended_start_date, f.expected_cost_avoided_usd
FROM dw.fact_asset_risk_daily f
JOIN dw.dim_asset a USING (asset_key)
JOIN dw.dim_unit  u ON u.unit_key = f.unit_key
JOIN dw.dim_date  d ON d.date_key = f.date_key
WHERE f.date_key = (SELECT MAX(date_key) FROM dw.fact_asset_risk_daily WHERE failure_probability_7d IS NOT NULL)
  AND f.failure_probability_7d IS NOT NULL;

-- Every day an action other than RUN was recommended (the planner's work list over time)
CREATE OR REPLACE VIEW dw.vw_maintenance_plan AS
SELECT d.full_date AS decision_date, a.asset_id, a.asset_type_code, u.unit_id,
       f.recommended_action, f.recommended_start_date, f.failure_probability_7d, f.risk_band,
       f.expected_cost_avoided_usd
FROM dw.fact_asset_risk_daily f
JOIN dw.dim_asset a USING (asset_key)
JOIN dw.dim_unit  u ON u.unit_key = f.unit_key
JOIN dw.dim_date  d ON d.date_key = f.date_key
WHERE f.recommended_action IS NOT NULL AND f.recommended_action <> 'RUN';

SELECT model_version, COUNT(*) AS rows,
       COUNT(failure_probability_7d) AS with_probability,
       COUNT(recommended_action)     AS with_recommendation
FROM dw.fact_asset_risk_daily
GROUP BY model_version
ORDER BY model_version;

SELECT * FROM dw.vw_next_to_fail ORDER BY fleet_risk_rank LIMIT 5;
