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
- M10 - Hardening & Interview Demo: local technical and documentation verification complete; operational acceptance awaits an operator's execution and review of the written setup/reset guide. Google Meet rehearsal deferred and untested.

M1-M5 implement the project foundation, PostgreSQL schema, monitored-folder ingestion, deterministic ETL/data quality, and normalized relational loading. M5 consumes the validated `ETLResult` directly and loads 12 analytics tables through PostgreSQL COPY, transaction-scoped temporary tables, and set-based merges with atomicity, reconciliation, and successful-run idempotency. M6 provides 20 canonical KPIs through PostgreSQL-side aggregation, four analytical views, and a typed query service for filters, trends, supported breakdowns, and period comparisons. M7 presents those M6 results through Streamlit. M8 adds advisory AI Insights and manual generation through Groq `openai/gpt-oss-20b`. M9 adds durable M4 checkpoints, a bounded orchestration worker, PostgreSQL advisory locking, startup recovery, and optional automatic M8 generation. M10 verified local performance, Windows hardening, and a two-month demo against isolated PostgreSQL 18.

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

The worker sweeps incomplete persisted runs on startup, uses PostgreSQL advisory locking, and stops if it loses lock ownership. M4 reconstruction verifies archive integrity, transformation/settings identity, accepted rows, DQ evidence, and counts before M5 loading; missing or mismatched checkpoints require manual recovery. Repeated processing does not duplicate DQ evidence or a successful M5 load. PostgreSQL uses `ops` for ingestion, DQ, AI history, and `ops.etl_checkpoints`; `analytics` holds normalized manufacturing records. Alembic keeps its version table in `public`.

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

## M10 Performance and Reliability

On the local 8 GB Windows laptop, M10-A2 processed **100,000 source rows** against isolated PostgreSQL: **98,000 accepted**, **2,000 exact duplicates removed**, and **443,644 relational rows loaded** in **46.50 seconds**. Peak Python private memory was **1.350 GiB**; minimum available system RAM was **1.619 GiB**. All three provisional benchmark targets passed without production optimization. These are measured results, not service-level guarantees. The four individual opt-in 100K tests were not all rerun at the final project head.

M10 hardening restricted Windows ACLs on `.env`, archive, and rejected-data paths; rejected-file moves retain the destination's restricted permission inheritance. The ACL backup is local and Git-ignored. Credentials stay in environment-based settings; database queries use bound parameters. Deterministic DQ, checkpoint identity and archive verification, transactional loading, duplicate protection, startup recovery, and advisory locking protect the data path. A complete M9 database backup was verified by an isolated restore and retained. Ambiguous Groq requests require manual review; AI cannot change authoritative data.

## Two-Month Interview Demo

The local ignored files `.tmp/m10_c2/staging/demo-2026-07.csv` and `.tmp/m10_c2/staging/demo-2026-08.csv` use the approved 69-column manufacturing schema. They contain **4,000** and **4,001** source rows, respectively. Their SHA-256 checksums are `37324653a6cd782724401bc915295fd70faad60c0ccde714e0ac34e937d643e8` and `b45af2c15104b296cd4304df7caf084c7fa9855554d180b4d4042b7c1c987f55`. These files, their test manifest, and the ownership/reset evidence are **not tracked by Git and will not appear on another computer after cloning**. Do not ingest the issue manifest as business data. Preserve the original CSVs for repeated demonstrations.

M10-C2 tested the actual watcher and M9 worker with the supported polling observer on an isolated demo database. July accepted **3,998** rows, removed **2** duplicates, and reached `COMPLETED` in **23.14 seconds**; August accepted **3,999**, removed **2**, and reached `COMPLETED` in **23.86 seconds**. Neither run quarantined a row. July remained in PostgreSQL after August ingestion. All twenty M6 KPI results matched tested July, August, and combined date ranges, and all eight dashboard pages rendered. Date-scope renders took approximately **1.45-1.55 seconds** locally; these are observations, not response-time guarantees. A native-observer drop immediately after startup did not register in this test; the supported polling setting processed both files.

Use the dashboard's **Date range** control and **Apply** to select `2026-07-01` through `2026-07-31`, `2026-08-01` through `2026-08-31`, or `2026-07-01` through `2026-08-31`. After August ingestion, click **Refresh data** if the prior result is cached. August's 31-day KPI-card comparison uses the equal-length July 1-31 period where that comparison is supported. Each KPI keeps its own authoritative business date: for example, service uses promised delivery, production attainment uses actual completion, freight uses pickup, and inventory uses `order_date_proxy`, which is not an inventory snapshot date. Data Quality shows latest-run evidence rather than a combined monthly DQ report. Run History showed both runs during verification; the disposable database was reset afterward. The dashboard has no dedicated calendar-month selector, Last 30/60 Days presets, or universal month-over-month control. Deleting a source CSV does not delete records already loaded into PostgreSQL.

### Operator setup on this Windows laptop

1. Close unnecessary applications and check Task Manager. Aim for at least **2 GiB available RAM** before starting; if below **1.5 GiB**, stop. Use only a disposable local PostgreSQL 18 cluster on `127.0.0.1:55432`, database `demo_m10_c2`, with a separate data directory under `.tmp/m10_c2/pgdata`. The previous M10-C2 cluster was removed after verification. Never use the primary database on port 5432.
2. If the demo data directory does not exist, initialize a new cluster with local password authentication, start it bound to loopback on port 55432, and create the empty `demo_m10_c2` database. Verify `current_database()`, `inet_server_port()`, and `current_setting('data_directory')` before migration or ingestion. Do not initialize over an existing cluster or a database containing unrelated records. For this laptop's PostgreSQL installation, the commands below prompt for a password without recording one in the guide:

   ```powershell
   $demoRoot = (Resolve-Path '.tmp\m10_c2').Path
   $pgBin = 'E:\Tools\PostgreSQL_new\bin'
   & "$pgBin\initdb.exe" -D "$demoRoot\pgdata" -U demo_admin -A scram-sha-256 -W
   & "$pgBin\pg_ctl.exe" -D "$demoRoot\pgdata" -o '-h 127.0.0.1 -p 55432' -l "$demoRoot\postgres.log" start
   & "$pgBin\createdb.exe" -h 127.0.0.1 -p 55432 -U demo_admin -W demo_m10_c2
   & "$pgBin\psql.exe" -h 127.0.0.1 -p 55432 -U demo_admin -W -d demo_m10_c2 -Atc "SELECT current_database(), inet_server_port(), current_setting('data_directory')"
   ```

   Set `DATABASE_URL` privately for this isolated database in each application shell; never paste its value into documentation or logs. Apply the existing migration with `.\.venv\Scripts\python.exe -m alembic upgrade d4f82c9a17b3` and confirm the head is `d4f82c9a17b3`.
3. In both application shells, point `INPUT_FOLDER`, `ARCHIVE_FOLDER`, and `REJECTED_FOLDER` at the separate `.tmp/m10_c2/inbox`, `archive`, and `rejected` directories. Create these three directories if absent and restrict their Windows access to the demo operator. Set `FOLDER_WATCHER_USE_POLLING=true` and `AUTOMATIC_AI_GENERATION=false`; leave Groq generation unused. Start the watcher and dashboard using the commands below, then confirm the dashboard loads and no CSV has been ingested yet.

   ```powershell
   .\.venv\Scripts\python.exe -m supply_chain_analytics.ingestion.folder_watcher
   .\.venv\Scripts\python.exe -m streamlit run src/supply_chain_analytics/dashboard/app.py
   ```

   Run these in separate shells with the same verified isolated settings. The dashboard prints its local URL. Keep the original monthly CSVs in staging and copy July, then August, into the isolated inbox only when presenting. Wait for each run's `COMPLETED` status before moving to the next step.

### Interview walkthrough

1. **30-second introduction:** “I built a local manufacturing supply-chain analytics pipeline. A CSV dropped into a monitored folder is validated, archived, cleaned, and loaded into PostgreSQL; twenty tested KPIs feed a Streamlit dashboard. Optional AI insights use bounded KPI evidence and cannot change the data.”
2. Explain the business problem: manufacturing teams need consistent order, production, inventory, delivery, and freight visibility despite dirty operational files. Point to the flow: CSV → M3 intake/archive → M4 ETL/DQ and durable checkpoint → M5 PostgreSQL → M6 KPI service → M7 dashboard; M9 coordinates it, and M8 AI is optional.
3. Copy the July CSV into the isolated inbox, wait for `COMPLETED`, select July 1-31, and show Executive Overview plus one production, inventory, or delivery KPI. Explain the metric's date basis and denominator rather than inventing business impact.
4. Copy August, wait for its separate `COMPLETED` run, refresh the dashboard, show August 1-31, then revisit July to prove retention. Select July 1-August 31 for combined reporting and show August's supported equal-length comparison with July on a KPI card and the two monthly trend points.
5. Open Run History for both completed runs and Data Quality for the latest-run evidence. Explain exact-duplicate removal, advisory outlier flags, quarantine for unsafe rows, transactional loads, checkpoint-aware restart recovery, and database/advisory-lock idempotency. Note that the raw archive is immutable and the test manifest is only an oracle.
6. On AI Insights, explain that manual generation is optional, Groq selects structured codes and evidence IDs, Python validates and renders advisory wording, and M6 remains authoritative. Do not click **Generate Insights** in the demo unless a live provider call has been separately approved. Close with the measured 100K result above and the value of repeatable, auditable reporting; make no unsupported cost-saving or forecasting claims.

### Google Meet rehearsal and safe shutdown

**GOOGLE MEET REHEARSAL PENDING — deferred by the project owner and not tested.** M10-C2 observed about **1.59 GiB available RAM** with a browser, dashboard, and PostgreSQL open, before Meet; screen-sharing performance on the 8 GB laptop is unknown. When the owner chooses to rehearse, join Meet in one browser, share the dashboard screen, follow the walkthrough, and watch Task Manager's available RAM plus dashboard, CSV-ingestion, and screen-share responsiveness. Stop if the laptop freezes or develops serious lag. After presenting, stop the watcher and Streamlit cleanly with Ctrl+C in their respective shells; stop only the identity-verified disposable PostgreSQL cluster after cleanup.

### Demo data reset

Before deleting anything, stop the watcher and verify the isolated database name, `127.0.0.1:55432` port, data directory, migration `d4f82c9a17b3`, no active worker advisory lock, and baseline table counts. The local ignored `.tmp/m10_c2/staging/test_manifest.json` records both CSV SHA-256 checksums and expected DQ/reconciliation results. The local ignored `.tmp/m10_c2/reset_demo.py` is specific to these two files: it verifies the two completed run IDs, file IDs, M4 checkpoint IDs, DQ IDs, exact ownership of all analytical rows, archive paths/checksums, and absence of unrelated rows before a reverse-FK-order transactional cleanup. On the exact isolated cluster with no unrelated data, run `.\.venv\Scripts\python.exe .tmp\m10_c2\reset_demo.py 2026-07 2026-08`; it fails closed when ownership is unclear. Inspect its generated `reset_manifest_07-08.json` and verify all 18 application tables return to their original zero-row baseline. The helper removes only the two checksum-verified, test-owned archives after the database transaction succeeds. Stop/remove only the identity-verified disposable cluster; retain both staged CSVs. If ownership, archive integrity, or baseline is unclear, stop without deletion; never use broad `TRUNCATE` or a general delete against a database with business records. These ignored local helpers and manifests must be transferred separately for another computer; a fresh clone alone does not reproduce this demo dataset or reset evidence.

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
