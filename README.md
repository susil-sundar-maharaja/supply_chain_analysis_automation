# Supply Chain Analysis Automation

Folder-ingestion foundation for a zero-touch B2B manufacturing supply-chain analytics system. The final system will accept CSV files from Gmail or a monitored folder, validate and load them into PostgreSQL, calculate KPIs, serve a Streamlit dashboard, and generate optional Groq insights.

## Current status

M3 implements monitored-folder detection, stable-file checks, SHA-256 idempotency, raw-file archive/rejection, recovery, and ingestion-run registration. It does not parse business columns or implement ETL, analytics loading, KPIs, dashboards, Gmail, or AI.

The project workflow calls this milestone M3. It corresponds to PRD M2; workflow milestones are numbered one higher than their PRD equivalents.

## Database schemas

- `ops`: immutable file identity, ingestion runs, quarantine records, and data-quality events.
- `analytics`: customer/product/supply masters plus order, production, inventory-fulfillment, and shipment records.

Application objects are schema-qualified and do not depend on PostgreSQL `search_path`. Alembic keeps its version table in `public`.

## Requirements

- Windows PowerShell
- Python 3.12 through the Windows `py` launcher
- PostgreSQL only when running the optional live connection smoke test

## Setup

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Edit `.env` locally. Never commit it. `DATABASE_URL` is optional for configuration loading but required for database operations. A psycopg URL can use this form:

```text
postgresql+psycopg://user:password@localhost:5432/database_name
```

Relative folder settings are resolved from the project root. M3 also supports `MAX_INPUT_FILE_SIZE_BYTES`, `FILE_STABILITY_INTERVAL_SECONDS`, `FILE_STABILITY_REQUIRED_CHECKS`, `FILE_STABILITY_TIMEOUT_SECONDS`, `FOLDER_WATCHER_USE_POLLING`, and `FOLDER_WATCHER_POLL_INTERVAL_SECONDS`. Inbox, archive, and rejected paths must be distinct and non-nested.

## Folder ingestion

Start the long-running watcher after configuring PostgreSQL:

```powershell
.\.venv\Scripts\python.exe -m supply_chain_analytics.ingestion.folder_watcher
```

Place a CSV directly in `data/inbox`. A stable, valid file is archived under `data/archive/YYYY/MM` using its full SHA-256 and registered as `RECEIVED`. Later receipts with identical contents are registered as `DUPLICATE` without a second archive or downstream handoff. File-level invalid inputs move to `data/rejected` with a JSON reason sidecar; recoverable technical failures remain in the inbox for restart recovery.

## Verification

Run offline tests:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Run the PostgreSQL `SELECT 1` smoke test after configuring `DATABASE_URL`:

```powershell
.\.venv\Scripts\python.exe -m supply_chain_analytics.database.smoke_test
```

The smoke test returns exit code `2` when `DATABASE_URL` is missing, `1` when the connection or query fails, and `0` only after `SELECT 1` succeeds.

Apply or inspect migrations with the project virtual environment:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic downgrade base
```

Run the full unit and PostgreSQL integration suite against an upgraded local database:

```powershell
.\.venv\Scripts\python.exe -m pytest --basetemp .tmp\pytest
```

Downgrade removes only M2-owned `ops` and `analytics` objects. No sample CSV data is seeded by migrations.

## Structure

```text
src/supply_chain_analytics/  Application package
tests/                       Offline and PostgreSQL tests
scripts/                     Synthetic dataset generator
data/inbox/                  Watched-folder input placeholder
data/archive/                Accepted raw-file archive placeholder
data/rejected/               Rejected-file placeholder
data/sample/                 Local synthetic datasets, ignored by Git
logs/                        Local application logs, ignored by Git
```

Future milestones add Gmail intake, ETL/data quality, bulk loading, KPIs, Streamlit, Groq insights, and end-to-end orchestration in that order. M3 never parses or loads business rows.
