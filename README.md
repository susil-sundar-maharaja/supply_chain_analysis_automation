# Supply Chain Analysis Automation

SQLite-first, single-user B2B manufacturing analytics. Drop a CSV into `data/inbox/`:
folder intake → immutable raw archive → bounded ETL/DQ → atomic loading of twelve
business tables → twenty KPIs → eight Streamlit pages → optional Groq insights
and saved generation history. Unsafe rows are quarantined with evidence.

The [PRD](B2B_Manufacturing_Supply_Chain_Automation_PRD.md), [architecture](ARCHITECTURE.md)
and [dashboard design](DESIGN.md) define system contracts.
M1–M10 historical PostgreSQL results are retained below. S5-F2 makes SQLite the
local application default (baseline `eb9da9d`). Legacy S6 records 100K output
verification but partial acceptance; full processor replay and unfinished-boundary
crash/recovery remain open. S6-O1 is closed.

P0-CUTOVER is complete (live cutover advisor PASS; 56 smoke and 12 integration
tests). CHATBOT-M1 through CHATBOT-M5 are complete (retained advisor PASS across all stages).
Chatbot status (2026-11-17): P0-CUTOVER, CHATBOT-M1..M5, AGENT-M1..M9 (CHATBOT-M5H + former M6) and AGENT-FIX-P0, P1, P1B, P2A, P2B, P2C, P2D are complete. DASH-M1 (monthly freight spend chart) and QUOTE-M1 (synthetic quotation generator, done before QUOTE-M0 at operator request) are complete (2026-11-17); QUOTE-M0 quotation docs review is complete (2026-11-17). QUOTE-M2 quotation intake (SQLite revision 2) is complete (2026-11-17); QUOTE-M3 (quoted rate in carrier answers) and FINAL-FIX are complete (2026-11-18). No next milestone approved. Normal live Groq dispatch remains disabled. Requirements: PRD §16.2–§16.5. The 15 GiB cutover
admission policy applies to future cutover operations, not normal startup.

## Setup and first-time initialization

Use Python 3.12 on Linux or Windows. No PostgreSQL server, service, port,
database account or password is needed. SQLite is supplied by Python. This candidate has completed the reported P0-PG2
PostgreSQL retirement; inspect current packaging for the actual dependency set.
Reproduce the native identity runtime versions before checkpoint-sensitive work.

Linux:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
cp -n .env.example .env
```

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

No database setup command is needed. When the database file does not exist, the
folder watcher or the dashboard (whichever starts first) creates a new empty database:
a private state parent, the exclusive schema and WAL, under a short creation lock and
the worker lease, so both cannot create it at once. It is never created over existing
files: a non-empty database folder or a stale worker binding is refused, and startup
never replaces, repairs or migrates a database. The optional explicit commands
`python -m supply_chain_analytics.sqlite_ops.configuration initialize` (new database
only) and `... configuration check` remain. If a previously used database is missing,
stop both processes and restore a verified backup instead of letting empty data be created.
Missing, damaged, foreign or incompatible storage fails closed with operator guidance.
No setup/reset command deletes business data.

**Sample data on first start (DEMO-M2).** When storage is empty, the watcher copies
`data/sample/manufacturing_supply_chain_100k.csv` into `data/inbox/` and the
`data/quotes/sample/*.xlsx` quotations into `data/quotes/inbox/` before it starts
scanning, then records `storage/sample-data-seeded` so this happens only once. Normal
ingestion loads the copies (the 100K file takes several minutes the first time; later
starts are instant). Sample files are only copied; the issue manifests are never copied.
Deleting `storage/` for a full reset seeds again (deleting only the database file does not). Set `SAMPLE_DATA_ON_FIRST_START=false`
for an empty start. The sample CSV is git-ignored; on a fresh clone generate it with
`python scripts/generate_manufacturing_supply_chain_dataset.py --output data/sample/manufacturing_supply_chain_100k.csv` (otherwise the watcher
logs a warning and starts empty).

Defaults are `<project>/storage/database/application.sqlite` and a separate
`<project>/storage/scratch` workspace (`storage/` is git-ignored). The state parent must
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

## Linux Mint XFCE: one-click dashboard

**Machine-specific record (2026-10-29):** the application/menu icon **Supply Chain
Analytics** and its Desktop shortcut were installed and verified for this checkout.
Launcher implementation remains uncommitted; a fresh checkout does not imply
those local shortcuts are installed. Open the icon (double-click on the Desktop with the
usual XFCE mouse settings). No terminal, PostgreSQL, database credentials, login
service or repeated setup is required. The shortcut selects this project's
`.venv/bin/python` automatically; keep the project and virtual environment at their
installed locations. On another checkout, the explicit installer is
`python scripts/launch_dashboard.py --install`; reinstall after moving the project.
The installer preserves a differing existing shortcut and adds no autostart entry.

**Recorded first-use state on 2026-10-29:** the configured default database was absent; this documentation task did not recheck or open it.
The first click shows a dialog with the exact configured path. Only for first-time
use, choose **Create new database** to explicitly run the existing secure initializer.
Cancel is the default. If data existed previously, cancel and recover the configured
path or restore a verified backup into new storage. Never create an empty replacement.
Missing, damaged, insecure or incompatible existing storage is never repaired,
replaced or migrated by this launcher. Initialization refuses every existing file.
No application database was initialized during installation or verification; tests
used exclusively new disposable storage. The local setup also secured the existing
intake directories to 0700 and `.env` to 0600, and removed group/other write access
from their three writable ancestor directories. File contents were preserved.
Normal launcher startup only verifies existing permissions; it never repairs them.

Each click reuses the running managed session and opens its loopback-only browser
URL. A kernel lock prevents duplicate sessions even with simultaneous clicks; the
port is selected automatically. Streamlit starts separately from folder ingestion,
so opening the dashboard does not wait for CSV processing or startup recovery.
The repository `.gitkeep` marker is ignored rather than treated as business input.
The sidebar refreshes recorded run status/counts every five seconds; **Refresh data**
refreshes charts and tables. Run History and Data Quality retain their existing
operational evidence. No percentage or estimated completion time is invented.
Automatic AI generation is disabled in the launcher session; manual generation is
optional and requires a configured provider key and an explicit user action.

Closing a browser tab leaves folder ingestion running independently. To exit fully,
use **Stop application** in the sidebar, or right-click the application menu item
and choose **Stop Supply Chain Analytics** where XFCE exposes desktop actions.
**Restart Supply Chain Analytics** stops the managed session and starts it again.
Shutdown lets current processing finish; it never force-kills a database transaction.
During shutdown, wait before clicking again. No managed background processes remain
after shutdown completes. A separately started worker holding this database's lease
is reused and shown as **external worker**; the launcher never stops that worker.
No launch occurs at boot or login.

Startup failures show a native dialog. Check the configured database, private
storage permissions and virtual environment; correct the cause and use Restart.
Browser-launch failure leaves the running dashboard available at the local URL
shown in the error. Lifecycle logs live in
`~/.local/state/sca-desktop-<checkout-id>/launcher.log` (three files, 256 KiB each).
Worker logs in its private `logs/` subdirectory retain existing redaction/rotation
(four files, 5 MB each). Permissions are owner-only; unbounded child console output
is discarded. No secrets or raw business payloads enter lifecycle logs.

Verification uses new private disposable storage, never the configured application
database. Daily desktop lifecycle is locally verified on Linux; the separate S6
100K/replay/crash-recovery acceptance and Windows/cloud gates remain open.

## Start and use the application

For manual development startup (the Linux desktop shortcut handles both processes),
use separate terminals with the project venv:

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
Customer & Product, Data Quality, AI Insights and Run History. Ordinary SQLite pages use a
validated snapshot per render, bypassing legacy PostgreSQL TTL caches; **Refresh data**
shows newly committed state. Dashboard reads never ingest the raw CSV or calculate
independent business formulas.

### Schema upgrade and transporter quotation intake (QUOTE-M2)

A database created before QUOTE-M2 is at schema revision 1 and is refused by this release until you upgrade it explicitly (never done at startup). Stop the watcher and dashboard, take a backup, then run once:

```sh
.venv/bin/python -m supply_chain_analytics.sqlite_ops.configuration upgrade
```

It applies revision 2 (five quotation tables) in one transaction, preserves existing rows, is refused while another worker holds the database, and reports "nothing to upgrade" when already current. A new database from `initialize` is already at revision 2.

Quotations are `.xlsx` files (one sheet, PRD §10.5) dropped into `data/quotes/inbox`; the folder watcher processes them (startup scan plus a 30-second sweep) and files move to `data/quotes/archive` or `data/quotes/rejected` with a `.reason.json` sidecar. Before first use make the quote parent folder not group-writable (the folder safety check refuses it otherwise):

```sh
chmod 755 data/quotes
```

With the watcher stopped you can process the inbox by hand or inspect results (both refuse to create or upgrade a database):

```sh
.venv/bin/python -m supply_chain_analytics.quotes.cli run-once
.venv/bin/python -m supply_chain_analytics.quotes.cli status [--limit N]
```

`run-once` exits 0 when every file reached a final state, 1 when something is left for retry, 2 when startup was refused (for example the watcher holds the database). `status` is read-only, needs no lease and may run while the watcher runs; it is the only place quarantined quote rows are shown (there is no quote dashboard page). Settings are `QUOTE_*` in `.env.example`.

### Permanent history and monthly intake — implemented

The durable database is permanent business/operational storage; scratch is a
separate disposable ETL workspace. Drop each new monthly CSV into the same inbox.
Valid new keys add history; source removal and process restart do not erase
accepted records. Out-of-order historical files can add valid earlier events.
Identical content creates a duplicate receipt; identical existing facts are no-ops.
Changed immutable facts or conflicting non-null master attributes fail closed;
monthly files are not replacement snapshots or a correction/upsert interface.
Keep immutable archives for audit and reviewed recovery. Capacity and query time
are finite; 3/6/12-month results require actual loaded coverage.

The current dashboard AI Insights page supports both manual M8 insight generation with saved
history and the conversational analytics backend delivered across CHATBOT-M1 through CHATBOT-M5
(20-KPI query engine, intent parser, carrier comparisons, KPI diagnosis recipes, and rolling/calendar periods).
AGENT-M1..AGENT-M9 and AGENT-FIX-P0..P2D delivered the LangGraph runtime agent harness (PRD §16.2–§16.5),
enforcing per-agent typed contracts, Planner NLU with name tokenization, code PlanValidator/Executor/EvidenceValidator,
code recipes, and detokenized final rendering under strict per-turn caps.

`AUTOMATIC_AI_GENERATION=false` is the default. Configure a private `GROQ_API_KEY`
only when generation is wanted. Manual **Generate Insights** and optional automatic
generation reuse the bounded M8 evidence/validation service and save history in
SQLite. Refresh does not call Groq. Saved matching successes are reused; ambiguous
provider outcomes are not automatically replayed. Analytics remain valid when AI
is unavailable. Groq `openai/gpt-oss-20b` is advisory and cannot alter business data.

### Chatbot audit log

The chatbot can write one privacy-safe JSONL record per turn (no question text,
names or raw LLM output). It is off by default.

- `CHATBOT_AUDIT_LOG_ENABLED=false` turns the audit file on or off.
- `CHATBOT_AUDIT_LOG_PATH` is optional; default `~/SupplyChainAnalytics/audit/chatbot_turns.jsonl`.
  It must be an absolute path without `..`, end in `.jsonl`, be inside your home folder,
  and be outside the project, data, log, SQLite and scratch folders.
- `CHATBOT_AUDIT_MAX_BYTES` is the maximum file size: default 10 MiB (10485760), allowed 1 MiB to 100 MiB.

When enabled, the file is created 0600 and links are refused. If a write fails,
that turn is still answered, then chat refuses later turns with "Chat is unavailable
because its audit log cannot be written. Local KPI controls remain available."
Restart after fixing the path.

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

**Mixed-history stores (D3-3).** Back up or restore a store that contains
historical P0-B checkpoints only with an explicit
`sqlite_ops.backup.HistoricalAudit(source_root, python_executable)` pointing at
the preserved, authenticated P0-B tree; omitting it fails closed with
`Historical verifier configuration required` whenever a historical-logic
checkpoint is referenced, so historical evidence is never validated by the
native algorithm. Interrupted backups may leave an orphan UUID directory with no
`manifest.json` — it is never a valid backup and can never be restored; delete
that single directory yourself and create a fresh backup. Interrupted restores
leave a refused target: restore never replaces an existing database path,
including a directory at that filename. The parent database directory must be
empty and private, so recovery is operator-controlled — stop all
workers, remove the incomplete database file (and any journal/WAL/SHM sidecars)
leaving the directory empty, then retry with the same verified artifact. Leftover
`historical-audit-<uuid>` scratch directories after a failed audit are inert;
later ingestion always creates fresh private scratch directories and never reuses
them. Native checkpoint rollback is not automatic: restoring a backup restores
snapshot-time checkpoint state only, and moving past it requires re-running ETL
from the immutable raw archives. Unfinished historical runs are never recovered
automatically by normal workers; the historical wrapper is audit-only. Historical
subprocess limits (128 IDs per batch, 5,000 actual rows and 180 seconds by
default, explicit ceilings of 100,000 aggregate rows and 1,800 seconds per child,
64-KiB records, no separate OS memory cap) and the >128 mocked-boundary caveat are
documented in `src/supply_chain_analytics/recovery/README.md`. The current native
logic digest is
`9f6b33802211ef2ebc0f20afcaf196d1bf8f0aaf16f6fab29264a13327e14ff1` (changed by schema revision 2, QUOTE-M2). Native checkpoints created before revision 2 are invalidated by this change; to continue past them, reprocess from the immutable raw archives into a fresh revision-2 database.

**Explicit historical audit limits (isolated P0 compatibility stage).** Use
`historical_v1.historical_audit_policy(max_source_rows=approved_rows,
subprocess_timeout=approved_seconds)` around synchronous backup/restore calls.
It reaches the backup audit and both restore audits without changing `backup.py`.
Direct historical API arguments override scope fields; omitted fields inherit the
scope, then defaults. Nested scopes restore prior limits, including on exceptions;
independent execution contexts remain isolated. Rows must be positive integers
up to 100,000; timeout must be positive and finite, at most 1,800 seconds. Booleans
and invalid types are rejected. The row allowance sums actual CSV records over
all selected runs **per child batch**, not per archive. Two 100K runs in one fixed
128-ID batch exceed the ceiling; no adaptive row-based batching or retries occur.
The child deadline is separate from snapshot-copy `timeout=` and gives no
whole-operation or memory guarantee. Larger limits still require explicit
workload authorization; this small-fixture stage does not authorize or establish
100K acceptance. See the [operator example and remaining restrictions](src/supply_chain_analytics/recovery/README.md#scoped-historical-audit-policy--2026-11-02).

**Historical rollback policy:** P0-PG2 retired PostgreSQL runtime paths in this isolated candidate. Preserve historical records; live cutover remains separately gated.

Historical PostgreSQL documentation and compatibility tests remain as records. Neither
`DATABASE_URL` nor old `SCA_DASHBOARD_BACKEND=postgresql` selects PostgreSQL.
This candidate no longer provides an operational PostgreSQL application path.
`SCA_BACKEND=postgresql` is a historical setting and must not be used as a
rollback procedure. Any rollback after SQLite accepted records requires a
separately reviewed archive replay or data-transfer plan.

## Verification and limits

Small disposable SQLite acceptance covers the full pipeline, all pages/KPIs,
initialization, restart, duplicates, dashboard refresh, backup/restore and mocked
AI. PostgreSQL connections and real Groq inference were prohibited for S5-F2.
See the historical plan for exact S5-F2 commands, counts and outcomes. For
P0-CUTOVER, 975 tests have been collected but full unified regression remains
incomplete; final focused evidence is 314 passed. Retired PostgreSQL integration
and Alembic/smoke commands are not candidate verification targets.

S5-F2 itself did not verify 100K resources. Later legacy S6 recorded 100K output
verification and sampled resources; its full processor replay and unfinished-boundary
crash/recovery remain unverified. S6-O1 records a separate small-workload optimization
and comparison, not a new 100K result. Further workloads need separate approval.
Current-head Windows execution, SQLite live-provider behavior, cloud deployment,
multi-user operation and long-history capacity remain separate gates. The existing quarantine-denominator
business-policy question remains open; no business formula or DQ rule changed.

## Known limits (accepted 2026-11-18, FINAL-FIX)

- Quote apply runs on the shipment ingestion thread (a slow quote file can delay shipments briefly).
- A quote run that failed on a damaged archive copy stays FAILED; remove it manually if needed.
- If the database is busy, a carrier answer can say "no quote on file" for that turn.
- Windows code paths were not executed on the Linux test laptop.
- Tests needing `P0_D2_3_PRIVATE_ROOT`, `P0_D2_5_PRIVATE_ROOT` or `SCA_HISTORICAL_SOURCE_ROOT` skip when unset; `tests/sqlite_poc/test_restart_parity.py` needs the retired `psycopg` and is not part of the offline suite.

## Historical PostgreSQL M10 Performance and Reliability

On the local 8 GB Windows laptop, M10-A2 processed **100,000 source rows** against isolated PostgreSQL: **98,000 accepted**, **2,000 exact duplicates removed**, and **443,644 relational rows loaded** in **46.50 seconds**. Peak Python private memory was **1.350 GiB**; minimum available system RAM was **1.619 GiB**. All three provisional benchmark targets passed without production optimization. These are measured results, not service-level guarantees. The four individual opt-in 100K tests were not all rerun at the final project head.

M10 hardening restricted Windows ACLs on `.env`, archive, and rejected-data paths; rejected-file moves retain the destination's restricted permission inheritance. The ACL backup is local and Git-ignored. Credentials stay in environment-based settings; database queries use bound parameters. Deterministic DQ, checkpoint identity and archive verification, transactional loading, duplicate protection, startup recovery, and advisory locking protect the data path. A complete M9 database backup was verified by an isolated restore and retained. Ambiguous Groq requests require manual review; AI cannot change authoritative data.

## Historical PostgreSQL Two-Month Interview Demo

The local ignored files `.tmp/m10_c2/staging/demo-2026-07.csv` and `.tmp/m10_c2/staging/demo-2026-08.csv` use the approved 69-column manufacturing schema. They contain **4,000** and **4,001** source rows, respectively. Their SHA-256 checksums are `37324653a6cd782724401bc915295fd70faad60c0ccde714e0ac34e937d643e8` and `b45af2c15104b296cd4304df7caf084c7fa9855554d180b4d4042b7c1c987f55`. These files, their test manifest, and the ownership/reset evidence are **not tracked by Git and will not appear on another computer after cloning**. Do not ingest the issue manifest as business data. Preserve the original CSVs for repeated demonstrations.

M10-C2 tested the actual watcher and M9 worker with the supported polling observer on an isolated demo database. July accepted **3,998** rows, removed **2** duplicates, and reached `COMPLETED` in **23.14 seconds**; August accepted **3,999**, removed **2**, and reached `COMPLETED` in **23.86 seconds**. Neither run quarantined a row. July remained in PostgreSQL after August ingestion. All twenty M6 KPI results matched tested July, August, and combined date ranges, and all eight dashboard pages rendered. Date-scope renders took approximately **1.45-1.55 seconds** locally; these are observations, not response-time guarantees. A native-observer drop immediately after startup did not register in this test; the supported polling setting processed both files.

Use the dashboard's **Date range** control and **Apply** to select `2026-07-01` through `2026-07-31`, `2026-08-01` through `2026-08-31`, or `2026-07-01` through `2026-08-31`. After August ingestion, click **Refresh data** if the prior result is cached. August's 31-day KPI-card comparison uses the equal-length July 1-31 period where that comparison is supported. Each KPI keeps its own authoritative business date: for example, service uses promised delivery, production attainment uses actual completion, freight uses pickup, and inventory uses `order_date_proxy`, which is not an inventory snapshot date. Data Quality shows latest-run evidence rather than a combined monthly DQ report. Run History showed both runs during verification; the disposable database was reset afterward. The dashboard has no dedicated calendar-month selector, Last 30/60 Days presets, or universal month-over-month control. Deleting a source CSV does not delete records already loaded into PostgreSQL.

### Historical PostgreSQL operator setup (archived procedure; not current setup)

The following commands describe the old M10 demo environment and are retained as
history. They are not a current executable rollback guide: under today's SQLite
default, setting `DATABASE_URL` alone does not choose PostgreSQL. Any legacy
execution requires a separately reviewed backend/configuration and data-recovery
plan. Do not run this procedure as normal setup or documentation verification.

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
tests/                       SQLite/storage, offline unit/consumer and legacy PostgreSQL tests
scripts/                     synthetic dataset generator and local desktop launcher
data/inbox/                  monitored input
data/archive/                immutable accepted raw files
data/rejected/               rejected files and reason sidecars
data/sample/                 local synthetic dataset and test oracle
logs/                        local application logs
```
