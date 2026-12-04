# 09 - ML Evaluation Report

**Deliverable 9** (Phase 4). Covers Model 1, which predicts equipment failure, and Model 2, which recommends maintenance scheduling.

| Artifact | Purpose |
|---|---|
| [src/model_failure_prediction.py](../src/model_failure_prediction.py) | Model 1: trains, selects, calibrates and evaluates the 7-day failure classifier (about 50 s) |
| [src/model_maintenance_scheduler.py](../src/model_maintenance_scheduler.py) | Model 2: chooses the cheapest action per asset under crew limits, and back-tests the policy (about 20 s) |
| [notebooks/05_ml_models.ipynb](../notebooks/05_ml_models.ipynb) | Walkthrough with charts |
| [sql/etl/05_load_ml_outputs.sql](../sql/etl/05_load_ml_outputs.sql) | Loads both models into `dw.fact_asset_risk_daily` and creates `dw.vw_next_to_fail` and `dw.vw_maintenance_plan` |
| `data/models/` (generated) | Predictions, metrics, calibration, feature importance, cost parameters, plans and back-test results |

## 1. Headline results (hold-out year, Dec 2025 - Nov 2026)

| Question | Answer |
|---|---|
| Which assets will fail next? | Model 1 ranks every asset daily by a **calibrated 7-day failure probability**. At its Critical threshold (p ≥ 0.30), it warned **14 of 18** forced outages using **121 alert days**, and **51%** of those alert days were followed by a forced outage within 7 days. |
| Is it better than the Phase 3 health score? | It is better at the top of the ranking, which is the part that drives action. Average precision is **0.50 vs 0.41**. At the same alert budget it warns the same or more failures, with higher precision up to about 120 alert days. ROC-AUC is slightly lower (0.88 vs 0.91) because of how it ranks low-risk days, which does not change any decision. |
| What should we do, and when? | Model 2 turns probabilities into RUN, INSPECT, INTERVENE or DEFER TO PLANNED OUTAGE actions with start dates. It respects crew limits, bundles work into the same unit outage, and times work for low-demand days. |
| What is it worth? | In a day-by-day back-test, the ML policy would have averted **13 of 18** forced outages with **20 short interventions** (none unneeded) and **61 inspections**. The year's cost of unreliability falls from **$61.0M to $13.3M (-78%)**. The same optimiser driven by the health score reaches -76%. |

## 2. Model 1: Equipment failure prediction

### 2.1 Problem set-up

| Item | Choice |
|---|---|
| Unit of prediction | Asset x day (27 assets x 730 days). Only days when the asset ran in the last 7 days and was not in outage all day are scored. |
| Target | `fail_in_7d`: a forced outage is reported 1-7 days later. |
| Class balance | 168 positive of 8,206 training rows (2.0%). 125 positive of 8,514 hold-out rows (1.5%). |
| Features | 79: the Phase 3 feature table (load-adjusted deviations, ISO 10816 vibration, trends, oil and insulation tests, maintenance history, unit stress, health-score components) plus asset-type flags. Labels, future information and partial-outage hours are excluded. |
| Split | Train = Dec 2024 - Nov 2025. Hold-out = Dec 2025 - Nov 2026. The hold-out year is used once. |

### 2.2 Model selection (training year only)

Model selection used expanding-window time-series cross-validation: each model was fitted on months 1..k and validated on the next two months, for k = 4, 6, 8 and 10. The deciding metric is **average precision** (area under the precision-recall curve), because positives are rare and only the top of the ranking leads to action.

| Candidate | CV ROC-AUC | CV average precision |
|---|---|---|
| Logistic regression, 36 curated condition features | 0.778 | 0.411 |
| Gradient-boosted trees, all features | 0.781 | 0.322 |
| Gradient-boosted trees, class-balanced | 0.765 | 0.350 |
| **Blend: logistic regression + boosted trees (selected)** | **0.794** | **0.454** |

The blend is the most stable choice when there are only 24 training failures to learn from. The linear part gives a steady, explainable trend signal. The trees add interactions, such as oil tests mattering only for transformers. Raw scores are converted to probabilities with **Platt scaling**, fitted on cross-fitted training-year predictions (2-month blocks, each scored by a model trained on the other 10 months).

### 2.3 Hold-out performance

| Metric | ML model (failure-v1) | Health score (health-v1) |
|---|---|---|
| ROC-AUC | 0.879 | **0.906** |
| Average precision | **0.501** | 0.408 |
| Brier score | 0.0096 | n/a (not a probability) |
| Pre-failure days where the failing asset is in the fleet's daily top 3 | 74% | 76% |

**At each method's own action threshold:**

| | ML: p ≥ 0.30 (Critical) | Health: score < 40 (Critical) |
|---|---|---|
| Forced outages warned (of 18) | **14** | 13 |
| Alert days in the year | **121** | 186 |
| Precision (forced outage within 7 d) | **51.2%** | 45.2% |
| Precision incl. condition-based repairs | **72.7%** | 65.6% |
| Alerts followed by any real fault within 21 d | 87.6% | 87.1% |
| Median warning lead time | 4.5 days | 7 days |

**At the same alert budget (number of asset-days flagged):**

| Alert days | ML warned | Health warned | ML precision | Health precision |
|---|---|---|---|---|
| 100 | **12** | 11 | **56%** | 48% |
| 121 | **14** | 13 | **51%** | 46% |
| 186 | **14** | 13 | 44% | 45% |
| 300 | 14 | 14 | 30% | 31% |

With a tight alert budget, which is how a plant with limited crews operates, the ML model catches more failures with fewer false alarms. With a loose budget, both methods catch everything that can be caught. The trade-off is lead time: the health score crosses its Critical line earlier (median 7 days against 4.5), because its trend component reacts to slow drifts. The dashboard therefore shows both: the probability for ranking and action, and the health score as an early-warning context.

### 2.4 Calibration

| Predicted band | Asset-days | Mean predicted | Observed failure rate |
|---|---|---|---|
| ≤ 1% | 5,524 | 0.4% | 0.3% |
| 1-3% (Low) | 2,504 | 1.6% | 0.5% |
| 3-10% (Elevated) | 278 | 4.9% | 2.9% |
| 10-30% (High) | 87 | 18.7% | 26.4% |
| ≥ 30% (Critical) | 121 | 52.7% | 51.2% |

The probabilities are close to observed rates where decisions are made (High and Critical). In the Low band they run slightly high, which is the safe direction. Model 2 relies on these probabilities, so calibration matters as much as ranking.

### 2.5 Drivers (permutation importance on the hold-out year)

The top drivers are winding / hot-spot deviation trend (`winding_dev_delta_7v30`, `winding_dev_slope_14d`), the health score and its trend component, transformer oil moisture, bearing deviation trend and maximum, and p95 vibration level and slope. Every one of them is a physical signal that a reliability engineer already watches. The model adds value by weighing them together and per asset type, not by finding exotic patterns.

### 2.6 Failures not caught

Four of the 18 hold-out forced outages got no warning from either method:

- BFP-202A, twice (bearing wear in January, seal failure in June)
- GEN-101 (bearing wear)
- GSU-101 (cooling failure)

Their sensors and tests stayed normal until the trip; these are the simulator's sudden-failure episodes. No condition-based model can catch them. Reducing their impact needs redundancy and spares strategy, not better analytics (see the roadmap).

## 3. Model 2: Maintenance scheduling recommendation

### 3.1 Decision model

For each asset and day, the scheduler compares the expected cost of three options. Here p is the Model 1 probability.

| Option | Expected cost |
|---|---|
| **RUN** | p × C_forced |
| **INSPECT** (oil sample, vibration survey or thermography; no outage; finds a real fault 80% of the time) | C_inspect + p × [0.2 × C_forced + 0.8 × (cost of repairing the day after)] |
| **INTERVENE** (short planned outage within 3 days) | C_planned + P(fail before the start) × C_forced |

- **C_forced** = forced-outage repair + dispatch penalty + MWh lost × $40/MWh lost margin.
- **C_planned** = condition-based repair + MWh lost in a short planned outage × $40/MWh.
- All costs are **training-year medians by asset type**:

| Asset type | C_forced | C_planned | Basis for C_planned |
|---|---|---|---|
| BFP | $0.61M | $0.08M | 4 CBM work orders |
| GEN | $5.84M | $0.15M | 4 CBM work orders |
| GSU | $11.83M | $0.32M | Assumed: 10% of the forced repair, plus 24 h of unit outage at half load (only one GSU CBM on record) |
| GT | $1.36M | $0.17M | 2 CBM work orders |
| ST | $7.59M | $0.15M | 2 CBM work orders |

**Optimisation and constraints:**

1. **Timing.** The intervention date is the day in the next 3 that minimises lost-MWh cost (weekend demand is 5-60% lower, depending on the unit) plus the risk of failing while waiting. Very risky assets go the next day; moderate ones wait for the weekend.
2. **Planned outage windows.** If the unit's planned outage starts within 14 days, an intervention becomes "defer to the planned outage", with no extra MWh lost.
3. **Crew capacity.** Each plant can start at most 2 interventions and 3 inspections in any 7 days. Work is allocated greedily by expected saving. An intervention that does not fit falls back to an inspection.
4. **Bundling.** When a unit is coming down, other assets of that unit due for inspection are repaired in the same outage.
5. **Hold-offs.** There is no repeat work for 30 days after a repair. After a clean inspection, an asset is not inspected again for 14 days, but a higher risk can still trigger an intervention.
6. Assets below p = 0.03 (the Low band) stay on routine PM.

### 3.2 Back-test (hold-out year, day by day, out-of-sample probabilities only)

A forced outage counts as **averted** when an intervention (or the planned outage it was deferred to) starts before the reported failure and no more than 30 days earlier. An intervention with no real fault within 30 days counts as **unneeded**, and its full cost is charged. The **health-score policy** runs the identical optimiser, with the health score converted to a probability by a logistic fit on the training year, so the comparison isolates the value of the risk signal.

| | Actual history | Health-score policy | **ML-optimised policy** |
|---|---|---|---|
| Forced outages averted (of 18) | 0 | 11 | **13** |
| Planned interventions | n/a | 20 (1 unneeded) | 20 (**0 unneeded**) |
| Inspections | n/a | 40 | 61 |
| Forced-outage cost not averted | $61.0M | $12.0M | **$10.4M** |
| Intervention + inspection cost | n/a | $2.7M | $3.0M |
| **Total cost** | **$61.0M** | $14.7M | **$13.3M** |
| Saving vs. actual | n/a | 75.9% | **78.1%** |
| Net MWh saved | n/a | 313,700 | **323,300** |

The ML policy additionally averted two feed-pump failures, BFP-201A in January and BFP-202A in April. Both pumps showed rising risk in the ML probability while their health score stayed above the action band.

### 3.3 Example plan (decision day 25 Aug 2026)

| Priority | Asset | p (7 d) | Health | Action | Start | Expected saving | What happened |
|---|---|---|---|---|---|---|---|
| 1 | ST-201 | 0.78 | 5.6 | INTERVENE | 26 Aug | $4.28M | Forced outage on 26 Aug |
| 2 | GT-101 | 0.12 | 99.9 | INSPECT | 26 Aug | $0.10M | No failure |
| 3 | GT-102 | 0.05 | 99.0 | INSPECT | 26 Aug | $0.04M | No failure |
| 4 | GSU-202 | 0.04 | 82.6 | INSPECT | 26 Aug | $0.40M | No failure |
| 5+ | others | < 0.03 | | RUN | | | |

For ST-201, waiting for the weekend would have saved lost MWh. At p = 0.78, though, the expected cost of a trip while waiting outweighed that saving, so the model chose the next day.

## 4. Assumptions and limitations

| Assumption | Effect | How to tighten |
|---|---|---|
| A timely intervention fully averts the failure | Back-test savings are an **upper bound** | Track the intervention success rate from real CBM outcomes |
| Lost margin of $40/MWh, plus the recorded dispatch penalties | Scales C_forced and C_planned | Replace with market prices by hour |
| Inspection sensitivity 80% and cost $10k | Sets the INSPECT vs INTERVENE boundary | Calibrate against real inspection findings |
| GSU planned repair cost is assumed (too little CBM history) | GSU decisions use an estimate | Update as CBM records accumulate |
| Synthetic data: 42 forced outages in 2 years, 24 for training | Wide confidence intervals: one failure is 5.6 points of hit rate | Retrain quarterly as history grows |
| Crew limits are fixed numbers | The real constraint is skills and parts by asset type | Add skill-based crew calendars |

## 5. Hand-off to Phase 5

- `dw.fact_asset_risk_daily` now holds, per asset-day: health score, ML probability, risk band, fleet rank, recommended action, start date and expected saving.
- `dw.vw_next_to_fail` answers "which assets are most likely to fail next" for the latest day. `dw.vw_maintenance_plan` lists every recommended action.
- On the last day of data (30 Nov 2026), the fleet is quiet. GSU-202 tops the ranking at p = 0.07 (Elevated) and gets an inspection on 1 Dec. Every other asset is Low.
