# Smart Power Plant Predictive Maintenance Platform

End-to-end capstone project for **power generation reliability**: predict which power plant assets (gas turbines, steam turbines, generators, step-up transformers, boiler feed pumps) are most likely to fail next, and schedule maintenance around planned outage windows before forced outages happen.

**Stack:** Python (pandas, scikit-learn) · SQL (PostgreSQL) · Power BI

## Project status

| Phase | Scope | Status |
|---|---|---|
| 1 | Problem statement, architecture & data flow diagrams, star schema, synthetic data generator | Done |
| 2 | Data cleaning, Data Quality Report, Source-to-Target mapping, warehouse load, SQL analytics | Next |
| 3 | EDA, feature engineering, Asset Health Score | |
| 4 | ML: failure prediction + maintenance scheduling, evaluation report | |
| 5 | Power BI dashboard + DAX, presentation, executive summary, recommendations | |

## Deliverables

| # | Deliverable | Location |
|---|---|---|
| 1 | Problem Statement | [docs/01_problem_statement.md](docs/01_problem_statement.md) |
| 2 | Architecture Diagram (Mermaid) | [docs/02_architecture_diagram.md](docs/02_architecture_diagram.md) |
| 3 | Data Flow Diagram (Mermaid) | [docs/03_data_flow_diagram.md](docs/03_data_flow_diagram.md) |
| 4 | Data Quality Report | Phase 2 |
| 5 | Source-to-Target Mapping | Phase 2 |
| 6 | Star Schema (SQL DDL + Mermaid ERD) | [docs/06_star_schema.md](docs/06_star_schema.md), [sql/ddl/01_create_star_schema.sql](sql/ddl/01_create_star_schema.sql) |
| 7 | SQL Scripts | Phase 2 |
| 8 | Python Notebooks / scripts | [src/generate_data.py](src/generate_data.py) (data generation); rest in Phases 2-4 |
| 9-13 | ML Evaluation, Power BI, Presentation, Executive Summary, Recommendations | Phases 4-5 |

Raw file layouts, the built-in failure physics and the list of injected data-quality flaws are in [docs/raw_data_dictionary.md](docs/raw_data_dictionary.md).

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python src/generate_data.py          # ~5 seconds; writes data/raw and data/ground_truth
python src/generate_data.py --help   # --seed, --start, --end, --out
```

Create the warehouse schema (PostgreSQL 14+):

```bash
createdb powerplant_pdm
psql -d powerplant_pdm -f sql/ddl/01_create_star_schema.sql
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
src/generate_data.py  synthetic data generator
data/raw/             generated source CSVs (git-ignored)
data/ground_truth/    simulator answer key, never used as model input (git-ignored)
notebooks/            Phases 2-4
```
