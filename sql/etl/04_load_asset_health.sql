/* =============================================================================
   Smart Power Plant Predictive Maintenance Platform
   Phase 3: load the Asset Health Score into dw.fact_asset_risk_daily

   Run from the REPOSITORY ROOT after `python src/features.py`:
       psql -d powerplant_pdm -f sql/etl/04_load_asset_health.sql

   Loads condition features and the composite health score (model_version
   'health-v1'). failure_probability_7d, recommended_action and
   expected_cost_avoided_usd stay NULL until 05_load_ml_outputs.sql fills them.
   Re-runnable: empties and reloads the fact (re-run 05_load_ml_outputs.sql
   afterwards to add the Phase 4 model outputs again).
   ============================================================================= */
\set ON_ERROR_STOP on

DROP TABLE IF EXISTS stg.asset_health_daily;
CREATE TABLE stg.asset_health_daily (
    asset_id TEXT, date DATE, running_hours INTEGER, avg_load_mw NUMERIC,
    bearing_dev NUMERIC, winding_dev NUMERIC, top_oil_dev NUMERIC, vib_p95 NUMERIC,
    health_score NUMERIC, health_main_driver TEXT, vibration_iso_zone TEXT, risk_band TEXT,
    fleet_risk_rank INTEGER
);
\copy stg.asset_health_daily FROM 'data/features/asset_health_daily.csv' WITH (FORMAT csv, HEADER true)

BEGIN;
TRUNCATE dw.fact_asset_risk_daily;

INSERT INTO dw.fact_asset_risk_daily (asset_key, unit_key, date_key, running_hours, avg_load_mw,
       bearing_temp_dev_c, winding_temp_dev_c, top_oil_temp_dev_c, vibration_p95_mm_s, vibration_iso_zone,
       health_score, health_main_driver, risk_band, fleet_risk_rank, model_version)
SELECT a.asset_key, a.unit_key, TO_CHAR(h.date, 'YYYYMMDD')::INT, h.running_hours,
       ROUND(h.avg_load_mw, 2), ROUND(h.bearing_dev, 2), ROUND(h.winding_dev, 2), ROUND(h.top_oil_dev, 2),
       ROUND(h.vib_p95, 2), h.vibration_iso_zone, ROUND(h.health_score, 2), h.health_main_driver,
       h.risk_band, h.fleet_risk_rank, 'health-v1'
FROM stg.asset_health_daily h
JOIN dw.dim_asset a ON a.asset_id = h.asset_id AND a.is_current;
COMMIT;

SELECT (SELECT COUNT(*) FROM stg.asset_health_daily) AS staged,
       (SELECT COUNT(*) FROM dw.fact_asset_risk_daily WHERE model_version = 'health-v1') AS loaded;

-- Which assets are most likely to fail next? (latest scored day, Phase 3 health score)
SELECT r.fleet_risk_rank, a.asset_id, a.asset_type_code, r.health_score, r.risk_band, r.health_main_driver
FROM dw.fact_asset_risk_daily r
JOIN dw.dim_asset a USING (asset_key)
WHERE r.date_key = (SELECT MAX(date_key) FROM dw.fact_asset_risk_daily WHERE health_score IS NOT NULL)
ORDER BY r.fleet_risk_rank
LIMIT 5;
