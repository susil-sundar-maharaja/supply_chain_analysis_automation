# Project memory

Updated: 2026-10-27. This is concise context, not an authority over the PRD, rules, architecture, approved milestone scope, source, or migrations. Verify current status before acting.

## Purpose and architecture

The project automates B2B manufacturing supply-chain analysis: folder CSV intake, immutable raw archive, ETL/data quality, PostgreSQL loading, deterministic KPIs, dashboard, and optional advisory AI. PostgreSQL remains the authoritative production business store and comparison baseline. M6 owns KPI formulas; AI cannot modify authoritative records. Automatic AI generation defaults to disabled.

## Environment and verified milestones

- Current development environment: Linux Mint 22.3 XFCE, Python 3.12.3 in the project `.venv`, SQLite 3.45.1. Windows support remains a requirement.
- M1–M9 are complete; M10 local technical and documentation verification is complete. Whole-project operational acceptance and the Google Meet rehearsal remain open.
- S1 SQLite design and S2 isolated prototype are complete. S2 implements 12 business tables, four views, a bounded loader, and 20 KPI calculations. It is not the production database or pipeline.
- Linux scratch support was committed as `b7ca0f4058b8a9da67120eae965e9e10dd04d1be`. Verification recorded 12 Linux security tests and 84 regression tests passing, with nine Windows-only tests skipped; a separate real-security SQLite load passed. Windows was not reverified in that Linux run.
- S2 schema, loader, and KPI commits: `7a93fc3`, `ba9f846`, `9611f38`; S2 closeout: `64a64ce`. M9 baseline: `85825502`; primary Alembic revision recorded in the existing architecture: `d4f82c9a17b3`.

## Current decision and next milestone

The current task is project-memory documentation. The user reports S3 comparison design reviewed; comparison implementation and testing remain pending. `BATCH_OPTIMIZATION_PLAN.md` still labels S3 **NOT STARTED**; reconcile that historical label during the next approved planning update. S4 migration decision is pending; S5 migration is conditional on a separate approval. O3-B is paused and O4 is on hold. Do not start S3 implementation, benchmarking, or a migration without the applicable stage approval.

## Constraints and open risks

- Folder intake only; Gmail and email ingestion are out of scope. Keep the archive immutable, protect the sample and test-only issue manifest, and do not persist CSV-to-JSON intermediates.
- Preserve deterministic DQ and KPI contracts, PostgreSQL transactional loading, checkpoint verification, and separate AI history. Follow the inspect, review, implement, verify, commit workflow and obtain the approvals required for each stage.
- The Linux `spool.py` change alters the v2 transformation identity. Incompatible older checkpoints must fail closed; their recovery requires a reviewed decision. O3-A migration `6b4e0f9d2a31` was verified in isolated PostgreSQL but is recorded as unapplied to the primary database.
- The PRD versus production quarantine-denominator discrepancy remains unresolved. SQLite/PostgreSQL row, DQ, and KPI parity, the 100K comparison, the batch memory target, and cloud deployment remain unproven. Float conversion and PostgreSQL/SQLite decimal arithmetic are comparison risks.
- During Linux inspection, `.env` and archive/rejected permissions were found too broad for owner-only protection; recheck and address separately with authorization. The sandbox can present different ownership and mount permissions from the host.
- The working tree has pre-existing line-ending changes and untracked `requirements.txt`; preserve unrelated work. Never record secrets here or overwrite prior decisions without explicit approval.

## Detailed references

- `AGENTS.md`: operating contract and reading order; `RULES.md`: engineering policy.
- `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`: canonical product requirements; `ARCHITECTURE.md`: system boundaries; `DESIGN.md`: dashboard design.
- `BATCH_OPTIMIZATION_PLAN.md`: batch and SQLite milestones, decision gates, and approval workflow; `MILESTONES.md`: historical context; `README.md`: setup and operation.
