# Smart Power Plant Predictive Maintenance Platform

End-to-end capstone project for **power generation reliability**: predict which power plant assets (gas turbines, steam turbines, generators, step-up transformers, boiler feed pumps) are most likely to fail next, and schedule maintenance around planned outage windows before forced outages happen.

**Stack:** Python (pandas, scikit-learn) · SQL (PostgreSQL) · Power BI

## Project status

| Phase | Scope | Status |
|---|---|---|
| 1 | Problem statement, architecture & data flow diagrams, star schema, synthetic data generator | Done |
| 2 | Data cleaning, Data Quality Report, Source-to-Target mapping, warehouse load, SQL analytics | Done |
| 3 | EDA, feature engineering, Asset Health Score | Done |
| 4 | ML: failure prediction + maintenance scheduling, evaluation report | Done |
| 5 | Power BI dashboard + DAX, presentation, executive summary, recommendations | Done |

## Deliverables

| # | Deliverable | Location |
|---|---|---|
| 1 | Problem Statement | [docs/01_problem_statement.md](docs/01_problem_statement.md) |
| 2 | Architecture Diagram (Mermaid) | [docs/02_architecture_diagram.md](docs/02_architecture_diagram.md) |
| 3 | Data Flow Diagram (Mermaid) | [docs/03_data_flow_diagram.md](docs/03_data_flow_diagram.md) |
| 4 | Data Quality Report | [docs/04_data_quality_report.md](docs/04_data_quality_report.md) |
| 5 | Source-to-Target Mapping | [docs/05_source_to_target_mapping.md](docs/05_source_to_target_mapping.md) |
| 6 | Star Schema (SQL DDL + Mermaid ERD) | [docs/06_star_schema.md](docs/06_star_schema.md), [sql/ddl/01_create_star_schema.sql](sql/ddl/01_create_star_schema.sql) |
| 7 | SQL Scripts (load, KPIs, Health Score, failure analytics) | [docs/07_sql_analytics.md](docs/07_sql_analytics.md), [sql/](sql/) |
| 8 | Python Notebooks / scripts | [src/generate_data.py](src/generate_data.py), [src/clean_data.py](src/clean_data.py), [src/features.py](src/features.py), [notebooks/02_data_cleaning_and_quality.ipynb](notebooks/02_data_cleaning_and_quality.ipynb), [notebooks/03_eda.ipynb](notebooks/03_eda.ipynb), [notebooks/04_feature_engineering.ipynb](notebooks/04_feature_engineering.ipynb), [src/model_failure_prediction.py](src/model_failure_prediction.py), [src/model_maintenance_scheduler.py](src/model_maintenance_scheduler.py), [notebooks/05_ml_models.ipynb](notebooks/05_ml_models.ipynb); EDA, features and Asset Health Score write-up in [docs/08_eda_and_feature_engineering.md](docs/08_eda_and_feature_engineering.md) |
| 9 | ML Evaluation Report | [docs/09_ml_evaluation_report.md](docs/09_ml_evaluation_report.md) |
| 10 | Power BI Dashboard (design + DAX) | [docs/10_power_bi_dashboard.md](docs/10_power_bi_dashboard.md), [powerbi/measures.dax](powerbi/measures.dax), [powerbi/pdm_theme.json](powerbi/pdm_theme.json) |
| 11 | Final Presentation (18 slides + speaker notes) | [presentation/Predictive_Maintenance_Capstone.pptx](presentation/Predictive_Maintenance_Capstone.pptx), outline in [docs/11_final_presentation.md](docs/11_final_presentation.md) |
| 12 | Executive Summary (2 pages) | [docs/12_executive_summary.md](docs/12_executive_summary.md) |
| 13 | Business Recommendations & Roadmap | [docs/13_recommendations_and_roadmap.md](docs/13_recommendations_and_roadmap.md) |

Raw file layouts, the built-in failure physics and the list of injected data-quality flaws are in [docs/raw_data_dictionary.md](docs/raw_data_dictionary.md).

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python src/generate_data.py          # ~5 s; writes data/raw and data/ground_truth
python src/clean_data.py             # ~10 s; writes data/processed (+ DQ issue log and scorecard)
python src/features.py               # ~15 s; writes data/features (feature table + Asset Health Score)
python src/model_failure_prediction.py   # ~1 min; Model 1, writes data/models and models/failure_model.pkl
python src/model_maintenance_scheduler.py # ~20 s; Model 2, plans + back-test in data/models
```

Build and load the warehouse (PostgreSQL 14+), **from the repository root**:

```bash
createdb powerplant_pdm
psql -d powerplant_pdm -f sql/ddl/01_create_star_schema.sql
psql -d powerplant_pdm -f sql/etl/02_create_staging.sql
psql -d powerplant_pdm -f sql/etl/03_load_warehouse.sql
psql -d powerplant_pdm -f sql/etl/04_load_asset_health.sql
psql -d powerplant_pdm -f sql/etl/05_load_ml_outputs.sql
psql -d powerplant_pdm -f sql/analytics/10_kpi_views.sql
psql -d powerplant_pdm -f sql/analytics/11_health_score.sql
psql -d powerplant_pdm -f sql/analytics/12_failure_analysis.sql
```

Generated CSVs are not committed (the SCADA file is ~34 MB). The generator is deterministic, so the same seed always produces the same data.

## Simulated fleet

| Plant | Unit | Profile | Capacity | Assets |
|---|---|---|---|---|
| PLT01 Northridge Combined-Cycle | U1 GT Train 1 | Combined-cycle GT | 185 MW | GT-101, GEN-101, GSU-101 |
| | U2 GT Train 2 | Combined-cycle GT | 185 MW | GT-102, GEN-102, GSU-102 |
| | U3 Steam Train | Combined-cycle ST | 190 MW | ST-103, GEN-103, GSU-103, BFP-103A/B |
| PLT02 Lakeshore Thermal | U1 Steam | Base load | 350 MW | ST-201, GEN-201, GSU-201, BFP-201A/B |
| | U2 Steam | Base load | 350 MW | ST-202, GEN-202, GSU-202, BFP-202A/B |
| | U3 Peaker | Simple-cycle GT | 100 MW | GT-203, GEN-203, GSU-203 |
| | U4 Peaker | Simple-cycle GT | 100 MW | GT-204, GEN-204, GSU-204 |

## Repository layout

```
docs/                 deliverable documents (Markdown + Mermaid)
sql/ddl/              warehouse DDL
sql/etl/              staging + warehouse load
sql/analytics/        KPI views, health score, failure analytics
src/generate_data.py  synthetic data generator
src/clean_data.py     data-quality checks and cleaning
src/features.py       asset x day features and Asset Health Score
src/model_*.py        Phase 4 models: failure prediction, maintenance scheduler
data/raw/             generated source CSVs (git-ignored)
data/processed/       cleaned CSVs, DQ issue log, profile, scorecard (git-ignored)
data/features/        feature table, baselines, health score (git-ignored)
data/models/          predictions, metrics, plans, back-test (git-ignored)
data/ground_truth/    simulator answer key, used only for grading (git-ignored)
notebooks/            Jupyter walkthroughs (cleaning, EDA, feature engineering, ML models)
powerbi/              DAX measures and report theme
```
