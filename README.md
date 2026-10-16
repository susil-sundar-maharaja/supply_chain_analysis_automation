# Supply Chain Analysis Automation

Folder-only B2B manufacturing analytics project. A user drops a CSV into `data/inbox/`; the implemented intake stage detects and stabilizes it, validates file-level requirements, calculates SHA-256, prevents duplicate ingestion, archives the immutable source, and registers an ingestion run for downstream processing.

The canonical product and implementation specification is [B2B_Manufacturing_Supply_Chain_Automation_PRD.md](B2B_Manufacturing_Supply_Chain_Automation_PRD.md). It defines the final ten-milestone roadmap.

## Documentation

- [Product Requirements](B2B_Manufacturing_Supply_Chain_Automation_PRD.md)
- [Architecture](ARCHITECTURE.md)
- [Engineering Rules](RULES.md)
- [Dashboard Design System](DESIGN.md)
- [Agent Operating Contract](AGENTS.md)
- [Milestone History](MILESTONES.md)

## Current Status

- M1 - Project Foundation: complete.
- M2 - Database Schema: complete.
- M3 - Folder Ingestion: complete.
- M4 - ETL and Data Quality: complete.
- M5 - PostgreSQL Data Loading: complete.
- M6 - KPI Engine: complete; 20 canonical KPIs and four PostgreSQL analytical views.
- M7 - Streamlit Dashboard: complete; seven analytical and operational pages.
- M8 - AI Insights: complete; manual generation, structured Groq codes, and a functional eighth page.
- M9 - End-to-End Automation: next; not started. M10 - Hardening & Interview Demo: future.

M1-M5 implement the project foundation, PostgreSQL schema, monitored-folder ingestion, deterministic ETL/data quality, and normalized relational loading. M5 consumes the validated `ETLResult` directly and loads 12 analytics tables through PostgreSQL COPY, transaction-scoped temporary tables, and set-based merges with atomicity, reconciliation, and successful-run idempotency. M6 provides 20 canonical KPIs through PostgreSQL-side aggregation, four analytical views, and a typed query service for filters, trends, supported breakdowns, and period comparisons. M7 presents those M6 results through Streamlit. M8 adds optional, manual advisory AI Insights; full end-to-end orchestration remains M9 work.

## Architecture

```text
data/inbox
  -> Folder Watcher
  -> Stable-file and file-level validation
  -> SHA-256 and idempotency
  -> Immutable raw archive
  -> Ingestion run registration
  -> ETL and Data Quality
  -> PostgreSQL relational loading
  -> M6 PostgreSQL KPI Engine
  -> M7 Streamlit dashboard
  -> manual M8 Generate Insights from saved M6 evidence
  -> Groq structured codes and evidence IDs
  -> Python validation, advisory rendering, and PostgreSQL persistence
  -> M8 AI Insights page
```

These implemented components are not yet connected by the full M9 automation workflow; M10 hardening and demo work also remain future milestones. PostgreSQL uses the `ops` schema for ingestion and data-quality traceability and the `analytics` schema for normalized manufacturing supply-chain records. Application objects are schema-qualified; Alembic keeps its version table in `public`.

## Dashboard

The eight navigation entries are Executive Overview, Manufacturing, Inventory, Delivery & Freight, Customer & Product, Data Quality, AI Insights, and Run History. All eight pages are functional. M7 reads M6 `KPIService` results for business KPIs and uses read-only PostgreSQL queries for operational evidence. M8's AI page uses its own supported filters and shows saved advisory findings with authoritative M6 evidence references.

```powershell
.\.venv\Scripts\python.exe -m streamlit run src/supply_chain_analytics/dashboard/app.py
```

## AI Insights

Configure `GROQ_API_KEY` privately in `.env` to enable generation. On the AI Insights page, choose supported filters for the latest eligible `ANALYTICS_READY` run, then click **Generate Insights**. Generation is manual; loading or refreshing the dashboard does not call Groq. A matching saved successful request is reused, while prior attempts remain in generation history. The ingestion run remains `ANALYTICS_READY` whether the separate AI generation is `PENDING`, `SUCCEEDED`, or `FAILED`.

Groq `openai/gpt-oss-20b` selects approved observation and uncertainty codes with evidence IDs under prompt `m8b-prompt-v5` and output schema `m8b-output-v3`. Python validates them, derives suggested checks, and renders advisory wording. The six categories are `executive_summary`, `positive_signals`, `risks`, `possible_drivers`, `recommended_checks`, and `data_quality_caveats`; only the executive summary is mandatory. KPI numbers, units, and date bases come from saved M6 evidence, not generated prose. The evidence is a cumulative analytical snapshot associated with a run and may include accepted data from earlier runs. Automated AI triggering and final ingestion-run transitions belong to M9.

## Setup

Requirements are Windows PowerShell, Python 3.12, and PostgreSQL for database-backed checks.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Edit `.env` locally and never commit it. `DATABASE_URL` is optional for settings loading but required for database operations. Relative data paths resolve from the project root.

## Folder Ingestion

Start the watcher after configuring PostgreSQL:

```powershell
.\.venv\Scripts\python.exe -m supply_chain_analytics.ingestion.folder_watcher
```

Place one CSV directly in `data/inbox/`. A stable valid file is archived under `data/archive/YYYY/MM` and registered as `RECEIVED`. Identical later content is registered as `DUPLICATE` without a second canonical archive. Invalid file-level input moves to `data/rejected/` with a reason sidecar; recoverable technical failures remain available for restart recovery.

## Verification

PostgreSQL-backed integration tests, the Alembic check, and the database smoke test require a running and correctly configured local PostgreSQL instance. `pip check` and database-independent unit tests do not require PostgreSQL.

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe -m supply_chain_analytics.database.smoke_test
.\.venv\Scripts\python.exe -m pip check
```

M8 final acceptance included a successful live Groq generation and populated desktop/mobile dashboard review; reload made no additional provider call. After removing 33 test-owned records, the normal regression returned **407 passed, 5 intentional skips, 0 failures**; focused AI integration returned **13 passed**. Alembic check, database smoke, and pip check passed. All 17 application tables were empty, four M6 views were preserved, and Alembic revision was `a91d6e4c2b8f`. The opt-in 100K tests were not rerun for this closeout.

## Repository Structure

```text
src/supply_chain_analytics/  application package
tests/                       unit and PostgreSQL integration tests
scripts/                     synthetic dataset generator
data/inbox/                  monitored input
data/archive/                immutable accepted raw files
data/rejected/               rejected files and reason sidecars
data/sample/                 local synthetic dataset and test oracle
logs/                        local application logs
```
