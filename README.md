# Supply Chain Analysis Automation

SQLite-first, single-user B2B manufacturing analytics. Drop a CSV into `data/inbox/`:
folder intake → immutable raw archive → bounded ETL/DQ → atomic loading of twelve
business tables → twenty KPIs → eight Streamlit pages → optional Groq insights
and saved generation history. Unsafe rows are quarantined with evidence.

The [PRD](B2B_Manufacturing_Supply_Chain_Automation_PRD.md),
[architecture](ARCHITECTURE.md), [rules](RULES.md), [dashboard design](DESIGN.md)
and [current milestone results](BATCH_OPTIMIZATION_PLAN.md) define the contracts.
M1–M10 historical PostgreSQL results are retained below. S5-F2 makes SQLite the
local application default; S6 100K resource verification is a separate gate.

## Setup and first-time initialization

Use Python 3.12 on Linux or Windows. No PostgreSQL server, service, port,
database account or password is needed. SQLite is supplied by Python; existing
SQLAlchemy/psycopg dependencies remain installed for retained rollback code.

Linux:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
cp -n .env.example .env
.venv/bin/python -m supply_chain_analytics.sqlite_ops.configuration initialize
.venv/bin/python -m supply_chain_analytics.sqlite_ops.configuration check
```

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m supply_chain_analytics.sqlite_ops.configuration initialize
.\.venv\Scripts\python.exe -m supply_chain_analytics.sqlite_ops.configuration check
```

Run `initialize` **once, only for a new database**. It creates a private state
parent, exclusively creates the schema, and activates WAL under the worker lease.
It refuses existing files; application startup never creates, replaces or migrates
a database. If a previously used database is missing, check the configured path
and restore a verified backup into new storage instead of initializing empty data.
Missing, damaged, foreign or incompatible storage fails closed with operator guidance.
No setup/reset command deletes business data.

Defaults are `<home>/SupplyChainAnalytics/database/application.sqlite` and a
separate `<home>/SupplyChainAnalyticsScratch` workspace. The state parent must
have an existing trusted local parent. Existing unsafe permissions are rejected;
they are never silently changed. Keep database storage local, private and separate
from inbox/archive/rejected and scratch directories. Do not use shared or network
filesystems. The database directory contains only its database and SQLite sidecars.

For custom locations set absolute `SCA_SQLITE_PATH`, `SCA_SQLITE_ROOT`,
`SCA_SQLITE_SCRATCH_ROOT` and matching `ETL_SCRATCH_FOLDER` in `.env`; both
processes must use the same settings. `SCA_SQLITE_JOURNAL_MODE=WAL` is required
for automation. Relative intake/archive/rejected/log paths resolve from the project
root. New archive/rejected locations are secured; existing insecure locations fail
closed. Keep `.env` private and never commit it.

## Start and use the application

In separate terminals, using the project venv:

```sh
.venv/bin/python -m supply_chain_analytics.ingestion.folder_watcher
.venv/bin/python -m streamlit run src/supply_chain_analytics/dashboard/app.py
```

On Windows replace `.venv/bin/python` with `.\.venv\Scripts\python.exe`.
Drop a CSV directly into the configured inbox. Startup scans recover files that
arrived while offline; bounded queues coordinate intake and processing. One worker
owns the database through an OS lease; a second worker is refused. WAL/FULL
transactions protect durable evidence and atomic business loads. The 5,000-row
source ceiling, 128-row internal processing limit, global DQ rules, checkpoint
hashes, replay identity and restart recovery remain unchanged. Missing or mismatched
checkpoints and ambiguous AI requests require manual recovery.

Navigate Executive Overview, Manufacturing, Inventory, Delivery & Freight,
Customer & Product, Data Quality, AI Insights and Run History. SQLite reads use a
validated snapshot per render, bypassing PostgreSQL TTL caches; **Refresh data**
shows newly committed state. Dashboard reads never ingest the raw CSV or calculate
independent business formulas.

`AUTOMATIC_AI_GENERATION=false` is the default. Configure a private `GROQ_API_KEY`
only when generation is wanted. Manual **Generate Insights** and optional automatic
generation reuse the bounded M8 evidence/validation service and save history in
SQLite. Refresh does not call Groq. Saved matching successes are reused; ambiguous
provider outcomes are not automatically replayed. Analytics remain valid when AI
is unavailable. Groq `openai/gpt-oss-20b` is advisory and cannot alter business data.

Stop both processes with Ctrl+C. Restart with the same commands and paths; do not
rerun initialization. Repeated content creates a duplicate receipt without a second
business load. Preserve the immutable raw archives for audit and recovery.

## Backup, restore and rollback

Use the existing verified Python APIs `sqlite_ops.backup.create_backup(worker,
backup_root)` while holding `SQLiteWorker(configured_store(settings), settings)`.
Use a separate private backup directory outside the database/scratch directories.
The artifact contains a consistent standalone SQLite snapshot and checksum
manifest; the audit verifies referenced raw archives and checkpoints. Keep the
immutable raw archives separately: the database backup does not bundle them.

Stop the watcher before restore. `sqlite_ops.backup.restore_backup(artifact_dir,
target_store, target_settings)` exclusively creates a **new** database in an empty
private database directory and validates schema, checksums, archives and checkpoint
replay. Set target scratch configuration to match `target_settings`, preserve the
archive paths, then point both processes at the restored location. The worker
activates WAL on restart before dashboard reads. Never copy a live database file
alone or delete its WAL/SHM files. Do not overwrite the existing database for reset;
choose a new explicit storage location and retain the prior database and archives.

PostgreSQL modules, migrations and tests remain as rollback reference. Neither
`DATABASE_URL` nor old `SCA_DASHBOARD_BACKEND=postgresql` selects PostgreSQL.
Only an explicit `SCA_BACKEND=postgresql` selects the retained legacy application
path. This is an operator rollback decision, not normal setup. After SQLite has
accepted new records, rollback also needs a reviewed archive replay or data-transfer
plan; switching the setting alone does not transfer those records.

## Verification and limits

Small disposable SQLite acceptance covers the full pipeline, all pages/KPIs,
initialization, restart, duplicates, dashboard refresh, backup/restore and mocked
AI. PostgreSQL connections and real Groq inference are prohibited for S5-F2.
See the current plan for exact commands, counts and outcomes. Focused tests run
before one broader offline regression; legacy PostgreSQL integration tests and
Alembic/smoke commands are outside this SQLite acceptance.

The 100K dataset, Windows execution, live-provider behavior, cloud deployment,
multi-user operation and laptop resource measurements are not verified by this
cutover. S6 requires separate authorization. The existing quarantine-denominator
business-policy question remains open; no business formula or DQ rule changed.

## Historical PostgreSQL M10 Performance and Reliability

On the local 8 GB Windows laptop, M10-A2 processed **100,000 source rows** against isolated PostgreSQL: **98,000 accepted**, **2,000 exact duplicates removed**, and **443,644 relational rows loaded** in **46.50 seconds**. Peak Python private memory was **1.350 GiB**; minimum available system RAM was **1.619 GiB**. All three provisional benchmark targets passed without production optimization. These are measured results, not service-level guarantees. The four individual opt-in 100K tests were not all rerun at the final project head.

M10 hardening restricted Windows ACLs on `.env`, archive, and rejected-data paths; rejected-file moves retain the destination's restricted permission inheritance. The ACL backup is local and Git-ignored. Credentials stay in environment-based settings; database queries use bound parameters. Deterministic DQ, checkpoint identity and archive verification, transactional loading, duplicate protection, startup recovery, and advisory locking protect the data path. A complete M9 database backup was verified by an isolated restore and retained. Ambiguous Groq requests require manual review; AI cannot change authoritative data.

## Historical PostgreSQL Two-Month Interview Demo

The local ignored files `.tmp/m10_c2/staging/demo-2026-07.csv` and `.tmp/m10_c2/staging/demo-2026-08.csv` use the approved 69-column manufacturing schema. They contain **4,000** and **4,001** source rows, respectively. Their SHA-256 checksums are `37324653a6cd782724401bc915295fd70faad60c0ccde714e0ac34e937d643e8` and `b45af2c15104b296cd4304df7caf084c7fa9855554d180b4d4042b7c1c987f55`. These files, their test manifest, and the ownership/reset evidence are **not tracked by Git and will not appear on another computer after cloning**. Do not ingest the issue manifest as business data. Preserve the original CSVs for repeated demonstrations.

M10-C2 tested the actual watcher and M9 worker with the supported polling observer on an isolated demo database. July accepted **3,998** rows, removed **2** duplicates, and reached `COMPLETED` in **23.14 seconds**; August accepted **3,999**, removed **2**, and reached `COMPLETED` in **23.86 seconds**. Neither run quarantined a row. July remained in PostgreSQL after August ingestion. All twenty M6 KPI results matched tested July, August, and combined date ranges, and all eight dashboard pages rendered. Date-scope renders took approximately **1.45-1.55 seconds** locally; these are observations, not response-time guarantees. A native-observer drop immediately after startup did not register in this test; the supported polling setting processed both files.

Use the dashboard's **Date range** control and **Apply** to select `2026-07-01` through `2026-07-31`, `2026-08-01` through `2026-08-31`, or `2026-07-01` through `2026-08-31`. After August ingestion, click **Refresh data** if the prior result is cached. August's 31-day KPI-card comparison uses the equal-length July 1-31 period where that comparison is supported. Each KPI keeps its own authoritative business date: for example, service uses promised delivery, production attainment uses actual completion, freight uses pickup, and inventory uses `order_date_proxy`, which is not an inventory snapshot date. Data Quality shows latest-run evidence rather than a combined monthly DQ report. Run History showed both runs during verification; the disposable database was reset afterward. The dashboard has no dedicated calendar-month selector, Last 30/60 Days presets, or universal month-over-month control. Deleting a source CSV does not delete records already loaded into PostgreSQL.

### Historical PostgreSQL operator setup (rollback reference only)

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

### Historical interview walkthrough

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
