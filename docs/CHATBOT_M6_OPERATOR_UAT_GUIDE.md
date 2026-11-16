# CHATBOT-M6: Operator User Acceptance Testing (UAT) Guide

**Milestone:** CHATBOT-M6 — Security, Accuracy, Performance, Integration & Acceptance  
**Status:** **MANUAL UAT: PENDING (Human Operator Verification Required)**  
**Target Environment:** Local Workstation (Linux / Windows, 8 GB RAM laptop envelope)  
**Authoritative Single-User Store:** SQLite (`data/database/application.sqlite`)  
**Dashboard Framework:** Streamlit (`http://localhost:8501`)  
**Provider Policy:** Default-off Groq (`CHATBOT_LIVE_GROQ_ENABLED=false`); local deterministic engine is primary.  

---

## 1. Operator Operational Walkthrough (14 Step-by-Step Instructions)

This section provides clear, step-by-step instructions for an operator conducting hands-on validation.

### Step 1: Safe Application Startup
Open a local terminal at the project root (`/home/susil/Projects/supply_chain_analysis_automation`). Verify that the Python virtual environment is activated:
```bash
source .venv/bin/activate
```
Verify typed settings and SQLite configuration without altering existing data:
```bash
python -m supply_chain_analytics.sqlite_ops.configuration check
```
*Expected Output:* Status `OK`, schema revision 1, 12 business tables, 6 operational tables, 4 analytical views.

### Step 2: Open Dashboard Locally
Launch the Streamlit dashboard on localhost:
```bash
python -m streamlit run src/supply_chain_analytics/dashboard/app.py --server.port=8501 --server.headless=true
```
In your web browser (Chrome, Edge, or Firefox), navigate to:
```text
http://localhost:8501
```

### Step 3: Verify SQLite Connectivity
In the left sidebar, verify that the application header displays the active SQLite connection status and indicates that the database is loaded with committed runs.

### Step 4: Access the AI Insights Page
In the sidebar navigation menu, click on **AI Insights** (Page 8). The page title should display **"AI Insights — Advisory AI analysis · M6 KPIs and saved evidence remain authoritative."**

### Step 5: Use Local Chatbot Controls
Scroll down to the section titled **"Ask about your supply chain"**.
Below the chat window, observe the three local deterministic fallback forms:
- `Show KPI without AI`
- `Compare carriers`
- `Deterministic KPI Diagnosis`

### Step 6: Select Date Periods
Under the `Deterministic KPI Diagnosis` form, click the **Period Preset** dropdown. Observe the available options:
- `Custom Date Range`
- `Last 30 Days`
- `Trailing 3 Months`
- `Trailing 6 Months`
- `Trailing 12 Months`
- `Complete Month over Month`
- `Complete Quarter over Quarter`
- `Month to Date`
- `Quarter to Date`

### Step 7: Execute Carrier Comparison
In the `chatbot_carrier_comparison` form:
1. Select a customer (e.g. `Customer One`).
2. Select first carrier (e.g. `Carrier CAR1`) and second carrier (e.g. `Carrier CAR2`).
3. Set comparison dates.
4. Check the box: *"I confirm the selected freight records use one currency"*.
5. Select recommendation priority: `balanced`.
6. Click **Compare carriers**.

### Step 8: Execute KPI Diagnostics
In the `chatbot_local_diagnostic` form:
1. Select Diagnostic KPI: `On-Time In-Full Delivery (otif_pct)`.
2. Select Segment Dimension: `customer`.
3. Select Period Preset: `Last 30 Days`.
4. Click **Run Diagnosis without AI**.

### Step 9: Inspect Supporting Evidence
After running a query, scroll to the newly generated assistant message. Observe:
- Captured timestamp (UTC) and applied filters.
- **FACTS (Direct Verified Evidence)**: verified database observations.
- **Decomposition Table**: segment current rate, baseline rate, rate change, numerator effect, denominator effect, and reconciliation status (`True`).
- **HYPOTHESES (Possible Contributing Factors)**: correlative factors / delay reasons.
- **RECOMMENDATIONS (Operational Investigations)**: structured cards with Action ID, Accountable Role, Follow-up KPI, and Guardrails.
- **Evidence Table**: metric name, value, unit, date basis, eligible count, excluded count, and limitations.

### Step 10: Verify Freshness & Staleness Alerts
When the database contains an incomplete or failed ingestion run, observe the yellow banner:
> **Data Staleness Alert:** Most recent ingestion attempt failed; active analytics reflect prior successful ingestion.

### Step 11: Clear Conversation
Click the **Clear conversation** button at the top of the chat section.
- Verify that the chat message list and previous turn cards disappear immediately.
- Verify that underlying SQLite records in business tables remain 100% untouched.

### Step 12: Confirm M8 Generation History
Above the chat interface, inspect the **"Recent generation history"** and **"Saved analytical snapshot"** sections.
- Confirm that previous M8 batch advisory generations remain visible, readable, and properly formatted with token usage statistics.

### Step 13: Review Application Logs
In the terminal running Streamlit, monitor log output. Confirm:
- Zero SQL tracebacks or unhandled exceptions.
- Zero plaintext API keys or database connection strings.

### Step 14: Stop the Application Safely
In the terminal running Streamlit, press `Ctrl + C` to gracefully terminate the web server.

---

## 2. Operator UAT Verification Checklist

The operator must test each scenario below, record the observed result, and sign off.

| Scenario ID | Test Workflow / Description | Expected Output | Pass / Fail Criterion | Evidence / Screenshot Required | Result Record |
|---|---|---|---|---|---|
| **UAT-P01** | *Navigation & Overview* | Overview dashboard loads with executive KPI summary metrics. | PASS if all 8 sidebar navigation pages load without error. | Screenshot of Overview page | `[ ] PENDING` |
| **UAT-P02** | *Delivery Performance Page* | Delivery page renders OTIF, On-Time, and In-Full metric cards and charts. | PASS if rates display with percentage units. | Screenshot of Delivery page | `[ ] PENDING` |
| **UAT-P03** | *Manufacturing Page* | Production attainment, defect rate, good yield, and downtime render. | PASS if downtime displays in minutes. | Screenshot of Manufacturing page | `[ ] PENDING` |
| **UAT-P04** | *Inventory Page* | Stockout rate, reorder breach count, and breach rate render. | PASS if warehouse filters function cleanly. | Screenshot of Inventory page | `[ ] PENDING` |
| **UAT-P05** | *Logistics & Freight Page* | Freight cost per kg, average transit time, and utilization render. | PASS if cost/kg reflects ratio of sums. | Screenshot of Freight page | `[ ] PENDING` |
| **UAT-P06** | *Data Quality Page* | Quarantine rate, duplicate counts, and Pandera rule checks render. | PASS if quarantine event breakdown is visible. | Screenshot of DQ page | `[ ] PENDING` |
| **UAT-P07** | *Run History Page* | Table of all ingestion runs, file hashes, and checkpoint timestamps. | PASS if latest completed run is highlighted. | Screenshot of Run History | `[ ] PENDING` |
| **UAT-P08** | *AI Insights Page Coexistence* | Page 8 displays M8 history, filter form, and the conversational chat interface. | PASS if both M8 historical card and chat coexist. | Screenshot of AI Insights header | `[ ] PENDING` |
| **UAT-C01** | *Deterministic KPI Lookup* | Select `otif_pct` in local form; click `Show KPI without AI`. | Assistant message appears with OTIF value and evidence table. | Captured turn table | `[ ] PENDING` |
| **UAT-C02** | *Customer-Filtered KPI* | Select specific Customer in local form; submit query. | Returns metric filtered exclusively to that customer. | Captured turn table | `[ ] PENDING` |
| **UAT-C03** | *Carrier Comparison (M3)* | Submit carrier comparison for 2 carriers with currency confirmed. | Renders raw vs common-cohort standardized metrics, mixed lines, recommendation card. | Comparison table screenshot | `[ ] PENDING` |
| **UAT-C04** | *Carrier Recommendation Abstention* | Compare carriers on small/sparse volume ($N < 30$). | Recommendation status displays `INSUFFICIENT_EVIDENCE` (no forced winner). | Recommendation banner | `[ ] PENDING` |
| **UAT-C05** | *Diagnostic Decomposition (M4)* | Diagnose `otif_pct` by `customer` over `Last 30 Days`. | Reconciled decomposition table appears with Numerator and Denominator effects. | Decomposition table screenshot | `[ ] PENDING` |
| **UAT-C06** | *FACT vs HYPOTHESIS Separation* | Inspect findings for diagnostic query. | Factual observations labeled `FACT`; delay reasons labeled `HYPOTHESIS`. | Findings container screenshot | `[ ] PENDING` |
| **UAT-C07** | *Evidence-Backed Actions* | Inspect recommendations on deteriorating KPI. | Displays actionable cards with assigned Role, Follow-up KPI, and Guardrail KPIs. | Action card screenshot | `[ ] PENDING` |
| **UAT-C08** | *Rolling & Calendar Periods (M5)* | Select `Complete Month over Month` preset. | Clamps to first and last days of prior complete month; computes baseline delta. | Period badge screenshot | `[ ] PENDING` |
| **UAT-C09** | *Missing Baseline Disclosure* | Query period where preceding baseline has 0 rows. | Displays limitation card `[NO_BASELINE_DATA]` without inventing 0. | Limitation badge screenshot | `[ ] PENDING` |
| **UAT-C10** | *Data Freshness Warning* | Inspect freshness banner when ingestion failure exists. | Displays `Data Staleness Alert` banner. | Warning banner screenshot | `[ ] PENDING` |
| **UAT-C11** | *Unsupported Request Handling* | Enter arbitrary query: `"Predict stock price tomorrow"`. | System responds with clarification request; directs to local controls. | Chat clarification message | `[ ] PENDING` |
| **UAT-C12** | *Clear Conversation Reset* | Click `Clear conversation`. | Chat transcript resets; token expenditure counter preserved. | Post-clear screenshot | `[ ] PENDING` |
| **UAT-C13** | *M8 Saved History Preservation* | Refresh page after clearing chat. | Pre-existing M8 saved insights remain visible and unchanged. | M8 card screenshot | `[ ] PENDING` |

---

## 3. Human Operator Sign-Off Record

> [!IMPORTANT]
> In accordance with project policy, automated regression testing alone **cannot** mark user acceptance complete.  
> The operator must execute or review the steps above and physically sign off below.

- **Operator Name:** __________________________________
- **Review Date:** ____________________________________
- **Workstation OS / Browser:** ________________________
- **Overall Verdict:** `[ ] PASS   [ ] PASS WITH FINDINGS   [ ] FAIL`
- **Operator Signature:** _____________________________
