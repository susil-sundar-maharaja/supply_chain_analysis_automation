# Project Milestones

## Purpose

This file records verified historical implementation progress, milestone baselines, verification results, and major durable architecture decisions. It provides historical context only.

Current source code, current migrations, and the canonical project specifications take precedence if the implementation evolves. Requirements, current authoritative roadmap, architecture, engineering policy, and agent workflow remain in the following documents and are not duplicated here:

- [Authoritative Project Roadmap](PROJECT_ROADMAP.md) (authoritative current status, milestone inventory, and execution sequence)
- [B2B Manufacturing Supply Chain Automation PRD](B2B_Manufacturing_Supply_Chain_Automation_PRD.md)
- [Architecture](ARCHITECTURE.md)
- [Engineering Rules](RULES.md)
- [Agent Operating Contract](AGENTS.md)

## Current Status

Authoritative current status, verified milestone inventory, and execution order are maintained in [PROJECT_ROADMAP.md](PROJECT_ROADMAP.md).

| Milestone | Status | Details / Evidence |
|---|---|---|
| M1 — Project Foundation | COMPLETE | Commit `918891b` |
| M2 — Database Schema | COMPLETE | Commit `a5399ab` |
| M3 — Folder Ingestion | COMPLETE | Verified folder ingestion pipeline |
| M4 — ETL & Data Quality | COMPLETE | Bounded Pandera pipeline, quarantine |
| M5 — PostgreSQL Data Loading | COMPLETE | Historical PostgreSQL transactional loader |
| M6 — KPI Engine | COMPLETE | Commits `7a93fc3`, `ba9f846`, `9611f38` |
| M7 — Streamlit Dashboard | COMPLETE | 8 operational pages, render snapshots |
| M8 — AI Insights | COMPLETE | Commit `8582550` |
| M9 — End-to-End Automation | COMPLETE | Commit `85825502` |
| M10 — Hardening & Interview Demo | PARTIAL | Local verification complete; operator acceptance & Meet rehearsal open |
| S5-A..S5-F2 — SQLite Default Cutover | COMPLETE | S5-F2 baseline `eb9da9d`; SQLite default local store |
| S6 — 100K Performance Verification | PARTIAL | 100K output verified (443,644 rows); full replay & crash/recovery open |
| S6-O1 — Bounded Scratch Reconstruction | COMPLETE | Commit `c53344c365ae721e65977dd73ec6b13bbef4a866` |
| P0-A/B/C — Recovery Preservation | COMPLETE | Verified tree in `/home/susil/sca-p0-b-recovery-20261031`; restore in `sca-p0-c` |
| P0-D1..D3-4 — Historical Verifier & Lifecycle | COMPLETE | 314 tests pass; scale compatibility up to 100K rows / 1,800s |
| Supervised Historical 100K Audit (Trial 2) | COMPLETE | PASS (431.37s, memory peak 929 MB, swap 0, run `06a63731`) |
| P0-R1 — 100K Backup/Restore Readiness | PENDING | Exact next milestone; isolated acceptance |
| P0-R2 — Recovery Reconciliation | PENDING | Compatibility and remediation verification |
| P0-PG1 — PostgreSQL Removal Review | PENDING | Source and dependency inventory |
| P0-PG2 — PostgreSQL Code Removal | PENDING | Removal of psycopg, Alembic, legacy models |
| P0-PG3 — SQLite-Only Verification | PENDING | Full regression in zero-PostgreSQL environment |
| P0-CUTOVER — Live Operational Cutover | COMPLETE | Live cutover advisor PASS; 56 smoke and 12 integration tests |
| CHATBOT-M1 — Read-Only Analytics Engine | COMPLETE | 120 tests and independent advisor PASS in `sca_workspace/evidence/CHATBOT-M1` |
| CHATBOT-M2 — Conversational Interpretation | COMPLETE | Retained final advisor and integration reports; normal live dispatch remains disabled |
| CHATBOT-M3 — Carrier Comparison | COMPLETE | 375 tests and independent advisor PASS in `sca_workspace/evidence/CHATBOT-M3` |
| CHATBOT-M4 — KPI Diagnosis & Actions | COMPLETE | 436 tests and independent advisor PASS in `sca_workspace/evidence/CHATBOT-M4` |
| CHATBOT-M5 — Rolling & Calendar Periods | COMPLETE | 473 tests and independent advisor re-review PASS in `sca_workspace/evidence/CHATBOT-M5` |
| AGENT-M1..AGENT-M8 — Runtime Agent Harness | PLANNED | CHATBOT-M5H scope; per-agent contracts, LLMGateway, Planner NLU, code validators, carrier rules (PRD §16.2–§16.5) |
| AGENT-M9 — Security, Accuracy & Acceptance | PLANNED | Former CHATBOT-M6 scope; end-to-end acceptance of harnessed system |

**Current work (2026-11-02):** Documentation consolidation and authoritative roadmap alignment ([PROJECT_ROADMAP.md](PROJECT_ROADMAP.md)). Historical audit passed; full 100K backup/restore, PostgreSQL removal, and live deployment remain pending.

## M1 — Project Foundation

### Status and Commit

- **Status:** COMPLETE
- **Commit:** `918891bbbacefab35e5cd5de518989ebdfd796f3`
- **Commit message:** `M1: project foundation`

### Objective

Establish the independent repository and technical foundation required for later milestones.

### Implemented

- Independent Git repository and Python 3.12 project environment.
- Project `.venv` workflow, `pyproject.toml`, and dependency foundation.
- Typed, environment-variable configuration using `pydantic-settings`.
- Secret-protected `DATABASE_URL` and project-relative paths.
- Structured logging with rotation and credential redaction.
- Lazy SQLAlchemy PostgreSQL engine with psycopg support and managed connections.
- PostgreSQL `SELECT 1` smoke test and M1 unit tests.

No application schema or migration functionality existed at this milestone.

### Verification

Historical verified results:

- 12 tests passed.
- PostgreSQL `SELECT 1` passed.
- `pip check` was clean.

These are historical milestone results and were not rerun during creation of this document.

### Important Decisions

- The project owns an independent Git repository.
- Secrets remain outside source control.
- Application configuration is typed.
- PostgreSQL connection creation is lazy and reusable.
- Logging must redact sensitive values.

### Boundary After Completion

M1 did not implement the database application schema, ingestion, ETL or data quality, analytical data loading, KPIs, dashboard, or AI.

## M2 — Database Schema

### Status and Commit

- **Status:** COMPLETE
- **Commit:** `a5399abd68e8c46651e19ef2a9a7feaa8163c2ca`
- **Commit message:** `M2: database schema and migrations`

### Objective

Create the normalized PostgreSQL relational foundation and version-controlled migration system.

### Implemented

M2 introduced SQLAlchemy Core metadata, the Alembic migration foundation, and schema-qualified application tables in `ops` and `analytics`.

Operational tables:

- `ingestion_files`
- `ingestion_runs`
- `data_quality_events`
- `quarantined_records`

Master tables:

- `customers`
- `products`
- `suppliers`
- `plants`
- `warehouses`
- `carriers`
- `vehicles`

Transactional tables:

- `orders`
- `order_lines`
- `production_records`
- `inventory_fulfillment`
- `shipments`

The milestone created 16 application tables with explicit primary and foreign keys, unique constraints, business-integrity check constraints, indexes, and migration/integration tests.

The initial M2 Alembic revision is `537b44e1f4d2`.

### Verification

Historical verified results:

- 35 tests passed.
- Alembic upgrade passed.
- Alembic downgrade passed.
- Clean re-upgrade passed.
- `alembic check` was clean.
- PostgreSQL `SELECT 1` passed.
- `pip check` was clean.
- Application tables contained no business or sample data.

### Important Decisions

- `ops` owns ingestion, data-quality, and quarantine history.
- `analytics` owns normalized business data.
- PostgreSQL is authoritative for cleaned relational records.
- Schema changes are controlled through Alembic.
- Raw CSV contents are not stored as business JSON blobs.
- Run-level traceability is part of the schema.

### Boundary After Completion

M2 did not implement file ingestion or business-data loading.

M3 later introduced a small migration changing `ops.ingestion_runs.file_id` from required to nullable so failed or rejected receipts can be represented honestly before a canonical archived file exists.

## M3 — Folder Ingestion

### Status and Commit

- **Status:** COMPLETE
- **Commit:** `b7c260de0a4f2bb26d54581c62c69d7397bad34b`
- **Commit message:** `M3: folder ingestion automation`

### Objective

Implement safe, recoverable, content-idempotent local folder intake without starting business ETL.

### Implemented

- Folder-only input through `data/inbox/`.
- Watchdog native observer with polling-observer fallback.
- Non-recursive monitoring and startup inbox scan.
- Bounded deduplicating queue and single ingestion worker.
- Reusable `IngestionService`.
- File stabilization using size and modification-time checks.
- Safe Windows path handling and regular/readable-file validation.
- CSV-only business intake, temporary/partial-file ignores, and configured maximum size.
- Streaming SHA-256 and content-level idempotency.
- Immutable raw archive with checksum, size, and collision verification.
- Rejected-file handling with machine-readable reason sidecars.
- Run registration, technical-failure recovery, and restart/crash reconciliation.
- Bounded transient database retries and clean watcher shutdown.

Current M3 ingestion states are `RECEIVED`, `DUPLICATE`, `REJECTED`, and `FAILED`.

### Migration

- **Alembic revision:** `8e5f3a2c1d7b`
- **Change:** `ops.ingestion_runs.file_id` became nullable.
- **Reason:** A file-level failure or rejection can occur before a canonical archived file exists.

No unrelated M2 schema redesign occurred.

### Verification

Historical verified results:

- 71 tests passed.
- M3 migration upgrade passed.
- Downgrade to the M2 state passed.
- Re-upgrade passed.
- `alembic check` was clean.
- PostgreSQL `SELECT 1` passed.
- `pip check` was clean.
- Operational test rows were cleaned afterward.
- Analytics tables remained empty.

### Important Decisions

- SHA-256 is the canonical file-content identity.
- Duplicate filesystem events must not create duplicate receipts.
- Identical file contents cannot produce duplicate production data later.
- Accepted raw input is archived immutably.
- Deterministic file-level failures are rejected.
- Technical failures remain recoverable.
- Ingestion does not contain business ETL rules.

### Boundary After Completion

M3 did not implement business-column parsing, Pandera validation, missing-value handling, business-row duplicate handling, outlier logic, analytics-table loading, KPI computation, dashboard, or AI.

## Architecture Realignment — Gmail Removal

This architecture change is not a milestone.

The initial project roadmap included Gmail/email attachment ingestion as a second input channel. After M3, an experimental Gmail implementation was developed in the working tree but was never committed as an accepted project baseline. Its exact temporary contents are not independently recoverable from Git history and are therefore not recorded as verified committed functionality.

The project owner subsequently made a permanent architecture decision to support only `data/inbox/` as the business-data intake channel. Folder ingestion already provides the required zero-touch processing trigger after a user places a CSV in the monitored directory. Gmail would add unnecessary OAuth, credential and token management, external API dependency, polling, mailbox configuration, and operational complexity.

The uncommitted Gmail implementation was discarded, and the project returned to the verified M3 implementation baseline. Gmail/email ingestion is permanently out of scope and was never a completed milestone.

The roadmap was realigned to 10 milestones, the previous Gmail milestone was removed, and M4 became ETL & Data Quality. Project documentation was subsequently redesigned around the folder-only architecture.

## M4 — ETL & Data Quality

### Status and Commit

- **Status:** COMPLETE
- **Commit:** `b2627807d288303d3524185ff21295844a63e12c`
- **Commit message:** `M4: ETL and data quality`

### Objective

Build the deterministic ETL and Data Quality boundary between archived raw CSV intake and future PostgreSQL business-data loading.

### Implemented

- Archived CSV parsing with an exact 69-column canonical contract, canonical ordering, stable source-row identity, explicit nullable type coercion, and Pandera validation.
- Deterministic normalization and safe corrections with DQ evidence across critical, recoverable, optional, and KPI-critical missing-value policies.
- Exact duplicate and identical/conflicting business-key duplicate handling, business-invariant validation, quarantine, and complete reconciliation.
- Configurable 10% quarantine-ratio batch rejection.
- Advisory 3× IQR anomaly detection with a minimum statistical peer-group size of 50.
- Ops-only DQ/quarantine persistence, stage timings, and a transient `ETLResult` handoff for M5 without a permanent staging table.

### Verification

- 109 tests passed; the opt-in full 100,000-row test was intentionally skipped in the ordinary full-suite run.
- The explicit 100,000-row verification passed: 100,000 source rows, 98,000 accepted rows, 0 quarantined rows, 2,000 duplicates removed, 2,318 corrections, 5,023 warnings, and 2,319 `OUTLIER_FLAG` events.
- Reconciliation passed; the explicit ETL run completed in approximately 6.2 seconds.
- Alembic check passed, the current head remained `8e5f3a2c1d7b`, and no M4 migration was created.
- PostgreSQL smoke passed and `pip check` was clean.
- Analytics business tables remained empty and operational test records were cleaned to zero.
- M5 was not implemented.

### Important Decisions

- Silent row loss is prohibited and source-row traceability is mandatory.
- Only deterministic safe corrections may change working values.
- Statistical anomalies are advisory only; statistical outliers alone cannot reject, quarantine, delete, or change rows.
- The configurable quarantine-ratio batch threshold is 10%; IQR uses a 3× multiplier and a minimum peer-group size of 50.
- `ETLResult` is the transient logical staging handoff; no permanent staging table was introduced.
- M4 writes operational evidence only; M5 owns analytics loading.
- The issue manifest remains test-only and never enters business processing.

### Boundary After Completion

M4 does not implement analytics dimension/fact loading, bulk PostgreSQL business loading, KPI computation or views, dashboarding, AI insights, or full end-to-end orchestration.

## M5 — PostgreSQL Data Loading

### Status and Commit

- **Status:** COMPLETE
- **Commit:** `ed22d3db3c68cf2f52d7a4578472f1042fd57faa`
- **Commit message:** `M5: PostgreSQL data loading`
- **Alembic revision:** `c8f2a1d4e6b7`

### Objective

Load the validated M4 `ETLResult` into normalized PostgreSQL analytics tables safely, efficiently, transactionally, and idempotently.

### Implemented

- Intentional mapping of all 69 canonical columns into 12 normalized analytics tables through deterministic relational frames.
- Conservative master merging with safe null-to-value enrichment and fail-closed non-null conflicts.
- Immutable transactional facts: identical records are no-ops and changed existing facts fail the batch.
- psycopg COPY into transaction-scoped temporary tables followed by set-based PostgreSQL merges.
- One atomic batch transaction with master/fact conflict detection, FK validation, and per-table reconciliation.
- Idempotent successful reruns and the `TRANSFORMING -> LOADING -> ANALYTICS_READY` state transition.
- Immutable `LoadResult` and `TableLoadResult` contracts with safe timing and result metrics.
- Shipment pickup and delivery business timestamps changed to timezone-naive PostgreSQL timestamps.

### Verification

- 139 tests passed; 2 explicit opt-in tests were intentionally skipped in the ordinary suite.
- Migration upgrade, downgrade, re-upgrade, and Alembic check passed.
- PostgreSQL smoke test passed and `pip check` was clean.
- The separately executed opt-in 100,000-row M4-to-M5 verification passed with 98,000 accepted rows.
- Final table counts were customers 250, products 120, suppliers 40, plants 5, warehouses 8, carriers 12, vehicles 289, orders 50,920, order lines 98,000, production records 98,000, inventory fulfillment 98,000, and shipments 98,000.
- The load inserted 443,644 relational rows with 0 updates/enrichments, 0 existing/no-op rows on the first load, and 0 conflicts.
- All 11 FK anti-join checks passed; reconciliation passed and the final run state was `ANALYTICS_READY`.
- A same-run rerun added 0 rows and returned controlled already-loaded behavior.
- Loader time was approximately 25.1 seconds, or about 3,899 accepted rows per second.
- Cleanup restored all analytics tables and M5 test operational records to zero rows.
- M6 was not implemented.

### Important Decisions

- PostgreSQL is authoritative for cleaned relational business data.
- One ingestion batch uses one atomic database transaction.
- Masters permit safe null-to-value enrichment; conflicting non-null attributes fail closed.
- Transactional facts are immutable; identical facts are no-ops and changed facts fail the batch.
- Loading uses COPY and transaction-scoped temporary tables; no permanent staging tables are introduced.
- Successful same-run loading is idempotent.
- Shipment source wall-clock timestamps remain timezone-naive in PostgreSQL.
- M6 owns KPI formulas, aggregation, views, and analytical query contracts.

### Boundary After Completion

M5 does not implement KPI calculations, KPI analytical views, dashboarding, AI insights, or full M9 end-to-end orchestration.

## M6 — KPI Engine — COMPLETE

### Status and Commit

- **Status:** COMPLETE
- **Commit:** `5b25a6c669831441c722ffeaf0ef9567fb835b09`
- **Commit message:** `M6: KPI engine`
- **Supporting security commit:** `318d9d424888097efdd212130f4f544182260a81` (credential-output hardening; separate from KPI business logic)
- **Alembic revision:** `f6a7b8c9d0e1`

### Objective

Provide a deterministic PostgreSQL-backed KPI/query layer for future dashboard and AI consumers without duplicating business formulas.

### Implemented

- Twenty canonical KPIs through immutable filter/result contracts and PostgreSQL-backed, read-only analytical queries.
- Four row-safe installed views: `analytics.vw_production_performance`, `analytics.vw_inventory_health`, `analytics.vw_delivery_performance`, and `analytics.vw_freight_cost_analysis`.
- Parameterized filters, trends, supported breakdowns, previous-period comparisons, and safe aggregate outputs.
- Split-shipment-safe order-line service metrics; ratio-of-sums for weighted metrics; explicit KPI-specific date bases and eligibility.
- `ANALYTICS_READY` remains unchanged; M6 does not write business data or introduce dashboard behavior.

### Verification

- Ordinary suite: 169 passed, 3 intentional skips; focused tolerance regression passed.
- Official 100,000-row M6 tests: 2 passed in 370.77 seconds; all 20 independent KPI oracle comparisons and Vehicle Utilization passed.
- Split-shipment OTIF, filters, four grains, trends, breakdowns, period comparison, run-state/business-data immutability, and exact cleanup restoration passed.
- Eight analytical calls took approximately 9.117 seconds combined; representative timings: Executive bundle ~3.085s, OTIF trend ~2.693s, Delivery/Freight bundle ~2.520s.
- `pip check`, Alembic head/check, and credential-output security check passed; credential leakage detected: NO.

### Boundary After Completion

M7 must consume M6's KPI service/query contracts; it must not independently reimplement KPI formulas. M6 does not implement a Streamlit UI, dashboard layout/CSS, Data Quality dashboard presentation, AI insights, or M9 orchestration.

## M7 — Streamlit Dashboard — COMPLETE

### Status and Commits

- **Status:** COMPLETE
- **Implementation commit:** `acad75694ff5f776d74401e10da9e89c5855949a`
- **Supporting M4 compatibility commit:** `adfe4658705d6827b71906645f5f1798216327e7` (nullable PyArrow strings; separate from M7 dashboard business functionality)
- **Alembic head:** `f6a7b8c9d0e1`; M7 introduced no migration.

### Objective

Provide a read-only Streamlit presentation layer consuming the verified M6 `KPIService` and bounded PostgreSQL operational queries.

### Implemented

- Streamlit 1.65.0 provides eight-page navigation: seven functional analytical/operational pages and an AI Insights placeholder for M8. Plotly 7.1.0 provides interactive charts.
- M6 `KPIService` supplies canonical KPI values, trends, and breakdowns; reusable KPI cards, charts, and supporting tables present them without duplicating formulas.
- Shared and domain-specific filters persist in session state. Resource/data caching and manual refresh support controlled requery.
- Read-only operational queries supply Data Quality evidence, run history, and analytical freshness. No-load, legitimate-zero, filtered-empty, and stale states remain distinct.
- Inventory discloses its `order_date_proxy` date basis; freight uses neutral units; operational timestamps use UTC where applicable. Errors are sanitized and layouts are responsive.

### Verification and Boundary

- Full regression suite: 216 passed, 5 intentional skips, 0 failures. Official M7 100,000-row test: 1 passed in 290.05 seconds.
- Populated visual review passed across all eight pages at 1440px, 1024px, and 390px. The temporary 4,000-row dataset was loaded, reviewed, and cleaned; all 16 relevant tables were empty afterward, all four M6 views remained, and Alembic head was `f6a7b8c9d0e1`.
- The native Streamlit mobile sidebar may remain open after navigation until manually closed; this is a minor, nonblocking limitation.
- At M7 closeout, AI generation and full end-to-end orchestration remained M8 and M9 work respectively.

## M8 — AI Insights — COMPLETE

### Status and Baseline

- **Status:** COMPLETE; implementation baseline `7be0f7b82201bd5f6858097390b190327c0594f1`.
- **Implementation commits:** M8-A `038b434`, M8-B `ff3a510`, M8-C `28fe5ae`, followed by targeted validation and structured-code corrections through the baseline above.
- **Alembic head:** `a91d6e4c2b8f`; four M6 analytical views preserved.

### Implemented

- M8-A captures bounded M6 evidence and persists a separate AI generation lifecycle without altering `ANALYTICS_READY` ingestion runs or analytics business data. KPI evidence is a cumulative snapshot at capture, associated with the latest eligible run rather than limited to that run's rows.
- M8-B uses Groq `openai/gpt-oss-20b`, prompt `m8b-prompt-v5`, and strict output schema `m8b-output-v3`. Groq selects seven approved observation codes across six category fields and cites evidence IDs. Python validates the code/evidence relationship, derives suggested checks, and renders advisory wording; authoritative KPI values, units, and dates remain M6 evidence.
- M8-C provides an explicit `Generate Insights` action, saved finding and evidence display, historical labeling, and safe generation messages in the Streamlit AI Insights page. Matching saved successes are reused; prior attempts remain history. Optional finding categories may be empty. The output field is `possible_drivers`, not the earlier `drivers` concept.
- At M8 closeout, automatic AI triggering and ingestion-run `AI_PENDING`/`COMPLETED` transitions remained M9 work.

### Final Acceptance and Cleanup

- A real Groq generation passed strict structured-code and evidence validation, persisted successfully, and rendered in the populated AI Insights dashboard. Desktop and mobile layouts passed review; page reload made no new provider request. The live response was not required to populate every optional category.
- After deleting only 33 acceptance test-owned rows, all 17 application tables matched their original empty baseline. Four M6 views and Alembic revision `a91d6e4c2b8f` were unchanged.
- Final normal regression: **407 passed, 5 intentional skips, 0 failures**. Focused AI PostgreSQL integration: **13 passed**. Alembic check, PostgreSQL smoke, and pip check passed. The opt-in 100K tests were not rerun during final verification.

## M9 — End-to-End Automation — COMPLETE

### Implementation and Recovery

- **Implementation baseline:** `85825502db863da492002e0c168100a0dc6ff232`; M9-A1, M9-A2, and M9-B committed; M9-C verification passed.
- The watcher hands persisted M3 run IDs to a bounded M9 worker. Startup sweeps incomplete runs; one PostgreSQL advisory lock protects worker ownership and lock loss stops work.
- M4 atomically persists DQ evidence, stage completion, and `ops.etl_checkpoints`. Read-only reconstruction verifies archive identity/integrity, transformation and settings identity, accepted-data and DQ fingerprints, and counts. Missing legacy checkpoints and mismatches require manual recovery; DQ records are not duplicated.
- M5 retains transactional, idempotent loading. M6 verifies KPI readiness and remains the KPI authority; the existing dashboard reads the resulting analytics.
- `AUTOMATIC_AI_GENERATION` defaults to disabled. When enabled, the worker reuses M8 `AIInsightService`; manual generation remains available. Loaded runs progress from `ANALYTICS_READY` to `COMPLETED` directly when AI is skipped, or through `AI_PENDING` when enabled. `COMPLETED` records the end of processing and does not guarantee AI success. AI generations retain separate `PENDING` / `SUCCEEDED` / `FAILED` history. Known failures remain visible; ambiguous provider outcomes require review and are not automatically replayed. AI failure does not invalidate loaded analytics.

### Migration and Verification

- Migration `d4f82c9a17b3` added the M4 checkpoint table. It was applied and verified on primary `supply_chain_analytics` after a complete custom-format backup and successful isolated restore test; the verified backup was retained. Four M6 views remained unchanged.
- M9-C isolated regression: **460 passed, 5 opt-in skips**. Focused verification separately passed **97 tests**. Two older M8 integration modules were excluded from the current-schema regression and passed **13 tests separately** at their pinned `a91d6e4c2b8f` revision.
- Primary acceptance: one CSV detected by the native watcher; **3 source, 3 accepted, 0 quarantined**, **36 analytics rows** loaded, all **6 KPI queries** succeeded, and final run status `COMPLETED`. Worker restart created no duplicate records. Automatic AI was disabled, **zero Groq calls** occurred, and dashboard read-only checks passed. Live automatic Groq generation was not tested.
- Cleanup removed exactly **41 test-owned database rows** and the verified test archive. All **18 application tables** returned to the original zero-row baseline; four M6 views and primary revision `d4f82c9a17b3` remained unchanged. PostgreSQL smoke passed.

## M10 — Hardening & Interview Demo — LOCAL TECHNICAL VERIFICATION COMPLETE

### Scope and evidence

- M10-A1, M10-B, and M10-C1 changes are committed at the pre-documentation `main` baseline `1c7075e03bbac526a0f83d75f827d2f57287503d`. M10-C3 documentation verification passed; it does not establish whole-project operational acceptance.
- M10-A2 measured one end-to-end 100,000-row run on the local 8 GB Windows laptop against isolated PostgreSQL: **98,000 accepted**, **2,000 exact duplicates removed**, and **443,644 relational rows loaded** in **46.50 seconds**. Peak Python private memory was **1.350 GiB** and minimum available system RAM was **1.619 GiB**. All three provisional targets passed; no production optimization was required. The four individual opt-in 100K tests were not all rerun at final head.
- M10-B restricted Windows ACLs for `.env`, archive, and rejected-data locations. The rejected-file handling fix preserves restricted destination inheritance. The ACL backup is local and ignored by Git. Existing environment-based secrets, parameterized queries, deterministic DQ, transaction boundaries, and verified M9 backup/restore remain in force.
- M10-C2 used the actual watcher and M9 worker with the supported polling observer in an isolated demo cluster. July 2026: **4,000 source**, **3,998 accepted**, **2 duplicates removed**, **0 quarantined**, `COMPLETED` in **23.14 seconds**. August: **4,001 source**, **3,999 accepted**, **2 duplicates removed**, **0 quarantined**, `COMPLETED` in **23.86 seconds**. July records remained after August; all twenty M6 KPI results matched July, August, and combined ranges. August's equal-length previous period was July 1-31. All eight dashboard pages rendered; date-scope renders took about **1.45-1.55 seconds**. These are local observations, not service-level targets.
- M10-C2 cleanup used a test-ownership manifest, foreign-key-safe transaction, archive checksum verification, and baseline count comparison. All 18 isolated application tables returned to zero and the disposable cluster was removed. The two demo CSVs and evidence are local ignored `.tmp/m10_c2/` artifacts; they are not part of a Git clone.

### Remaining acceptance

Google Meet screen sharing on the target 8 GB laptop was **deferred by the project owner and not tested**. M10-C2 observed about **1.59 GiB** available RAM with browser, dashboard, and PostgreSQL open, before Meet. A later setup attempt was stopped before services because available RAM was below the 1.5 GiB preflight threshold. This does not negate the prior local two-month verification; it leaves live screen-sharing performance unknown. The PRD definition-of-done criterion for a local reset and interview demonstration **from the final documented commands** has not been separately exercised and reviewed. Documentation verification passed; that reproducibility check remains open before whole-project acceptance.

## Decision Log

| Area | Durable Decision |
|---|---|
| Scope | B2B manufacturing only. |
| Intake | Folder-only intake through `data/inbox/`; Gmail/email ingestion is permanently excluded. |
| Raw Data | Accepted raw CSV is retained as an immutable audit and replay archive. |
| Data Representation | No persisted CSV-to-JSON intermediate. |
| Authoritative Store — original milestone decision | PostgreSQL was authoritative at original M1–M10 delivery; superseded for current local operation by the later SQLite decision below. |
| Data Quality | Deterministic data quality precedes AI; unsafe records are quarantined rather than silently removed. |
| AI | AI is advisory only and cannot modify authoritative records or replace deterministic KPIs. |
| Protected Dataset Assets | Generator business logic, generator seed, sample CSV, and issue manifest require explicit approval before modification. The issue manifest is test-only and must never be loaded as business data. |

### Later authority decision — permanent SQLite (2026-10-29)

The approved migration made permanent SQLite authoritative for the local
single-user application, with twelve business tables, six operational tables and
four analytical views, separate from disposable scratch. Original PostgreSQL
implementations, commits, migrations and measured results above remain historical
facts. PostgreSQL code/dependencies still exist as legacy rollback reference;
the planned SQLite-only future requires separately approved P0 removal. New
SQLite loads do not automatically transfer back to PostgreSQL. Chatbot plans do
not change the twenty canonical KPI definitions or close operational/S6 gates.

This dated supersession records the later durable architecture decision; it does
not rewrite historical milestone verification or mark P0/chatbot work complete.

## Verification Baselines

| Milestone | Commit | Tests | Migration Verification | DB Smoke | pip check |
|---|---|---:|---|---|---|
| M1 | `918891b` | 12 passed | Not applicable | Passed | Clean |
| M2 | `a5399ab` | 35 passed | Upgrade, downgrade, re-upgrade and check passed | Passed | Clean |
| M3 | `b7c260d` | 71 passed | Upgrade, downgrade to M2, re-upgrade and check passed | Passed | Clean |
| M4 | `b262780` | 109 passed, 1 skipped | No migration; Alembic check passed | Passed | Clean |
| M5 | `ed22d3d` | 139 passed, 2 skipped | `c8f2a1d4e6b7`; upgrade, downgrade, re-upgrade and check passed | Passed | Clean |
| M6 | `5b25a6c` | 169 passed, 3 skipped; 100K: 2 passed | `f6a7b8c9d0e1`; Alembic check passed | Passed | Clean |
| M7 | `acad756` | 216 passed, 5 intentional skips; 100K: 1 passed; populated visual review passed | No new migration; head `f6a7b8c9d0e1`; four M6 views preserved | Passed | Clean |

These are historical verified milestone baselines and were not rerun solely for creation of `MILESTONES.md`. The M4 opt-in full 100,000-row ETL test and the M5 opt-in full 100,000-row loading test were executed separately and passed.

## P0 — Recovery Preservation, Historical Verifier, and Supervised Audit

### Status and Baselines

- **Status:** COMPLETED (historical recovery preservation, authenticated verifier v1, shared contracts, lifecycle acceptance, and supervised historical 100K audit Trial 2)
- **Evidence Roots:**
  - P0-B: `/home/susil/sca-p0-b-recovery-20261031` (1.1 GB tar, git-fsck clean, 81 authenticated source files, Python 3.12.3 frozen runtime)
  - P0-C: `/home/susil/sca-p0-c-20261031-8rgyxc44` (standalone SQLite restore audit, 11 checks PASS, restored business data)
  - P0-D3-4 Regression: 314 passed, 0 failed, 0 skipped (`audit-policy-evidence/`)
  - 100K Supervision Trial 1: `/home/susil/sca-p0-100k-supervision/20261102-161852-audit-52ed5a` (stopped by host swap IO guard, cgroup swap was 0)
  - 100K Supervision Trial 2: `/home/susil/sca-p0-100k-supervision/20261102-171246-audit-1ee416` (PASS, elapsed 431.37s, cgroup peak memory 929,112,064 bytes, swap 0, inputs unchanged, cleanup PASS)

### Objective

Preserve forensic verification assets, decouple historical recovery from live application startup, establish authenticated execution of frozen historical source in an isolated subprocess (`historical_v1.py`), enforce scale compatibility up to 100,000 rows / 1,800 seconds, and prove supervised historical 100K audit execution.

### Implemented

- SHA-256 pinned JSON profile pinning 81 verified historical source files, dependency manifest, and 11 identity inputs.
- Authenticated subprocess runner (`-I -B`) verifying source fingerprints before and after execution, stripping env, and blocking network/PostgreSQL access.
- `HistoricalAuditPolicy` context manager for explicit row and timeout limits (default 5,000 / 180s; explicit policy up to 100,000 / 1,800s).
- Mixed backup and restore verification; 3-month simulated lifecycle acceptance.
- Supervised systemd cgroup execution harness under `/home/susil/sca-p0-100k-supervision` with 2 GiB memory cap, 256 MiB swap cap, and 1-second telemetry.

### Boundary After Completion

P0 recovery and historical audit are verified. P0-CUTOVER and CHATBOT-M1 through CHATBOT-M5 are completed. The runtime agent harness (CHATBOT-M5H) is partitioned into AGENT-M1..AGENT-M8, followed by AGENT-M9 acceptance (former CHATBOT-M6), governed by PRD §16.2–§16.5.

## Rules for Maintaining This History

1. Update this file only after milestone implementation has been verified.
2. Record the baseline commit only after that milestone has actually been committed.
3. Never silently rewrite previously verified historical results.
4. If historical information requires correction, record the correction clearly.
5. Record verified facts, not speculative implementation plans.
6. Do not include credentials, secrets, raw tokens, passwords, or database URLs.
7. Do not use this file as a debugging diary.
8. Avoid giant file listings or low-value temporary implementation details.
9. Major durable architecture decisions may be recorded between milestones.
10. Current source code and migrations override historical descriptions when implementation evolves.
11. Canonical requirements remain in the PRD.
12. Engineering policy remains in `RULES.md`.
13. Architecture details remain in `ARCHITECTURE.md`.
