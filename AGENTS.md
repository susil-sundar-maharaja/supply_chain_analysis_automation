# Agent Operating Contract

## Project Purpose

This project automates B2B manufacturing supply-chain analysis from a folder-delivered CSV through ingestion, ETL and data quality, SQLite, KPI analytics, dashboarding, and optional AI insights.

## Project State

- Project: B2B Manufacturing Supply Chain Analysis Automation
- Root: `E:\python\supply_chain_analysis_automation`
- Canonical PRD: `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`
- Roadmap: 10 milestones
- Current status: M1-M9 complete; M10 local technical and documentation verification complete. Whole-project operational acceptance remains open until an operator exercises and reviews the written setup/reset guide. Google Meet rehearsal is deferred and untested.
- SQLite migration: S5-A through S5-F1 committed; S5-F2 default cutover offline verified; closeout commit authorized (2026-10-29). S6 100K verification requires separate approval.
- Pre-M10-C3 Git baseline: `1c7075e03bbac526a0f83d75f827d2f57287503d`; primary Alembic revision `d4f82c9a17b3`
- M9 implementation baseline: `85825502db863da492002e0c168100a0dc6ff232`
- Supporting security baseline: `318d9d424888097efdd212130f4f544182260a81` (credential-output hardening; separate from M6 KPI logic)

M6 owns deterministic KPI formulas, analytical views, filter contracts, trend/breakdown queries, and period comparisons. M7 owns dashboard presentation, navigation, charts, filters, and read-only operational displays; it consumes M6 contracts without duplicating KPI formulas. M8 owns advisory insights from bounded M6 evidence and a separate generation history (SQLite in the default application); manual generation remains available. M9 connects folder ingestion, durable M4 recovery, transactional M5 loading, KPI readiness, and optional automatic M8 generation. `AUTOMATIC_AI_GENERATION` defaults to disabled. M10 documentation does not authorize a commit or new feature work; follow the milestone approval workflow below.

## Required Reading Before Coding

Read in this order:

1. `AGENTS.md`
2. `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`
3. `ARCHITECTURE.md`
4. `RULES.md`
5. `README.md`
6. `MILESTONES.md`
7. `DESIGN.md` only when dashboard or UI work is relevant
8. Relevant source code, migrations, and tests for the current milestone

Also read `MEMORY.md` for concise project context and `BATCH_OPTIMIZATION_PLAN.md` for current milestone status; read `RULES.md` for engineering rules as listed above. After verified milestones, propose updates to `MEMORY.md` for approval; preserve prior decisions unless explicitly approved.

Current source code and migrations describe the actual implemented state. The canonical PRD defines approved product requirements, `RULES.md` defines engineering policy, and `ARCHITECTURE.md` defines system integration boundaries. `MILESTONES.md` is historical context only and must never override current source, migrations, or canonical requirements. If these sources conflict, stop after inspection and report the conflict instead of guessing.

## Required Workflow

```text
INSPECT -> REVIEW -> PROCEED -> VERIFY
```

1. Never combine inspection and implementation unless explicitly authorized.
2. Read-only inspection must not modify source, tests, database, dependencies, migrations, documentation, or Git state.
3. After inspection, report findings only.
4. Implementation begins only after explicit approval.
5. Implement only the current milestone.
6. Never start the next milestone automatically.
7. After implementation, run verification and report results.
8. Do not commit milestone changes until reviewed and explicitly approved.

## Project Guardrails

- Gmail and email ingestion are permanently out of scope. The only intake channel is `data/inbox/`; do not reintroduce Gmail, OAuth, email polling, or Pub/Sub.
- Do not change the synthetic generator's business logic or seed without approval.
- Do not modify the sample CSV or issue manifest. The issue manifest is test-only and never business input.
- Do not persist an intermediate CSV-to-JSON conversion.
- SQLite is the approved default authoritative store for the single-user application (S5-F2, 2026-10-29). PostgreSQL assets remain rollback reference. DATABASE_URL alone must not select PostgreSQL. Raw CSV is the immutable archive and audit input.
- Never blindly drop missing values or automatically delete statistical outliers. Quarantine unsafe data.
- AI may explain curated results but cannot modify authoritative records.
- Never commit secrets or expose `DATABASE_URL`, passwords, or API keys.
- Avoid destructive Git commands. Do not use `git reset --hard` or broad `git clean` unless explicitly approved.
- Do not modify the unrelated parent repository at `E:\python\.git`. This project is an independent Git repository.
- Use the project `.venv` and Windows-compatible commands and paths.
- PostgreSQL application database: `supply_chain_analytics`.
- PostgreSQL application role: `supply_chain_app`.
- `psql` may require `E:\Tools\PostgreSQL_new\bin\psql.exe`. Never store its password in documentation.

## SQLite-first verification

Normal setup and checks use `python -m supply_chain_analytics.sqlite_ops.configuration initialize`
(first-time new storage only) and `python -m supply_chain_analytics.sqlite_ops.configuration check`.
Never initialize over existing data. Shared configuration selects SQLite by default;
no PostgreSQL connection/service is needed. See README and the current batch plan
for offline test selection. S6 100K verification needs separate authorization.

## Historical PostgreSQL Verification Commands (explicit rollback work only)

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe -m supply_chain_analytics.database.smoke_test
.\.venv\Scripts\python.exe -m pip check
```

Folder watcher:

```powershell
.\.venv\Scripts\python.exe -m supply_chain_analytics.ingestion.folder_watcher
```
