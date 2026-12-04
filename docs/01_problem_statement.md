# 1. Problem Statement

**Project:** Smart Power Plant Predictive Maintenance Platform
**Domain:** Power Generation & Transmission (thermal and combined-cycle generation)
**Fleet in scope:** 27 assets across 7 generating units at two stations

| Station | Units | Assets |
|---|---|---|
| Northridge Combined-Cycle Station (PLT01) | 2 gas-turbine trains + 1 steam train (2x1 combined cycle) | 2 Gas Turbines, 1 Steam Turbine, 3 Generators, 3 Step-Up Transformers (GSU), 2 Boiler Feed Pumps |
| Lakeshore Thermal Station (PLT02) | 2 base-load steam units + 2 simple-cycle peakers | 2 Gas Turbines, 2 Steam Turbines, 4 Generators, 4 Step-Up Transformers, 4 Boiler Feed Pumps |

---

## 1.1 Background

A generating unit earns revenue only when it is available to the grid operator. When a gas turbine trips on high bearing vibration, a step-up transformer fails on a hot July afternoon, or a boiler feed pump loses suction, the unit goes into a **forced outage**: it cannot deliver the megawatts it was committed to supply. The plant then:

- pays **dispatch / capacity penalties** and must buy replacement power, often at peak prices;
- pays **emergency repair costs** (overtime crews, expedited parts, secondary damage), which are typically several times the cost of the same repair done on a planned basis;
- **loses MWh** for the duration of the repair, which for a transformer or generator rewind can be weeks;
- reduces its **Equivalent Availability Factor** and raises its **Forced Outage Rate**, which hurts its capacity-market standing and its reputation with the grid operator.

Today, maintenance at both stations is a mix of **calendar-based preventive maintenance** (fixed quarterly PMs and an annual major outage) and **run-to-failure** for everything in between. Sensor data from SCADA, the maintenance management system, production reports and laboratory test results all exist, but they live in separate systems and nobody looks at them together. Early warning signs such as a bearing temperature creeping up a few degrees above what the load explains, shaft vibration moving from ISO 10816 Zone B into Zone C, or a transformer's hot-spot temperature spiking whenever the unit runs above 80% load are visible in the data days or weeks before the failure, but they are not acted on.

## 1.2 Problem

> **Unexpected forced outages and equipment failures cause costly grid dispatch penalties, generation delays and major financial losses, because the plants cannot see which assets are degrading and cannot plan repairs around low-cost outage windows.**

Specifically:

1. **No early warning.** Degradation signals in SCADA data (thermal drift, vibration growth, transformer temperature spikes under load) are not monitored against a load-adjusted baseline, so faults are found when the protection system trips the unit.
2. **Siloed data.** Sensors, work orders, production and test results cannot be joined, so the cost of a failure (repair cost + MWh lost + penalties) is never linked back to the signals that preceded it.
3. **Calendar-driven maintenance.** Preventive work is scheduled by date, not by condition. Healthy assets are opened up unnecessarily while degrading ones run to failure between PMs.
4. **No risk ranking.** Reliability engineers cannot answer the question that matters most each morning: **"Which power plant assets are most likely to fail next?"**

## 1.3 Objective

Build an end-to-end data platform that:

1. **Integrates** the four data sources (SCADA/IoT sensors, maintenance logs, production data, quality/reliability reports) into a clean, governed star schema.
2. **Monitors asset condition** with engineered features (load-adjusted thermal deviation, ISO 10816 / 20816 vibration severity zones, DGA and insulation trends) rolled up into a composite **Asset Health Score (0-100)**.
3. **Predicts failures** with a classification model that outputs, for every asset every day, the **probability of failure in the next 7 days**, and ranks the fleet by risk.
4. **Recommends maintenance timing** with prescriptive logic that weighs failure risk against maintenance cost and the MWh that would be lost during the outage, steering work into planned outage windows and low-demand periods.
5. **Visualizes** fleet reliability, risk and cost in a Power BI dashboard for plant reliability engineers and management.

## 1.4 Success question

> **"Which power plant assets are most likely to fail next?"**

The platform answers it with a daily, fleet-wide risk ranking (`fact_asset_risk_daily.fleet_risk_rank`) that shows each asset's health score, its 7-day failure probability, the signals driving the risk, and a recommended action and date.

## 1.5 Key Performance Indicators

| KPI | Definition | Source tables | Direction |
|---|---|---|---|
| **Forced Outage Hours** | Sum of hours a unit was unavailable because of an unplanned failure | `fact_production_daily.forced_outage_hours` | Lower is better |
| **Forced Outage Rate (FOR)** | Forced outage hours / (service hours + forced outage hours) | `fact_production_daily` | Lower is better |
| **Equivalent Availability Factor (proxy)** | Available hours / period hours | `fact_production_daily` | Higher is better |
| **Failure Prediction Accuracy** | Recall, precision, F1 and ROC-AUC of the 7-day failure model on a time-based hold-out; plus **average warning lead time** (days between first alert and failure) | `fact_asset_risk_daily` vs. forced-outage work orders | Higher is better |
| **Power Quality / Defect Rate** | Reliability tests graded WARN or FAIL / total tests (THD, voltage deviation, DGA, insulation) | `fact_reliability_test.is_defect` | Lower is better |
| **Maintenance Cost per MWh** | Total maintenance cost (labor + parts) / MWh generated | `fact_maintenance_work_order`, `fact_production_daily` | Lower is better |
| Supporting: **Cost of unreliability** | Repair cost + dispatch penalties + MWh lost on forced outages | `fact_maintenance_work_order` | Lower is better |
| Supporting: **Reactive vs. planned maintenance mix** | Share of maintenance cost that is forced-outage (reactive) | `fact_maintenance_work_order` + `dim_maintenance_type` | Shift toward planned / predictive |
| Supporting: **MTBF / MTTR** | Mean time between failures / mean time to repair per asset type | `fact_maintenance_work_order` | MTBF up, MTTR down |

## 1.6 Success criteria (targets for the capstone)

| Area | Target |
|---|---|
| Data quality | 100% of injected data-quality defects detected and either fixed, flagged or quarantined; documented in the Data Quality Report |
| Failure prediction | Recall >= 0.75 for failures with a precursor at a 7-day horizon, precision >= 0.50, ROC-AUC >= 0.85 on a time-based hold-out; median warning lead time >= 3 days |
| Business impact (simulated) | Show that acting on the model's top-ranked alerts would convert a material share of forced outages into planned / condition-based work, and quantify the avoided repair cost, MWh lost and dispatch penalties |
| BI | One-page fleet risk view that answers the success question in under 10 seconds, with drill-through to asset sensor trends |

## 1.7 Stakeholders

| Stakeholder | Need |
|---|---|
| Plant reliability engineers | Daily risk ranking, asset drill-down, the signals behind each alert |
| Maintenance planners | Recommended work and timing, aligned to outage windows and crew availability |
| Plant / operations managers | Availability, forced outage hours, cost per MWh, penalty exposure |
| Grid dispatch / trading desk | Advance notice of likely derates or outages to manage commitments |
| Finance | Maintenance budget, avoided cost, return on predictive maintenance |

## 1.8 Scope, assumptions and constraints

**In scope:** two stations, 7 units, 27 assets, 24 months of hourly SCADA data (Dec 2024 to Nov 2026), plus maintenance, production and test data for the same period.

**Assumptions**
- All data is **synthetic**, generated by `src/generate_data.py` with documented physics (see `docs/raw_data_dictionary.md`). Failure rates are intentionally higher than in a real fleet so that two years of data contain enough failures (about 40 forced outages) to train and evaluate a model.
- The grid frequency is 60 Hz (turbines and generators at 3,600 rpm).
- A forced outage of a turbine, generator or GSU takes the whole unit offline; losing one of two boiler feed pumps derates the unit to 60%.
- About 10% of failures are sudden (no detectable precursor) and about 20-35% of developing faults are already caught by existing condition-based maintenance. The model is not expected to predict sudden failures.

**Constraints**
- Tech stack limited to **Python (pandas, scikit-learn), SQL (PostgreSQL) and Power BI**, all runnable on a laptop.
- No real-time streaming; data is processed in daily batches.

## 1.9 Deliverables

1. Problem Statement (this document)
2. Architecture Diagram
3. Data Flow Diagram
4. Data Quality Report
5. Source-to-Target Mapping
6. Star Schema (SQL DDL + Mermaid ERD)
7. SQL Scripts (KPIs, Health Score queries, failure aggregations)
8. Python Notebooks (data generation, cleaning, EDA, feature engineering, ML models)
9. ML Evaluation Report
10. Power BI Dashboard (design + DAX)
11. Final Presentation (15-20 slides with speaker notes)
12. Executive Summary (2 pages)
13. Business Recommendations & Future Roadmap
