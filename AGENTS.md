# Agent Operating Contract

## Project Purpose

This project automates B2B manufacturing supply-chain analysis from a folder-delivered CSV through ingestion, ETL and data quality, PostgreSQL, KPI analytics, dashboarding, and optional AI insights.

## Project State

- Project: B2B Manufacturing Supply Chain Analysis Automation
- Root: `E:\python\supply_chain_analysis_automation`
- Canonical PRD: `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`
- Roadmap: 10 milestones
- Current status: M1-M8 complete; M9 end-to-end automation is next and not started
- Latest implementation baseline: M8 commit `7be0f7b82201bd5f6858097390b190327c0594f1`; Alembic revision `a91d6e4c2b8f`
- Supporting security baseline: `318d9d424888097efdd212130f4f544182260a81` (credential-output hardening; separate from M6 KPI logic)

M6 owns deterministic KPI formulas, analytical views, filter contracts, trend/breakdown queries, and period comparisons. M7 owns dashboard presentation, navigation, charts, filters, and read-only operational displays; it consumes M6 contracts without duplicating KPI formulas. M8 owns manually requested advisory insights from bounded M6 evidence: Groq selects structured codes and evidence IDs, Python validates and renders them, and PostgreSQL stores a separate generation history. M8 does not recalculate KPIs, mutate business data, or change an `ANALYTICS_READY` ingestion run. Completing M8 does not authorize starting M9; follow the milestone approval workflow below.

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
- PostgreSQL is authoritative for cleaned relational data. Raw CSV is the immutable archive and audit input.
- Never blindly drop missing values or automatically delete statistical outliers. Quarantine unsafe data.
- AI may explain curated results but cannot modify authoritative records.
- Never commit secrets or expose `DATABASE_URL`, passwords, or API keys.
- Avoid destructive Git commands. Do not use `git reset --hard` or broad `git clean` unless explicitly approved.
- Do not modify the unrelated parent repository at `E:\python\.git`. This project is an independent Git repository.
- Use the project `.venv` and Windows-compatible commands and paths.
- PostgreSQL application database: `supply_chain_analytics`.
- PostgreSQL application role: `supply_chain_app`.
- `psql` may require `E:\Tools\PostgreSQL_new\bin\psql.exe`. Never store its password in documentation.

## Standard Verification Commands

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
