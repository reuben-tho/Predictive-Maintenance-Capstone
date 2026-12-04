# 11 - Final Presentation: Outline and Speaker Notes

**Deliverable 11** (Phase 5) · 18 slides · about 20 minutes plus Q&A

Each slide lists its title, what goes on it, the source of the visual in this repository, and speaker notes. Charts come from the notebooks (export them with right-click > Save image) or from the Power BI pages in [10_power_bi_dashboard.md](10_power_bi_dashboard.md). Use the same palette as the report theme: blue, orange, aqua and yellow for series, and status colours only for risk bands.

---

## Section A: The problem (slides 1-4, about 4 min)

### Slide 1: Title
**On slide:** "Smart Power Plant Predictive Maintenance Platform: predicting which assets fail next." Presenter name, capstone, date. Background: a single photo or a clean line icon of a turbine.

**Speaker notes:** "Good morning. Over the next 20 minutes I'll show how we can predict equipment failures at two power stations days before they happen, and what that is worth. The whole platform runs on Python, SQL and Power BI, so nothing here needs exotic tools."

### Slide 2: Why forced outages hurt
**On slide:** three icons, each with one number:
- **$112.1M**: cost of 42 forced outages in 2 years (repairs + dispatch penalties)
- **9.18%**: forced outage rate
- **65%**: share of maintenance spend that is reactive

**Speaker notes:** "When a unit trips, we pay three times: an emergency repair, a penalty to the grid operator for megawatts we committed and could not deliver, and the margin on the lost generation. Over two years, forced outages cost more than our entire maintenance budget. Two thirds of maintenance money goes on fixing things after they break."

### Slide 3: The fleet
**On slide:** the fleet table from the README (2 plants, 7 units, 27 assets by type), with a small map-style layout of the units.

**Speaker notes:** "We modelled the five asset classes that cause most outages: gas turbines, steam turbines, generators, step-up transformers and boiler feed pumps. Northridge is a 2-on-1 combined cycle; Lakeshore has two base-load steam units and two peakers. The mix matters, because a peaker that starts every day ages differently from a base-load unit."

### Slide 4: Problem statement and success question
**On slide:** the problem statement (one sentence) and, in large type, **"Which power plant assets are most likely to fail next?"** Below it, the four KPIs: Forced Outage Hours, Failure Prediction Accuracy, Defect Rate, Maintenance Cost per MWh.

**Speaker notes:** "Everything I show you serves one question that a reliability engineer should be able to answer every morning. We measure success with the four KPIs from the brief, and I'll come back to each of them."

---

## Section B: The platform (slides 5-8, about 4 min)

### Slide 5: Architecture
**On slide:** the architecture diagram from [docs/02_architecture_diagram.md](02_architecture_diagram.md).

**Speaker notes:** "Four sources: SCADA sensors, the maintenance system, production reports and lab tests. Python handles generation, cleaning and the models. PostgreSQL holds the star schema. Power BI sits on top. Every layer can be re-run from the command line in under three minutes."

### Slide 6: Data quality first
**On slide:** a small table of the top data-quality issues found (duplicate timestamps, sensor dropouts, a Fahrenheit tag, missing costs), with "23 of 23 issue types detected" and "production reconciles to SCADA within 0.13%".

**Speaker notes:** "Models are only as good as the data. We deliberately injected realistic flaws, such as duplicate timestamps, frozen sensors and a historian tag in Fahrenheit, and built checks that caught all of them. Every fixed row carries an issue code into the warehouse, so any number on the dashboard can be traced back to its source."

### Slide 7: Star schema
**On slide:** the ERD from [docs/06_star_schema.md](06_star_schema.md), with `fact_asset_risk_daily` highlighted.

**Speaker notes:** "Seven dimensions and five facts. The one to remember is the asset-risk fact: one row per asset per day, holding the health score, the failure probability and the recommended action. That table is the answer to our success question."

### Slide 8: KPI baseline
**On slide:** dashboard page 1 screenshot, or 4 KPI tiles: FOR 9.18%, availability 88.6%, $5.88 per MWh, defect rate 2.49%. Beside them, a bar of cost of unreliability by asset type (transformers 57%).

**Speaker notes:** "This is where we start from. Note the transformer bar: seven transformers cause more than half the cost, because when one fails, the whole unit is off for about three weeks."

---

## Section C: Analysis and models (slides 9-14, about 8 min)

### Slide 9: Temperature depends on load
**On slide:** notebook 03, chart 1: bearing rise against load, with baselines at 0 °C and 25 °C ambient.

**Speaker notes:** "A fixed alarm limit doesn't work, because a healthy bearing runs much hotter at full load in summer. So we learn each asset's normal temperature at every load and ambient, and watch the gap. That gap, the load-adjusted deviation, is our most important feature family."

### Slide 10: Failures announce themselves
**On slide:** notebook 03, chart 3: pre-failure signature (bearing deviation, vibration with ISO zones, transformer temperatures over the last 30 days).

**Speaker notes:** "Averaged over all failures, the signals are flat until about three weeks out, then climb steeply. Vibration crosses from ISO zone B into C about five days before a trip. Transformers behave differently: they spike whenever they are loaded hard, so we count spike hours, not averages."

### Slide 11: Asset Health Score
**On slide:** the five components with their weights (chart from notebook 04) and the score bands: Good, Watch, Alert, Critical.

**Speaker notes:** "We first built an explainable score from 0 to 100. Weights come from how well each component separated failures in the training year. Half the score is the weighted blend and half is the worst component, so one severe signal can't be averaged away. On a year it never saw, it reached a ROC-AUC of 0.91."

### Slide 12: Failure prediction model
**On slide:** left, the model choice (four candidates, time-series cross-validation, blend selected). Right, the chart "Failures warned at the same alert budget" from notebook 05.

**Speaker notes:** "The ML model predicts the probability of a forced outage in the next seven days. We compared four models using only the training year, with time-ordered validation so no future data leaks in. We then tested once on the following year. With the same number of alerts, it catches as many or more failures than the health score, and its probabilities are calibrated: when it says 50%, about half of those days really end in a failure."

### Slide 13: Proof: it saw them coming
**On slide:** notebook 05 chart: probability rising before the ST-201 and GSU-203 trips, plus the KPI row: **14 of 18 warned · 51% precision · 121 alert-days a year**.

**Speaker notes:** "Two real examples from the test year. ST-201's risk crossed the Critical line eight days before its bearing failure, and GSU-203's twelve days before its cooling failure. Over the year, 14 of the 18 forced outages were flagged, with about ten alert-days a month across the fleet. A team can handle that."

### Slide 14: From prediction to action
**On slide:** the scheduler logic in three boxes (RUN / INSPECT / INTERVENE, with expected cost) and the 25 Aug 2026 example plan table.

**Speaker notes:** "A probability alone doesn't tell a planner what to do. Model 2 weighs the cost of a forced outage against an inspection or a short planned outage. It picks the date that loses the least generation and respects crew limits. Here ST-201 is sent to the next day instead of the cheaper weekend, because the risk of tripping first is too high. It failed on the 26th."

---

## Section D: Value and next steps (slides 15-18, about 4 min)

### Slide 15: What it is worth
**On slide:** notebook 05 chart: cost by policy ($61.0M actual → $14.7M health-score policy → $13.3M ML policy), with a footnote on the assumptions.

**Speaker notes:** "We replayed the whole test year day by day. The ML-driven plan would have averted 13 of 18 forced outages, with 20 short interventions, none of them wasted. Cost of unreliability falls by 78%. That assumes a timely repair always works. If only half do, we still save about $22 million a year, and that is the number I'd plan on."

### Slide 16: The dashboard
**On slide:** dashboard page 2 (Next to Fail) mock-up, with callouts for rank, probability, driver and action.

**Speaker notes:** "This is the page the reliability team opens every morning: assets ranked by risk, with the reason and the recommended action and date for each. Click through to any asset to see its trend and history. A separate page tracks model accuracy on live data, so trust is earned, not assumed."

### Slide 17: Recommendations
**On slide:** the seven recommendations as a numbered list. Highlight the first two (no capital) and the transformer programme.

**Speaker notes:** "Three things matter most. Start a daily 15-minute review. Let the scheduler set the default plan. And put transformers first, with online gas and moisture monitoring, because they drive more than half the cost. Four failures gave no warning at all; for those we need spares and redundancy, not analytics."

### Slide 18: Roadmap and decision
**On slide:** a timeline: 0-3 months pilot, 3-6 months CMMS integration and transformer monitors, 6-12 months model v2, 12-24 months remaining-useful-life view and roll-out. Box: **"Decision: approve the 3-month pilot."**

**Speaker notes:** "The pilot needs no capital: a dashboard, a nightly job and a morning meeting. In three months we'll know our real hit rate on live data, and we'll have the inspection outcomes to make the model better. I'm asking for approval to start the pilot, and for a quotation for transformer monitoring. Thank you; I'm happy to take questions."

---

## Appendix slides (for Q&A)

| # | Title | Content |
|---|---|---|
| A1 | How we avoided data leakage | Training and hold-out split; baselines and weights fitted on the training year only; time-series CV |
| A2 | Calibration table | Predicted vs observed failure rate by band (doc 09, section 2.4) |
| A3 | Failures we missed | The 4 sudden failures and why no sensor showed them |
| A4 | Cost assumptions | $40/MWh lost margin, inspection cost and sensitivity, GSU CBM estimate |
| A5 | DAX and data model | Relationship diagram and the KPI measures |

## Likely questions and short answers

| Question | Answer |
|---|---|
| "Is this real data?" | It is a physics-based simulation of our fleet with realistic failure patterns and data flaws. The pipeline is source-agnostic; the pilot re-runs it on live data. |
| "Why not just use the health score?" | It is a good early-warning signal, and we keep it on the dashboard. The ML model is better at the top of the ranking, which is where crews act: more failures caught with 35% fewer alerts. |
| "What if the model is wrong?" | Every alert shows its driver, and engineers can override and log why. Model accuracy is tracked monthly on dashboard page 5. |
| "How often is it retrained?" | Probabilities are scored nightly. The model is retrained quarterly, or sooner if calibration drifts. |
