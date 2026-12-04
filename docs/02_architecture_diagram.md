# 2. Architecture Diagram

The platform is a batch, laptop-friendly analytics stack: **Python** for generation, cleaning, feature engineering and ML; **PostgreSQL** for the governed star schema and SQL analytics; **Power BI** for the reliability dashboard. It follows a layered (medallion-style) design so every number on the dashboard can be traced back to a raw file.

```mermaid
flowchart LR
    %% ---------------- Sources ----------------
    subgraph SRC["1 - Source systems (simulated by generate_data.py)"]
        direction TB
        S1["SCADA / IoT historian<br/>hourly: bearing temp, vibration,<br/>winding & top-oil temp, RPM,<br/>pressure, load MW"]
        S2["CMMS maintenance logs<br/>work orders: forced / planned /<br/>preventive / condition-based,<br/>cost, duration, MWh lost"]
        S3["Production reporting<br/>daily per unit: MWh, availability,<br/>outage hours, starts, load cycles"]
        S4["Quality & reliability lab<br/>power quality (THD, voltage),<br/>oil DGA, insulation IR / PI"]
        S5["Asset registry &<br/>failure-mode catalog"]
    end

    %% ---------------- Landing ----------------
    subgraph RAW["2 - Raw / landing zone"]
        R1[("data/raw/*.csv<br/>immutable, as delivered")]
    end

    %% ---------------- Processing ----------------
    subgraph PROC["3 - Processing (Python: pandas)"]
        direction TB
        P1["Data quality checks<br/>nulls, duplicates, dropouts,<br/>outliers, stuck sensors,<br/>unit-of-measure, ID & label fixes"]
        P2["Cleaning & standardization<br/>data/processed/*.csv<br/>+ DQ issue log"]
        P1 --> P2
    end

    %% ---------------- Warehouse ----------------
    subgraph DW["4 - Data warehouse (PostgreSQL, schema dw)"]
        direction TB
        D1["Conformed dimensions<br/>date, time, unit, asset,<br/>maintenance type, failure mode, test type"]
        D2["Fact tables<br/>sensor hourly, work orders,<br/>production daily, reliability tests"]
        D3["SQL analytics views<br/>KPIs, health score inputs,<br/>failure aggregations"]
        D4["fact_asset_risk_daily<br/>health score, failure probability,<br/>risk rank, recommended action"]
        D1 --- D2 --> D3
    end

    %% ---------------- Analytics / ML ----------------
    subgraph ML["5 - Analytics & ML (Python: pandas, scikit-learn)"]
        direction TB
        M1["EDA & feature engineering<br/>load-adjusted thermal deviation,<br/>ISO 10816 zones, rolling stats,<br/>DGA / insulation trends"]
        M2["Asset Health Score (0-100)"]
        M3["Model 1: failure prediction<br/>7-day probability + fleet ranking"]
        M4["Model 2: maintenance scheduling<br/>risk x cost x MWh-lost optimizer"]
        M1 --> M2 --> M3 --> M4
    end

    %% ---------------- Consumption ----------------
    subgraph BI["6 - Consumption"]
        direction TB
        B1["Power BI dashboard<br/>(Import mode, DAX measures)"]
        B2["Reliability engineers,<br/>planners, plant managers"]
        B1 --> B2
    end

    S1 & S2 & S3 & S4 & S5 --> R1
    R1 --> P1
    P2 -->|"load (COPY)"| D1
    P2 -->|"load (COPY)"| D2
    D3 -->|"feature extracts"| M1
    M4 -->|"write predictions"| D4
    D2 --> B1
    D3 --> B1
    D4 --> B1

    classDef src fill:#eef4fb,stroke:#3b6ea5,color:#1b2a3a
    classDef store fill:#fff7e6,stroke:#c98a00,color:#3a2a00
    classDef proc fill:#eefaf0,stroke:#2e8b57,color:#12331f
    classDef bi fill:#f5eefa,stroke:#7a4fa3,color:#2a1a3a
    class S1,S2,S3,S4,S5 src
    class R1,D1,D2,D3,D4 store
    class P1,P2,M1,M2,M3,M4 proc
    class B1,B2 bi
```

## Layer responsibilities

| # | Layer | Technology | Responsibility | Phase |
|---|---|---|---|---|
| 1 | Source systems | `src/generate_data.py` (numpy, pandas) | Simulate SCADA, CMMS, production and lab data with realistic physics and deliberate data-quality flaws | 1 |
| 2 | Raw / landing | CSV files in `data/raw/` | Immutable copy of source extracts; never edited by hand | 1 |
| 3 | Processing | Python notebooks / scripts (pandas) | Profile, validate, clean, standardize; write `data/processed/` and a DQ issue log | 2 |
| 4 | Data warehouse | PostgreSQL 14+ (`dw` schema) | Star schema, referential integrity, KPI and health-score SQL | 1 (DDL), 2 (load + SQL) |
| 5 | Analytics & ML | Python (pandas, scikit-learn) | EDA, feature engineering, health score, failure model, scheduling model; writes `fact_asset_risk_daily` | 3-4 |
| 6 | Consumption | Power BI Desktop | Dashboards and DAX for reliability engineers and managers | 5 |

## Design decisions

- **Batch, not streaming.** Maintenance decisions are made daily; hourly SCADA data loaded in a daily batch is enough and keeps the stack simple.
- **Raw files are immutable.** Cleaning never overwrites `data/raw/`; every fix is reproducible from code and logged, which is what makes the Data Quality Report auditable.
- **PostgreSQL as the single source of truth.** Power BI imports from the `dw` schema (dimensions, facts and views) rather than from CSVs, so KPIs are defined once in SQL / DAX and not re-implemented per report.
- **ML writes back to the warehouse.** Model outputs land in `fact_asset_risk_daily`, so the dashboard answers "which assets fail next?" with the same slicers (plant, unit, asset type, date) as every other KPI.
- **Ground truth is kept apart.** `data/ground_truth/` holds the simulator's answer key (true degradation windows and the injected-flaw manifest). It is used only to grade the Data Quality Report and the ML evaluation, never as a model input.
