# Executive Summary: Smart Power Plant Predictive Maintenance Platform

**Deliverable 12** · Two-page summary for plant and asset management

## The problem

Our two stations (Northridge Combined-Cycle and Lakeshore Thermal: 7 units and 27 critical assets) lose money every time equipment fails without warning. A forced outage means an emergency repair, a dispatch penalty from the grid operator and lost generation.

Over the two years analysed (Dec 2024 - Nov 2026):

- **42 forced outages** cost **$112.1M** in repairs and penalties, more than the entire maintenance budget ($83.3M).
- The fleet's **forced outage rate was 9.18%**, and maintenance cost **$5.88 per MWh** generated.
- **Two thirds of maintenance spend was reactive.** Only 2.5% was condition-based, although each condition-based repair cost about **6% of a forced outage**.
- **Step-up transformers** caused 57% of the cost: 11 failures at about $5.8M each, with about three weeks to repair.

The signs of most of these failures were in the data days or weeks before the trip: bearing temperatures creeping above what the load explains, vibration moving into ISO 10816 zone C, and transformer hot-spot temperatures spiking at high load. Nobody saw them, because sensor, maintenance, production and test data sat in four separate systems.

## What we built

An end-to-end platform built with standard tools (Python, PostgreSQL, Power BI):

1. **Integrated data.** The four sources load into one star-schema warehouse after automated data-quality checks. All 23 injected data-quality issue types were detected and handled, and production reconciles with SCADA to within 0.13%.
2. **Asset Health Score (0-100).** It compares each asset with its own normal behaviour at the same load and ambient temperature, so a 5 °C drift stands out even on a hot day at full load. The score combines thermal, vibration, trend, electrical and process signals.
3. **Failure prediction (ML Model 1).** Every day, every asset gets a calibrated **probability of a forced outage in the next 7 days**, and the fleet is ranked. This answers the project's core question: **"Which assets are most likely to fail next?"**
4. **Maintenance scheduling (ML Model 2).** For each asset it chooses the cheapest action (keep running, inspect, intervene now, or wait for the planned outage), picks the day that loses the least generation, and respects crew limits.
5. **Power BI dashboard.** Six pages, from the fleet KPIs down to a single asset's condition trend. The landing page is a ranked "Next to Fail" list with the reason and recommended action for each asset.

## Results (tested on a full year the models never saw)

| Measure | Result |
|---|---|
| Forced outages warned in advance | **14 of 18** (78%) at the Critical alert level |
| Alert quality | **51%** of Critical alerts followed by a forced outage within 7 days; **88%** by a real fault within 21 days |
| Alert volume | about **10 alert-days a month** across the 27-asset fleet: manageable for one team |
| Improvement over the rule-based health score | More failures caught with **35% fewer alerts** (121 vs 186 alert-days) |
| Back-tested maintenance policy | **13 of 18** forced outages averted with **20 short planned interventions**, none of them unnecessary |
| Cost of unreliability, hold-out year | **$61.0M → $13.3M** (-78%), including dispatch penalties and lost margin |
| Planning-case saving (only half of interventions succeed) | **≈ $22M per year** |

**Example.** On 25 Aug 2026 the platform ranked steam turbine ST-201 first, at a 78% failure probability driven by bearing temperature. It recommended an intervention the next day, rather than waiting for the cheaper weekend slot, because the risk of tripping first was too high. ST-201 failed on 26 Aug, at a real cost of $4.8M.

**Limits.** Four of the 18 failures gave no warning in any sensor. These were sudden failures, which no analytics can predict; they are managed through redundancy and spares. The savings figure assumes a timely intervention prevents the failure, so we plan on the 50% case. The results come from a realistic simulation of our fleet and must be confirmed on live plant data during the pilot.

## Recommendations

| # | Recommendation | Impact | Cost |
|---|---|---|---|
| 1 | **Daily "Next to Fail" review** using the dashboard; act on Critical alerts within 1-3 days | Catches about 3 in 4 forced outages | None: process change |
| 2 | **Adopt the scheduler's plan** as the default, and log overrides | $22M-$48M a year in avoided failure cost | None: uses existing crews |
| 3 | **Transformer programme:** online gas and moisture monitoring on all GSUs, pre-summer cooling inspections | Addresses 57% of the cost of unreliability | Capital: to be quoted |
| 4 | **Shift the maintenance mix:** reactive spend below 40% within 2 years (now 65%) | Lower cost per MWh, higher availability | Re-plan existing PM hours |
| 5 | **Use planned outage windows:** freeze outage scope from the risk ranking 14 days ahead | Repairs without extra lost generation | None |
| 6 | **Spares and redundancy** for failures that give no warning (feed pumps, GSU parts) | Limits the remaining 22% of failures | Inventory |
| 7 | **Record inspection outcomes** and fix source data issues | Better models each quarter | Small CMMS change |

## Next steps

| Horizon | What happens |
|---|---|
| **0-3 months** | Pilot the daily review at both plants and publish the dashboard. Re-run the models nightly and start capturing inspection outcomes. |
| **3-6 months** | Recommended actions create draft work orders in the CMMS. First online transformer monitors go in. |
| **6-12 months** | Retrain on three years of data plus inspection outcomes, add a dedicated transformer model, and drive outage-scope decisions from the ranking. |
| **12-24 months** | Add a remaining-useful-life view for planning months ahead, and roll out to other plants and balance-of-plant equipment. Target: fleet forced outage rate below 6%. |

**Decision requested:** approve the 3-month pilot (recommendations 1, 2, 5 and 7, which need no capital) and a quotation for online transformer monitoring (recommendation 3).
