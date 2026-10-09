# Supply Chain Analysis Automation

Foundation and relational schema for a zero-touch B2B manufacturing supply-chain analytics system. The final system will accept CSV files from Gmail or a monitored folder, validate and load them into PostgreSQL, calculate KPIs, serve a Streamlit dashboard, and generate optional Groq insights.

## Current status

M2 implements the PostgreSQL schema and Alembic migration foundation. It does not implement ingestion, ETL, data loading, KPIs, dashboards, Gmail, or AI.

The project workflow calls this milestone M2. It corresponds to PRD M1; workflow milestones are numbered one higher than their PRD equivalents.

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

Relative folder settings are resolved from the project root. Supported M1 settings are `DATABASE_URL`, `LOG_LEVEL`, `INPUT_FOLDER`, `ARCHIVE_FOLDER`, `REJECTED_FOLDER`, and `LOG_FOLDER`.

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
tests/                       Offline M1 tests
scripts/                     Synthetic dataset generator
data/inbox/                  Watched-folder input placeholder
data/archive/                Accepted raw-file archive placeholder
data/rejected/               Rejected-file placeholder
data/sample/                 Local synthetic datasets, ignored by Git
logs/                        Local application logs, ignored by Git
```

Future milestones add ingestion, ETL/data quality, bulk loading, KPIs, Streamlit, Groq insights, and end-to-end orchestration in that order.
