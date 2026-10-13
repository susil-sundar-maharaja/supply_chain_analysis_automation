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
- M7 - Streamlit Dashboard: complete; seven functional pages and an AI Insights placeholder.
- M8 - AI Insights: next; not started.
- M9 - End-to-End Automation and M10 - Hardening & Interview Demo: not started.

M1-M5 implement the project foundation, PostgreSQL schema, monitored-folder ingestion, deterministic ETL/data quality, and normalized relational loading. M5 consumes the validated `ETLResult` directly and loads 12 analytics tables through PostgreSQL COPY, transaction-scoped temporary tables, and set-based merges with atomicity, reconciliation, and successful-run idempotency. M6 provides 20 canonical KPIs through PostgreSQL-side aggregation, four analytical views, and a typed query service for filters, trends, supported breakdowns, and period comparisons. M7 presents those M6 results through Streamlit; AI insights and full end-to-end orchestration remain future work.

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
  -> future M8 Groq AI insights
```

These implemented components are not yet connected by the full M9 automation workflow; M10 hardening and demo work also remain future milestones. PostgreSQL uses the `ops` schema for ingestion and data-quality traceability and the `analytics` schema for normalized manufacturing supply-chain records. Application objects are schema-qualified; Alembic keeps its version table in `public`.

## Dashboard

The eight navigation entries are Executive Overview, Manufacturing, Inventory, Delivery & Freight, Customer & Product, Data Quality, AI Insights, and Run History. Seven pages are functional; AI Insights is an M8 placeholder. M7 reads M6 `KPIService` results for business KPIs and uses read-only PostgreSQL queries for operational evidence.

```powershell
.\.venv\Scripts\python.exe -m streamlit run src/supply_chain_analytics/dashboard/app.py
```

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
