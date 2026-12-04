# 13 - Business Recommendations & Future Roadmap

**Deliverable 13** (Phase 5). The recommendations follow from the evidence in deliverables 4, 7, 8 and 9. Each one names the finding it rests on.

## 1. Where the money goes (baseline, Dec 2024 - Nov 2026)

| Finding | Evidence |
|---|---|
| Forced outages cost more than all other maintenance combined | $112.1M cost of unreliability (forced repairs + dispatch penalties) against $83.3M total maintenance spend. Reactive work is 65-68% of each year's maintenance cost. |
| **Step-up transformers are the single biggest risk** | 11 forced outages, 57% of the cost of unreliability, about $5.8M per failure and a 497 h mean repair time |
| Feed pumps fail most often but cost least | 16 forced outages, about $0.46M each. 2 of the 4 failures nobody could predict were feed pumps. |
| The plant already has a little predictive maintenance, and it works | 22 condition-based repairs intercepted faults at about $83k each, against $1.32M for the average forced outage |
| The fleet is at 9.18% forced outage rate and $5.88 maintenance cost per MWh | Phase 2 KPI views |

## 2. Recommendations

### R1. Run the "Next to Fail" review every morning (start now, no capital cost)

- **What:** a 15-minute reliability stand-up around dashboard page 2. Critical assets (7-day probability ≥ 0.30) get the scheduler's intervention date. High and Elevated assets get the recommended inspection within the week.
- **Why:** on the hold-out year, the Critical band flagged 14 of 18 forced outages, with about 10 alert-days a month across the whole fleet (121 in the year). Half of those alerts were followed by a forced outage within 7 days, and 88% by a real fault within 21 days.
- **Owner:** reliability engineering lead. **KPI:** Failure Hit Rate ≥ 75%, Alert Precision ≥ 45%.

### R2. Let the scheduler choose the action and the date

- **What:** use the Model 2 output (RUN / INSPECT / INTERVENE / DEFER TO PLANNED OUTAGE) as the default plan, and track overrides with a reason.
- **Why:** the back-test averted 13 of 18 forced outages with 20 short interventions, none of them unneeded. The year's cost of unreliability fell from $61.0M to $13.3M. It also knows when **not** to wait for the weekend: ST-201 on 25 Aug 2026 was sent to the next day and failed on 26 Aug.
- **Value range:** $22M to $48M a year. The top of the range assumes every timely intervention prevents the failure. The bottom assumes only half do, after paying for all the interventions and inspections. Even the bottom of the range is larger than the fleet's whole annual planned-outage spend (about $12.6M in 2026).

### R3. Put transformers first

- **What:**
  1. Install online dissolved-gas and moisture monitoring on all 7 GSUs, replacing monthly oil samples.
  2. Inspect GSU cooling systems (fans, pumps, radiators) before each summer.
  3. Set a temporary load cap when the hot-spot deviation exceeds 10 °C at above 60% load.
- **Why:** transformers carry 57% of the cost of unreliability. Their failures show as hot-spot spikes under load, not as slow drift (EDA finding 4). Oil moisture is the strongest single transformer signal (training AUC 0.93), but it is measured only monthly today. Two of the three GSU cooling failures in the hold-out year were warned; the third (GSU-101) gave no signal in the current monthly data.
- **KPI:** GSU forced outages per year (baseline 5-6), and GSU mean repair time.

### R4. Shift the maintenance mix from reactive to predictive

- **What:** move PM effort from calendar tasks on healthy assets to condition-triggered work. Target reactive cost below 40% of maintenance spend within 2 years (from 65%) and predictive work above 10% (from 2.5%).
- **Why:** a condition-based repair costs about 6% of a forced outage on average ($83k vs $1.32M) and loses about 5% of the MWh.
- **KPI:** `[Reactive Cost Share]` and `[Predictive Cost Share]` on dashboard page 4.

### R5. Use planned outage windows deliberately

- **What:** when a unit's planned outage starts within 14 days, add flagged work to the outage scope instead of taking a separate outage. Freeze the scope 14 days before each window, using the risk ranking.
- **Why:** work inside a planned outage costs only the repair, with no extra MWh lost. Units have one major outage a year, in spring or autumn.

### R6. Plan for the failures analytics cannot see

- **What:** check standby feed-pump auto-start monthly, and keep critical spares: a shared spare GSU or a bushing and cooling kit for each plant, and generator bearing sets.
- **Why:** 4 of 18 hold-out failures (BFP-202A twice, GEN-101, GSU-101) gave no condition signal. Redundancy and spares limit their cost when they happen.

### R7. Close the data-quality and feedback gaps

- **What:**
  1. Fix the recurring source issues from the Data Quality Report: duplicate SCADA timestamps, sensor dropouts, a Fahrenheit-unit historian tag and missing work order costs.
  2. Record the **outcome of every inspection and intervention**: fault found or not, and component condition.
- **Why:** inspection outcomes are the missing label. They will replace the assumed 80% inspection sensitivity and "intervention averts failure" rate with measured values, and give the model more positive examples than forced outages alone.

## 3. Roadmap

| Horizon | Milestone | Deliverables | Success measure |
|---|---|---|---|
| **0-3 months: Pilot** | Daily review live at both plants | Dashboard published; models re-run nightly; morning stand-up (R1); override log (R2) | 90% of Critical alerts actioned within 3 days |
| | Data fixes | Source fixes for the top DQ issues (R7); inspection outcome form in the CMMS | DQ issues per month down 50% |
| **3-6 months: Embed** | CMMS integration | Recommended actions create draft work orders automatically; outcome captured on close | 100% of model-triggered work orders have an outcome |
| | Transformer programme | Online DGA on the 4 highest-risk GSUs (R3); pre-summer cooling inspections | No GSU cooling forced outage that summer |
| **6-12 months: Improve** | Model v2 | Retrain on 3 years of data plus inspection outcomes; separate transformer model; tuned decision costs from real prices | Hold-out average precision > 0.55; hit rate ≥ 80% |
| | Planning | Outage-scope freeze driven by the risk ranking (R5); crew calendar by skill | Reactive cost share < 50% |
| **12-24 months: Scale** | Remaining-useful-life view | Survival / time-to-failure model for planning months ahead, not just 7 days | Planned outage scope set 60 days ahead from data |
| | Fleet roll-out | Same pipeline for other plants and for balance-of-plant (cooling-water pumps, fans, breakers) | Fleet forced outage rate below 6% |

## 4. Risks and how to manage them

| Risk | Mitigation |
|---|---|
| Alert fatigue: engineers stop trusting the list | Keep Critical rare (about 10 alert-days a month fleet-wide); show the main driver for every alert; review missed and false alerts monthly on page 5 |
| Model drift as equipment, operating profiles or sensors change | Monthly calibration check (predicted vs observed by band); retrain quarterly; alert if hold-out precision falls below 35% |
| Over-maintenance from inspections | Crew caps in the scheduler; inspection outcomes feed back into the model |
| Savings over-stated | Report the 50% intervention-success scenario as the planning case. Count only failures with a documented averted fault as savings. |
| Synthetic-data results do not transfer one-to-one | Re-run the pipeline on real plant data before committing capital; the code and schema are source-agnostic |
