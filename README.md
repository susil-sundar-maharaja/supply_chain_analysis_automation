# Supply Chain Analysis Automation

Folder-only B2B manufacturing analytics project. A user drops a CSV into `data/inbox/`; the watcher detects it, M3 validates and archives it, and the M9 worker processes its persisted run through ETL/DQ, transactional loading, KPI readiness, and optional AI insights.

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
- M9 - End-to-End Automation: complete.
- M10 - Hardening & Interview Demo: next; not started.

M1-M5 implement the project foundation, PostgreSQL schema, monitored-folder ingestion, deterministic ETL/data quality, and normalized relational loading. M5 consumes the validated `ETLResult` directly and loads 12 analytics tables through PostgreSQL COPY, transaction-scoped temporary tables, and set-based merges with atomicity, reconciliation, and successful-run idempotency. M6 provides 20 canonical KPIs through PostgreSQL-side aggregation, four analytical views, and a typed query service for filters, trends, supported breakdowns, and period comparisons. M7 presents those M6 results through Streamlit. M8 adds advisory AI Insights and manual generation. M9 adds durable M4 checkpoints, a bounded orchestration worker, startup recovery, and optional automatic M8 generation.

## Architecture

```text
data/inbox
  -> Folder Watcher
  -> Stable-file and file-level validation
  -> SHA-256 and idempotency
  -> Immutable raw archive
  -> Persisted ingestion run ID to bounded M9 worker
  -> M4 ETL/DQ and durable checkpoint
  -> M5 transactional PostgreSQL relational loading
  -> M6 KPI readiness and query service
  -> Optional automatic M8 AI generation (disabled by default)
  -> Final ingestion-run status
  -> Existing M7 Streamlit dashboard and manual M8 Generate Insights
```

The worker sweeps incomplete persisted runs on startup, uses PostgreSQL advisory locking, and stops if it loses lock ownership. M4 reconstruction verifies archive integrity, transformation/settings identity, accepted rows, DQ evidence, and counts before M5 loading; missing or mismatched checkpoints require manual recovery. Repeated processing does not duplicate DQ evidence or a successful M5 load. PostgreSQL uses `ops` for ingestion, DQ, AI history, and `ops.etl_checkpoints`; `analytics` holds normalized manufacturing records. Alembic keeps its version table in `public`. M10 hardening and demo work remain next.

## Dashboard

The eight navigation entries are Executive Overview, Manufacturing, Inventory, Delivery & Freight, Customer & Product, Data Quality, AI Insights, and Run History. All eight pages are functional. M7 reads M6 `KPIService` results for business KPIs and uses read-only PostgreSQL queries for operational evidence. M8's AI page uses its own supported filters and shows saved advisory findings with authoritative M6 evidence references.

```powershell
.\.venv\Scripts\python.exe -m streamlit run src/supply_chain_analytics/dashboard/app.py
```

## AI Insights

Configure `GROQ_API_KEY` privately in `.env` to enable generation. `AUTOMATIC_AI_GENERATION` defaults to disabled. On the AI Insights page, choose supported filters for the latest eligible run (`ANALYTICS_READY`, `AI_PENDING`, or `COMPLETED`), then click **Generate Insights** for manual generation. Loading or refreshing the dashboard does not call Groq. A matching saved successful request is reused, while prior attempts remain in generation history. Automatic generation, when enabled, uses the same M8 service. A loaded run may progress through `ANALYTICS_READY`, `AI_PENDING`, and `COMPLETED`; AI generations separately use `PENDING`, `SUCCEEDED`, and `FAILED`. `COMPLETED` means processing ended, not necessarily AI success. Known AI failures remain visible; ambiguous provider outcomes require manual review and are not automatically replayed. Loaded analytics remain valid after AI failure.

Groq `openai/gpt-oss-20b` selects approved observation and uncertainty codes with evidence IDs under prompt `m8b-prompt-v5` and output schema `m8b-output-v3`. Python validates them, derives suggested checks, and renders advisory wording. The six categories are `executive_summary`, `positive_signals`, `risks`, `possible_drivers`, `recommended_checks`, and `data_quality_caveats`; only the executive summary is mandatory. KPI numbers, units, and date bases come from saved M6 evidence, not generated prose. The evidence is a cumulative analytical snapshot associated with a run and may include accepted data from earlier runs. M6 remains the KPI authority.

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

Place one CSV directly in `data/inbox/`. A stable valid file is archived under `data/archive/YYYY/MM` and initially registered as `RECEIVED`. Identical later content is registered as `DUPLICATE` without a second canonical archive. Invalid file-level input moves to `data/rejected/` with a reason sidecar; recoverable technical failures remain available for restart recovery.

The watcher passes newly persisted run IDs to the M9 worker. Startup recovery also scans incomplete folder runs. Runs with missing legacy checkpoints, changed archives or transformation output, or ambiguous AI outcomes require manual review rather than silent replay.

## Verification

PostgreSQL-backed integration tests, the Alembic check, and the database smoke test require a running and correctly configured local PostgreSQL instance. `pip check` and database-independent unit tests do not require PostgreSQL.

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe -m supply_chain_analytics.database.smoke_test
.\.venv\Scripts\python.exe -m pip check
```

M8 final acceptance included a successful live Groq generation and populated desktop/mobile dashboard review; reload made no additional provider call. After removing 33 test-owned records, the normal regression returned **407 passed, 5 intentional skips, 0 failures**; focused AI integration returned **13 passed**. Alembic check, database smoke, and pip check passed. All 17 application tables were empty, four M6 views were preserved, and Alembic revision was `a91d6e4c2b8f`. The opt-in 100K tests were not rerun for this closeout.

M9-C isolated regression returned **460 passed, 5 opt-in skips**; focused verification separately passed **97 tests**. Two older M8 integration modules were excluded from the current-schema regression and passed **13 tests separately** at their pinned `a91d6e4c2b8f` revision. M9-A1 migration `d4f82c9a17b3` created `ops.etl_checkpoints`; it was applied and verified on primary `supply_chain_analytics` after a complete backup and successful isolated restore. All four M6 views remained unchanged.

M9 primary acceptance used the native watcher: 3 source rows, 3 accepted, 0 quarantined, and 36 analytics rows loaded; all 6 KPI queries succeeded and the run finished `COMPLETED`. Restarting the worker added no duplicate records. Automatic AI was disabled, zero Groq calls occurred, and dashboard read-only checks passed. Cleanup removed 41 test-owned database rows and the verified test archive. All 18 application tables returned to the original zero-row baseline, the four M6 views and migration remained unchanged, PostgreSQL smoke passed, and the verified backup was retained. Live automatic Groq generation was not tested during primary acceptance.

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
