# 3. Data Flow Diagram

## 3.1 Context level (Level 0)

```mermaid
flowchart LR
    SCADA["SCADA / IoT historian"]
    CMMS["Maintenance system (CMMS)"]
    PROD["Production reporting"]
    LAB["Quality & reliability lab"]
    REG["Asset registry"]
    ENG["Reliability engineers<br/>& maintenance planners"]
    MGT["Plant management"]

    P0(("Smart Power Plant<br/>Predictive Maintenance<br/>Platform"))

    SCADA -->|"hourly sensor readings"| P0
    CMMS -->|"work orders, costs, outage durations"| P0
    PROD -->|"daily MWh, availability, outage hours"| P0
    LAB -->|"THD, voltage, DGA, insulation results"| P0
    REG -->|"asset hierarchy & nameplate data"| P0
    P0 -->|"risk ranking, health scores,<br/>recommended maintenance windows"| ENG
    P0 -->|"KPIs: forced outage hours,<br/>defect rate, cost per MWh"| MGT
    ENG -.->|"completed work orders<br/>(feedback loop)"| CMMS
```

## 3.2 Detailed flow (Level 1)

Numbered processes match the phases of the project. Cylinders are data stores.

```mermaid
flowchart TB
    %% ---------- External entities ----------
    E1["SCADA historian"]
    E2["CMMS"]
    E3["Production reporting"]
    E4["Reliability lab"]
    E5["Asset registry"]

    %% ---------- Stores ----------
    DS1[("D1 Raw CSVs<br/>data/raw")]
    DS2[("D2 DQ issue log<br/>+ quarantine")]
    DS3[("D3 Clean CSVs<br/>data/processed")]
    DS4[("D4 Star schema<br/>PostgreSQL dw")]
    DS5[("D5 Feature store<br/>asset x day features")]
    DS6[("D6 Trained models<br/>models/*.pkl")]
    DS7[("D7 fact_asset_risk_daily")]

    %% ---------- Processes ----------
    P1["1.0 Extract & land<br/>(generate_data.py)"]
    P2["2.0 Profile & validate<br/>schema, ranges, duplicates,<br/>completeness, consistency"]
    P3["3.0 Clean & standardize<br/>dedupe, -9999 to NULL, F to C,<br/>outlier & stuck-sensor flags,<br/>label / ID / date normalization"]
    P4["4.0 Load warehouse<br/>surrogate keys, SCD2 asset dim,<br/>referential integrity"]
    P5["5.0 Feature engineering<br/>daily aggregates, load-adjusted<br/>thermal deviation, ISO zones,<br/>rolling trends, DGA / IR deltas"]
    P6["6.0 Health score &<br/>failure prediction<br/>(Model 1)"]
    P7["7.0 Maintenance scheduling<br/>(Model 2: risk x cost x MWh lost)"]
    P8["8.0 KPI & DAX calculation<br/>(SQL views + Power BI)"]
    OUT["Power BI dashboard<br/>Reliability engineers / managers"]

    E1 -->|"sensor readings"| P1
    E2 -->|"work orders"| P1
    E3 -->|"daily unit production"| P1
    E4 -->|"test reports"| P1
    E5 -->|"asset master"| P1
    P1 --> DS1
    DS1 --> P2
    P2 -->|"issues found"| DS2
    P2 -->|"validated records"| P3
    P3 -->|"unrecoverable rows"| DS2
    P3 --> DS3
    DS3 --> P4
    P4 --> DS4
    DS4 -->|"hourly sensors + tests"| P5
    DS4 -->|"forced-outage WOs (labels)"| P5
    P5 --> DS5
    DS5 --> P6
    P6 --> DS6
    P6 -->|"health score, P(fail 7d), rank"| P7
    DS4 -->|"costs, MWh lost, outage windows,<br/>dispatch forecast"| P7
    P7 --> DS7
    DS7 --> DS4
    DS4 --> P8
    DS2 -->|"DQ metrics"| P8
    P8 --> OUT
```

## 3.3 Data flow narrative

| Step | Input | Processing | Output |
|---|---|---|---|
| 1.0 Extract & land | Simulated source systems | `generate_data.py` writes one CSV per source | `data/raw/*.csv` (D1) |
| 2.0 Profile & validate | D1 | Row counts, schema / type checks, null %, duplicate keys, range checks against physical limits, cross-source referential checks (every `asset_id` exists in the registry) | Validation results, DQ issue log (D2) |
| 3.0 Clean & standardize | D1 + rules from 2.0 | Remove exact duplicates; resolve conflicting SCADA duplicates (average); convert `-9999` to NULL; convert the Fahrenheit window to Celsius; null out impossible values; flag stuck sensors; short-gap interpolation; normalize IDs, work-order types, test results and date formats | `data/processed/*.csv` (D3), quarantined rows (D2) |
| 4.0 Load warehouse | D3 | Build dimensions with surrogate keys, map natural keys to keys, load facts with constraints | `dw` star schema (D4) |
| 5.0 Feature engineering | D4 | Daily asset aggregates; load-adjusted thermal deviation (actual minus expected temperature for that load and ambient); ISO 10816 zone; 24h / 7d rolling means, slopes and volatility; days since last maintenance; DGA and insulation trends. Label = forced outage within the next 7 days | Asset x day feature table (D5) |
| 6.0 Health score & Model 1 | D5 | Composite Asset Health Score (0-100); classifier trained on a time-based split; calibrated 7-day failure probability; fleet risk rank | Trained model (D6), scores |
| 7.0 Model 2 | Scores + cost, MWh-lost and dispatch data from D4 | Expected cost of waiting vs. cost of intervening now; choose action (monitor / inspect / schedule repair in next low-demand window / immediate repair) | `fact_asset_risk_daily` (D7, written back to D4) |
| 8.0 KPIs & dashboard | D4 incl. D7, DQ metrics | SQL views and DAX measures | Power BI dashboard |
