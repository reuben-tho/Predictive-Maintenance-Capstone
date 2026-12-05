# 10 - Power BI Dashboard: Design and DAX

**Deliverable 10** (Phase 5). This document is the build guide for the reliability dashboard. It is written for plant reliability engineers (daily use) and plant management (weekly and monthly use).

| File | Purpose |
|---|---|
| [powerbi/measures.dax](../powerbi/measures.dax) | Every calculated column and measure, ready to paste |
| [powerbi/pdm_theme.json](../powerbi/pdm_theme.json) | Report theme: colours, fonts, gridlines (View > Themes > Browse for themes) |

## 1. Audience and questions

| Page | Main user | Question it answers |
|---|---|---|
| 1. Fleet Overview | Plant manager | How reliable and costly is the fleet, and is it improving? |
| 2. Next to Fail | Reliability engineer (every morning) | **Which assets are most likely to fail next, why, and what should we do?** |
| 3. Asset Deep Dive (drill-through) | Reliability engineer | What is this asset's condition trend and history? |
| 4. Maintenance & Cost | Maintenance planner, finance | Where does the money go: reactive or planned, and by asset and failure mode? |
| 5. Model Performance | Engineering lead, data team | Can we trust the predictions, and what are they worth? |
| 6. Power Quality & Tests | Electrical engineer | Are power quality and insulation / oil tests deteriorating? |

## 2. Data model

### 2.1 Connection

Use **Get Data > PostgreSQL database**, server `localhost`, database `powerplant_pdm`, in **Import** mode. Load these objects from schema `dw` and drop the `dw ` prefix from their names in Power Query:

| Object | Rows (approx.) | Notes |
|---|---|---|
| `dim_date`, `dim_unit`, `dim_asset`, `dim_failure_mode`, `dim_maintenance_type`, `dim_reliability_test` | small | `dim_asset`: filter `is_current = true` |
| `fact_production_daily` | 5,110 | unit x day |
| `fact_maintenance_work_order` | 308 | one row per work order |
| `fact_reliability_test` | 3,979 | one row per test |
| `fact_asset_risk_daily` | 19,710 | asset x day: health score, ML probability, recommendation |
| `fact_sensor_reading_hourly` | 473,040 | Optional. Only needed for the hourly view on page 3. Keep the asset, unit, date and hour keys plus the sensor columns. |
| `ml_policy_backtest` | 3 | back-test cost by policy (no relationships) |

**Loading from the CSVs instead of PostgreSQL.** `powerbi_data.zip` holds the same tables as CSV files (named like the tables). Two columns contain empty cells, so Power Query loads them as text: `fact_asset_risk_daily[expected_cost_avoided_usd]` and `fact_asset_risk_daily[top_oil_temp_dev_c]`. In Power Query, select each one, set **Transform > Data type > Decimal number**, then **Close & Apply**. Also check that `is_forced_outage` and `is_defect` are True/False and `reported_ts` is Date/Time. With CSVs, `measures_query_view.dax` (all measures in one DEFINE block for DAX query view) and `calculated_columns.dax` (the 7 columns, ready to paste) are the quickest way in.

Refresh: run the Python pipeline and the SQL load scripts, then refresh the dataset. In production this would be a scheduled refresh through a gateway, once a day after the overnight model run.

### 2.2 Relationships (star; every relationship is single-direction, one-to-many)

```mermaid
erDiagram
    dim_date ||--o{ fact_production_daily : date_key
    dim_date ||--o{ fact_asset_risk_daily : date_key
    dim_date ||--o{ fact_reliability_test : date_key
    dim_date ||--o{ fact_maintenance_work_order : "start_date_key (active)"
    dim_date ||--o{ fact_sensor_reading_hourly : date_key
    dim_unit ||--o{ fact_production_daily : unit_key
    dim_unit ||--o{ fact_asset_risk_daily : unit_key
    dim_unit ||--o{ fact_maintenance_work_order : unit_key
    dim_unit ||--o{ fact_reliability_test : unit_key
    dim_asset ||--o{ fact_asset_risk_daily : asset_key
    dim_asset ||--o{ fact_maintenance_work_order : asset_key
    dim_asset ||--o{ fact_reliability_test : asset_key
    dim_asset ||--o{ fact_sensor_reading_hourly : asset_key
    dim_maintenance_type ||--o{ fact_maintenance_work_order : maintenance_type_key
    dim_failure_mode ||--o{ fact_maintenance_work_order : failure_mode_key
    dim_reliability_test ||--o{ fact_reliability_test : test_type_key
```

Design rules:

- **`dim_unit` and `dim_asset` both filter the facts directly.** There is no `dim_asset` to `dim_unit` relationship, which avoids ambiguous filter paths. Use `dim_unit` for plant and unit slicers on every page, and `dim_asset` for asset type and asset. Production is unit-level, so an asset-type filter does not change MWh. That is correct, because MWh belong to the unit.
- Work orders relate to the calendar through **start date**, the same rule as the SQL KPIs in Phase 2, so the numbers reconcile with `vw_kpi_unit_monthly`. `reported_date_key` and `end_date_key` stay as inactive relationships if needed.
- Mark `dim_date` as the date table (`full_date`). Sort `month_name` by `month_num`.
- Hide all key columns. Put measures in an empty `_Measures` table, using the display folders shown in `measures.dax`.

### 2.3 Calculated columns

| Table | Column | Purpose |
|---|---|---|
| `dim_date` | `Model Period` | "Training" (to Nov 2025) or "Hold-out" (Dec 2025 onward). Use it for honest model metrics. |
| `fact_asset_risk_daily` | `Is Alert` | 1 when the 7-day probability is at least 0.30 (Critical) |
| `fact_asset_risk_daily` | `Failed Within 7d` | 1 when a forced outage of the asset was reported 1-7 days later |
| `fact_asset_risk_daily` | `Health Band` | Good / Watch / Alert / Critical from the health score |
| `fact_maintenance_work_order` | `Max Prob 7d Before`, `Warned By Model`, `Warning Lead Days` | Event-level accuracy for each forced outage |

The columns use `ALL(<columns>)` and `date_key` ranges rather than whole-table filters. This avoids a circular dependency between the two fact tables.

## 3. Key measures

The full list is in `powerbi/measures.dax`. These are the ones the KPIs depend on:

```dax
Forced Outage Rate =
DIVIDE ( [Forced Outage Hours], [Service Hours] + [Forced Outage Hours] )

Maintenance Cost per MWh = DIVIDE ( [Maintenance Cost], [MWh Generated] )

Cost of Unreliability = [Forced Outage Repair Cost] + [Dispatch Penalties]

Defect Rate = DIVIDE ( [Defective Tests], [Tests] )

Latest Scored Date Key =
CALCULATE (
    MAX ( fact_asset_risk_daily[date_key] ),
    NOT ISBLANK ( fact_asset_risk_daily[failure_probability_7d] ),
    ALLSELECTED ( dim_asset )
)

Failure Probability 7d =
VAR d = [Latest Scored Date Key]
RETURN
    CALCULATE ( MAX ( fact_asset_risk_daily[failure_probability_7d] ), fact_asset_risk_daily[date_key] = d )

Risk Rank =
IF (
    NOT ISBLANK ( [Failure Probability 7d] ),
    RANKX ( ALLSELECTED ( dim_asset ), [Failure Probability 7d], , DESC, DENSE )
)

Failure Hit Rate = DIVIDE ( [Failures Warned], [Forced Outages] )

Alert Precision = DIVIDE ( [True Alert Days], [Alert Days] )

F1 Score = DIVIDE ( 2 * [Alert Precision] * [Recall (days)], [Alert Precision] + [Recall (days)] )
```

The "latest" measures are evaluated on the **last scored day inside the date slicer**. Moving the slicer's end date therefore replays the "next to fail" list as it looked on any past day, which is useful for reviewing a failure after the fact.

### 3.1 Reconciliation checks (expected values after a full load)

| Check | Filter | Expected |
|---|---|---|
| `[MWh Generated]` | none | 14,166,555 |
| `[Forced Outage Rate]` | none | 9.18% |
| `[Maintenance Cost per MWh]` | none | $5.88 |
| `[Cost of Unreliability]` | none | $112.1M |
| `[Defect Rate]` | none | 2.49% |
| `[Forced Outages]` | Model Period = Hold-out | 18 |
| `[Failure Hit Rate]` | Model Period = Hold-out | 77.8% (14 of 18) |
| `[Alert Days]` / `[Alert Precision]` | Model Period = Hold-out | 121 / 51.2% |
| `[Recall (days)]` / `[F1 Score]` | Model Period = Hold-out | 49.6% / 0.504 |
| `[ML Policy Saving %]` | none | 78.1% |

If a number differs, check that `dim_asset` is filtered to `is_current = true`, and that the work order relationship uses `start_date_key`.

## 4. Page designs

The canvas is 1280 x 720. Every page has the same header row: title, the `[Dashboard Subtitle]` measure (data date and risk counts), and slicers for **Date range**, **Plant / Unit** (`dim_unit`) and **Asset type** (`dim_asset`). Slicers sync across pages. The grid below shows the layout. Each cell is about 1/4 of the width.

Visual rules (from the project's chart guidelines):

- One measure per axis. There are **no dual-axis charts**: where two measures share a story, use two charts stacked with the same x-axis.
- Status colours (green / amber / orange / red) are **only** for risk and health bands, and always appear next to the band label or an icon (`[Risk Band Icon]`), never as colour alone.
- Asset types keep the same colour on every page, in theme order: BFP blue, GEN orange, GSU aqua, GT yellow, ST magenta.
- Legends go above the plot. Gridlines are light. Data labels are selective (the last point, or the bar ends), never on every point.

### Page 1: Fleet Overview

```
+-------------+-------------+-------------+-------------+-------------+-------------+
| Forced      | Forced      | Availability| Maint. cost | Cost of     | Defect rate |
| outage hrs  | outage rate | factor      | per MWh     | unreliab.   | (all tests) |
+-------------+-------------+-------------+-------------+-------------+-------------+
| Line: Forced Outage Rate by month (one line per plant)  | Bar: Cost of Unreliability |
|                                                          | by asset type (sorted)     |
+----------------------------------------------------------+----------------------------+
| Column: MWh Generated by month                           | Cards: Assets Critical,    |
| (same x-axis as the chart above)                         | High or Critical, Open     |
|                                                          | Actions -> link to page 2  |
+----------------------------------------------------------+----------------------------+
```

- KPI cards show the value for the selected period. A small sub-label compares it with the same period a year earlier, using a `DATEADD` variant of each measure if wanted.
- The line and column charts share the month axis, so availability problems can be read against generation without a dual axis.

### Page 2: Next to Fail (landing page for engineers)

```
+-------------+-------------+-------------+-------------+---------------------------+
| Assets      | High or     | Fleet avg   | Expected    | Text: "Data as of ..."    |
| Critical    | Critical    | health score| saving (open| (Dashboard Subtitle)      |
+-------------+-------------+-------------+-------------+---------------------------+
| TABLE: ranked fleet (sorted by Risk Rank)                                         |
| Rank | Asset | Type | Unit | Risk Band Icon | P(fail 7d) | Change vs 7d | Health    |
|      |       |      |      |                | (data bar) |              | Score     |
|      | Main Driver | Recommended Action | Recommended Start | Expected Saving        |
+-------------------------------------------+---------------------------------------+
| Scatter: Failure Probability 7d (y)       | Bar: Open actions by type             |
| vs Health Score (x), one dot per asset,   | (INTERVENE / INSPECT / DEFER) and     |
| colour = asset type, size = Expected      | plant                                 |
| Saving                                    |                                       |
+-------------------------------------------+---------------------------------------+
```

- Table conditional formatting: the **Risk Band Icon** column background uses `[Risk Band Color]`, and the probability column gets a data bar (single blue). Health Score text colour uses `[Health Band Color]`.
- **Drill-through** from any asset row to page 3. The **tooltip page** on hover shows a 30-day probability sparkline and the last 3 work orders.
- Answering the success question: the top rows of this table are the assets most likely to fail next. Each row shows the probability, the reason (Main Driver) and the recommended action with its date.

### Page 3: Asset Deep Dive (drill-through on `dim_asset[asset_id]`)

```
+--------------------------+-------------+-------------+-------------+-------------+
| Asset card: name, type,  | P(fail 7d)  | Health      | Risk band   | Recommended |
| unit, age, criticality   |             | score       | (icon+label)| action/date |
+--------------------------+-------------+-------------+-------------+-------------+
| Line: Avg Failure Probability (daily), last 180 days, with 0.30 constant line    |
+----------------------------------------------------------------------------------+
| Line: Avg Health Score (daily), same x-axis, constant lines at 40 / 60 / 80      |
+----------------------------------------+-----------------------------------------+
| Line: load-adjusted deviation (bearing | Line: vibration p95 (mm/s) with ISO     |
| / winding / top-oil, deg C)            | zone lines 2.3 / 4.5 / 7.1              |
+----------------------------------------+-----------------------------------------+
| Table: work orders (type, start, duration, cost, MWh lost, failure mode)          |
+----------------------------------------------------------------------------------+
```

- Probability and health score are **two stacked charts with the same date axis**, not a dual axis.
- The ISO 10816 zone limits come from `dim_asset[vib_zone_*]`. Add them as constant lines, or use a measure returning the limit, so each asset type uses its own group limits.

### Page 4: Maintenance & Cost

```
+-------------+-------------+-------------+-------------+-------------+-------------+
| Maintenance | Reactive    | Predictive  | MTBF        | MTTR (h)    | Cost per    |
| cost        | cost share  | cost share  | (running h) |             | failure     |
+-------------+-------------+-------------+-------------+-------------+-------------+
| 100% stacked column: Maintenance Cost by year x | Bar (Pareto): Cost of           |
| maintenance_strategy (Reactive / Planned /      | Unreliability by asset, with a  |
| Preventive / Predictive)                        | cumulative % line in a SEPARATE |
|                                                 | small chart below               |
+-------------------------------------------------+---------------------------------+
| Matrix: failure mode (rows) x Forced Outages, MTTR, Cost of Unreliability,        |
| MWh Lost (Forced); expand by component                                            |
+----------------------------------------------------------------------------------+
```

### Page 5: Model Performance (default filter: Model Period = Hold-out)

```
+-------------+-------------+-------------+-------------+-------------+-------------+
| Failure hit | Alert       | Recall      | F1 score    | Avg warning | ML policy   |
| rate        | precision   | (days)      |             | lead (days) | saving %    |
+-------------+-------------+-------------+-------------+-------------+-------------+
| Table: forced outages in period: asset, failure mode, | Bar: Policy Total Cost   |
| reported date, Max Prob 7d Before (data bar),         | by policy (Actual /      |
| Warned By Model (icon), Warning Lead Days             | Health-score / ML)       |
+-------------------------------------------------------+--------------------------+
| Column: Alert Days and True Alert Days by month (clustered, same measure family)  |
+----------------------------------------------------------------------------------+
```

- A text box states the evaluation rule: "Hold-out year only. The model never saw these dates during training." Without it, viewers tend to read the training-year numbers as accuracy.

### Page 6: Power Quality & Tests

```
+-------------+-------------+-------------+-------------+
| Defect rate | PQ defect   | Avg THD %   | Max TDCG ppm|
+-------------+-------------+-------------+-------------+
| Line: Defect Rate by month, one line per test type   |
+-------------------------------------------------------+
| Line: TDCG ppm by test date for GSUs (small multiples |
| by asset), constant line at IEEE C57.104 limit        |
+-------------------------------------------------------+
| Table: latest test per asset with result (PASS/WARN/  |
| FAIL as icon + label)                                 |
+-------------------------------------------------------+
```

## 5. Interactions and usability

- **Drill-through:** from pages 2, 4 and 5 to page 3, by asset.
- **Tooltips:** a custom tooltip page with a 30-day probability sparkline, the main driver and the last work order.
- **Bookmarks:** "Today" (the date slicer's end is the latest date) and "Review a failure" (the slicer ends on the day before a selected forced outage).
- **Accessibility:** every visual has alt text. Colour is always paired with a label or icon. Tab order goes left to right, then top to bottom. Use theme fonts at size 9 or larger.
- **Performance:** import mode, with no bidirectional relationships. Run the hourly sensor table only in DirectQuery if the file size matters.

## 6. KPI mapping to the project brief

| KPI from the brief | Dashboard measure(s) | Page |
|---|---|---|
| Forced Outage / Downtime Hours | `[Forced Outage Hours]`, `[Forced Outage Rate]`, `[MTTR (h)]` | 1, 4 |
| Failure Prediction Accuracy | `[Failure Hit Rate]`, `[Alert Precision]`, `[Recall (days)]`, `[F1 Score]`, `[Avg Warning Lead (days)]` | 5 |
| Power Quality / Defect Rate | `[Defect Rate]`, `[Power Quality Defect Rate]` | 1, 6 |
| Maintenance Cost per MWh | `[Maintenance Cost per MWh]`, `[Cost of Unreliability per MWh]` | 1, 4 |
| "Which assets will fail next?" | `[Risk Rank]`, `[Failure Probability 7d]`, `[Recommended Action]` | 2 |
