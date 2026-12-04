# 6. Star Schema Design

**DDL:** [`sql/ddl/01_create_star_schema.sql`](../sql/ddl/01_create_star_schema.sql) (PostgreSQL 14+, schema `dw`). The script was tested on PostgreSQL 16, including a full load of the generated data with every constraint enabled.

## 6.1 Design summary

- **Kimball star schema** with 7 conformed dimensions and 5 fact tables, one per business process.
- **`dim_unit` is the conformed plant/unit slicer.** Every fact carries `unit_key`, so one Power BI slicer filters sensors, work orders, production, tests and risk together. Asset-level facts also carry `asset_key`.
- **Surrogate keys** on all dimensions. Key `0` is the "Unknown / Not applicable" member (for example, preventive work orders point at `failure_mode_key = 0`).
- **`dim_asset` is SCD Type 2 ready** (`effective_from`, `effective_to`, `is_current`) so a component swap or re-rating can be tracked without rewriting history.
- **Data lineage on every fact.** `dq_issue_code` records which cleaning rules touched a row (for example `UOM_F_TO_C`, `RECONSTRUCTED_FROM_SCADA`), so Power BI can filter or flag repaired data.
- **Degenerate dimensions** (`work_order_id`, `report_id`, `outage_id`) stay on the facts for drill-through.
- **`fact_asset_risk_daily`** is the ML output table (Phases 3-4) and directly answers *"Which power plant assets are most likely to fail next?"*

| Fact table | Grain | Source | Main measures | Approx. rows |
|---|---|---|---|---|
| `fact_sensor_reading_hourly` | asset x hour | SCADA / IoT | load MW, RPM, bearing temp, shaft vibration, winding temp, top-oil temp, pressure, ambient | 473k |
| `fact_maintenance_work_order` | one work order | CMMS | duration, labor / parts / total cost, MWh lost, dispatch penalty | 308 |
| `fact_production_daily` | unit x day | Production | MWh, service / available / outage / derated hours, starts, load cycles | 5.1k |
| `fact_reliability_test` | one test report | Quality lab | THD, voltage deviation, DGA gases, oil dielectric, insulation IR / PI, result, defect flag | 4.0k |
| `fact_asset_risk_daily` | asset x day | ML models | health score, 7-day failure probability, risk band, fleet rank, recommended action | 19.7k |

## 6.2 Entity relationship diagram

```mermaid
erDiagram
    dim_date ||--o{ fact_sensor_reading_hourly : "date_key"
    dim_time_of_day ||--o{ fact_sensor_reading_hourly : "hour_key"
    dim_asset ||--o{ fact_sensor_reading_hourly : "asset_key"
    dim_unit ||--o{ fact_sensor_reading_hourly : "unit_key"

    dim_asset ||--o{ fact_maintenance_work_order : "asset_key"
    dim_unit ||--o{ fact_maintenance_work_order : "unit_key"
    dim_maintenance_type ||--o{ fact_maintenance_work_order : "maintenance_type_key"
    dim_failure_mode ||--o{ fact_maintenance_work_order : "failure_mode_key"
    dim_date ||--o{ fact_maintenance_work_order : "start_date_key"

    dim_unit ||--o{ fact_production_daily : "unit_key"
    dim_date ||--o{ fact_production_daily : "date_key"

    dim_asset ||--o{ fact_reliability_test : "asset_key"
    dim_unit ||--o{ fact_reliability_test : "unit_key"
    dim_reliability_test ||--o{ fact_reliability_test : "test_type_key"
    dim_date ||--o{ fact_reliability_test : "date_key"

    dim_asset ||--o{ fact_asset_risk_daily : "asset_key"
    dim_unit ||--o{ fact_asset_risk_daily : "unit_key"
    dim_date ||--o{ fact_asset_risk_daily : "date_key"

    dim_unit ||--o{ dim_asset : "unit_key"

    dim_date {
        int date_key PK "YYYYMMDD"
        date full_date
        smallint day_of_week_iso
        boolean is_weekend
        smallint month_num
        char year_month
        smallint quarter_num
        smallint year_num
        varchar season
        boolean is_peak_demand_season
        boolean is_outage_season
    }
    dim_time_of_day {
        smallint hour_key PK "0-23"
        char hour_label
        varchar day_period
        boolean is_on_peak
    }
    dim_unit {
        smallint unit_key PK
        varchar unit_id UK
        varchar unit_name
        varchar plant_id
        varchar plant_name
        varchar dispatch_profile
        numeric net_capacity_mw
    }
    dim_asset {
        smallint asset_key PK
        varchar asset_id "natural key"
        varchar asset_name
        varchar asset_type_code "GT ST GEN GSU BFP"
        varchar asset_class "Rotating or Static"
        smallint unit_key FK
        varchar manufacturer
        numeric nameplate_rating
        int rated_speed_rpm
        date commission_date
        char criticality
        numeric vib_zone_ab_mm_s
        numeric vib_zone_bc_mm_s
        numeric vib_zone_cd_mm_s
        date effective_from "SCD2"
        date effective_to "SCD2"
        boolean is_current "SCD2"
    }
    dim_maintenance_type {
        smallint maintenance_type_key PK
        varchar wo_type_code UK
        varchar maintenance_strategy
        boolean is_planned
        boolean is_unscheduled_outage
    }
    dim_failure_mode {
        smallint failure_mode_key PK
        varchar failure_mode_code UK
        varchar failure_mode_desc
        varchar asset_type_code
        varchar component
        varchar leading_signals
    }
    dim_reliability_test {
        smallint test_type_key PK
        varchar test_type_code UK
        varchar test_type_name
        varchar reference_standard
        varchar scheduled_frequency
    }
    fact_sensor_reading_hourly {
        bigint sensor_reading_key PK
        smallint asset_key FK
        smallint unit_key FK
        int date_key FK
        smallint hour_key FK
        timestamp reading_ts
        varchar operating_state
        numeric load_mw
        numeric rpm
        numeric bearing_temp_c
        numeric shaft_vibration_mm_s
        numeric winding_temp_c
        numeric top_oil_temp_c
        numeric process_pressure_bar
        numeric ambient_temp_c
        char vibration_iso_zone
        varchar dq_issue_code
        boolean is_imputed
    }
    fact_maintenance_work_order {
        int work_order_key PK
        varchar work_order_id UK "degenerate"
        smallint asset_key FK
        smallint unit_key FK
        smallint maintenance_type_key FK
        smallint failure_mode_key FK
        int reported_date_key FK
        int start_date_key FK
        int end_date_key FK
        varchar outage_id "degenerate"
        char priority
        numeric repair_duration_hrs
        numeric labor_cost_usd
        numeric parts_cost_usd
        numeric total_cost_usd
        numeric mwh_lost
        numeric dispatch_penalty_usd
        boolean is_forced_outage
        varchar dq_issue_code
    }
    fact_production_daily {
        smallint unit_key PK,FK
        int date_key PK,FK
        numeric net_capacity_mw
        numeric mwh_generated
        smallint service_hours
        smallint available_hours
        smallint reserve_shutdown_hours
        smallint planned_outage_hours
        smallint forced_outage_hours
        smallint derated_hours
        smallint unit_starts
        smallint load_cycles
        varchar dq_issue_code
    }
    fact_reliability_test {
        int reliability_test_key PK
        varchar report_id UK "degenerate"
        smallint asset_key FK
        smallint unit_key FK
        int date_key FK
        smallint test_type_key FK
        numeric thd_pct
        numeric voltage_deviation_pct
        numeric tdcg_ppm
        numeric acetylene_ppm
        numeric oil_dielectric_kv
        numeric insulation_resistance_mohm
        numeric polarization_index
        varchar test_result
        boolean is_defect
        varchar dq_issue_code
    }
    fact_asset_risk_daily {
        smallint asset_key PK,FK
        int date_key PK,FK
        smallint unit_key FK
        numeric bearing_temp_dev_c
        numeric top_oil_temp_dev_c
        numeric vibration_p95_mm_s
        char vibration_iso_zone
        numeric health_score "0-100"
        varchar health_main_driver
        numeric failure_probability_7d
        varchar risk_band
        smallint fleet_risk_rank
        varchar recommended_action
        date recommended_start_date
    }
```

> `fact_maintenance_work_order` also links to `dim_date` through `reported_date_key` and `end_date_key`. In Power BI these are inactive relationships, activated per measure with `USERELATIONSHIP`.

## 6.3 Dimension notes

| Dimension | Rows | Notes |
|---|---|---|
| `dim_date` | 1,461 (2024-2027) | Seeded by the DDL with `generate_series`. Adds season, peak-demand season and outage-season flags for dispatch-aware scheduling. |
| `dim_time_of_day` | 24 | Seeded by the DDL. On-peak block 07:00-22:59. |
| `dim_unit` | 7 + unknown | Plant attributes are denormalized here (star, not snowflake) to keep Power BI relationships one hop. |
| `dim_asset` | 27 + unknown | Carries ISO 10816-3 vibration zone boundaries per asset class so zone classification is data-driven, not hard-coded. |
| `dim_maintenance_type` | 4 + unknown | Seeded by the DDL. Maps raw work-order labels (`FO`, `Forced Outage`, `PM`, `CBM` ...) to one code in Phase 2. |
| `dim_failure_mode` | 15 + N/A | Loaded from `failure_mode_catalog.csv`; `leading_signals` documents which sensors are expected to move. |
| `dim_reliability_test` | 3 | Seeded by the DDL with the governing standard (IEEE 519, IEEE C57.104, IEEE 43). |

## 6.4 Why a star and not a snowflake

The only natural hierarchy (plant > unit > asset) is shallow and small, so it is flattened into `dim_unit` and `dim_asset`. This keeps every fact one relationship away from every slicer, which is what Power BI's VertiPaq engine and DAX time intelligence work best with. `dim_asset` also references `dim_unit`. In Power BI that relationship is left out of the model (facts already hold `unit_key`) to avoid ambiguous filter paths.
