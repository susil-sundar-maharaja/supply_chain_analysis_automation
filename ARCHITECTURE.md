# B2B Manufacturing Supply Chain Analysis Automation — Architecture

## Current SQLite application contract — S5-F2, 2026-10-29

The approved local single-user default is now SQLite. This section supersedes
PostgreSQL-default statements in the retained M1–M10 baseline below. PostgreSQL
code, migrations and historical results remain rollback reference, not setup
prerequisites. No server, port, database username/password or service startup is
part of normal execution. A pre-existing `DATABASE_URL` cannot select a backend;
only explicit `SCA_BACKEND=postgresql` selects the retained legacy path.

Both the folder watcher and all eight dashboard pages use shared typed settings.
The default durable file is `<home>/SupplyChainAnalytics/database/application.sqlite`;
scratch is separate at `<home>/SupplyChainAnalyticsScratch`. Explicit first-time
`python -m supply_chain_analytics.sqlite_ops.configuration initialize` creates new
storage exclusively and activates WAL under an OS worker lease. Normal startup
never initializes, replaces or upgrades a missing/damaged/foreign/incompatible
database. Versioned SQLite migrations and schema checks live in
`database/sqlite_schema.py` and `database/sqlite_storage.py`; PostgreSQL Alembic
revisions do not run on SQLite startup.

SQLite is authoritative for twelve business tables, six operational tables and
four analytical views. The immutable raw archive stays separate. Bounded source
batches (at most 5,000), internal chunks (at most 128), global DQ/quarantine,
atomic loading, checkpoint validation, idempotent replay, restart recovery, worker
coordination, backup/restore, all twenty KPI formulas/contracts and eight pages
retain their reviewed behavior. The dashboard uses one read snapshot per render.
Groq consumes bounded advisory evidence and saves generation history in SQLite;
automatic generation defaults to disabled. Backup/restore requires separate
private backup storage and immutable archives and restores exclusively into new
storage. Rollback after new SQLite loads requires a reviewed replay/transfer plan.

Small-data offline acceptance is the S5-F2 gate; 100K resources belong to S6.
Windows execution, live Groq, cloud/multi-user hosting and the existing quarantine-
denominator business-policy question remain separate open gates. See README for
current setup and BATCH_OPTIMIZATION_PLAN.md for verified results.


## 1. Purpose and Scope

This document describes how technical components connect, where data is owned, and which responsibilities belong to each milestone. It complements the canonical PRD without replacing its product requirements.

## 2. Architecture Status Legend

- **IMPLEMENTED:** Present in the verified M1-M9 baseline.
- **VERIFIED:** M10 local hardening, performance, monthly demo, and documentation; operational acceptance remains open.
- **DEFERRED:** Google Meet screen-sharing rehearsal; not tested.

## 3. System Context

The business or data user supplies one CSV through the monitored local folder. The application owns intake, deterministic processing, persistence, analytics, and optional advisory insights. Gmail and all other email intake are out of scope.

```mermaid
flowchart LR
    U[Business or data user] --> I[data/inbox]
    I --> A[Folder watcher and M9 worker]
    A --> P[(PostgreSQL)]
    P --> V[M6 row-safe analytical views - IMPLEMENTED]
    V --> K[M6 KPI/query service - IMPLEMENTED]
    K --> S[Streamlit and Plotly dashboard - M7 IMPLEMENTED]
    P -->|ops read-only| S
    K --> G[Bounded M8 evidence snapshot - IMPLEMENTED]
    S -->|manual Generate Insights| G
    A -->|optional automatic request| G
    G --> R[Groq structured codes - M8 IMPLEMENTED]
    R --> X[Python evidence validation and advisory rendering]
    X --> H[(Saved AI generation history)]
    H --> S
```

## 4. End-to-End Architecture

Implemented components extend from immutable archive and run registration through durable ETL/DQ checkpoints, normalized PostgreSQL loading, the read-only M6 KPI layer, the M7 dashboard, and manual or optional automatic M8 AI Insights. M9 connects those stages; M10 has locally verified hardening, performance, and a two-month demo without changing these component boundaries.

```mermaid
flowchart LR
    C[CSV] --> I[data/inbox]
    I --> W[Folder watcher - IMPLEMENTED]
    W --> S[M3 ingestion, SHA-256, idempotency and archive]
    S -->|persisted run ID| O[M9 bounded worker and recovery sweep]
    O --> E[M4 ETL and DQ]
    E --> C[(ops.etl_checkpoints and DQ evidence)]
    C -->|verified reconstruction on restart| L[M5 transactional loader]
    E -->|accepted rows| L
    L --> P[(PostgreSQL analytics)]
    P --> AV[M6 analytical views]
    AV --> K[M6 KPI readiness and query service]
    K --> D[M7 Streamlit dashboard]
    P -->|ops read-only| D
    K --> G[M8 bounded evidence]
    D -->|manual request| G
    O -->|optional automatic request| G
    G --> R[Groq approved codes and evidence IDs]
    R --> X[Python validation and advisory rendering]
    X --> H[(ops.ai_insight_generations)]
    H --> D
```

## 5. Data Ownership

- **Raw file:** The archived CSV is immutable audit and replay input.
- **Operational metadata:** The PostgreSQL `ops` schema owns file identity, runs, DQ evidence, quarantine lifecycle, and M4 recovery checkpoints.
- **Authoritative cleaned business data:** The PostgreSQL `analytics` schema owns normalized accepted records after M5.
- **Quarantine and DQ:** `ops` records why a row was corrected, flagged, excluded, or quarantined.
- **KPI outputs:** Deterministic derived analytical contracts own formulas, denominators, exclusions, and drill-down reconciliation.
- **AI output:** `ops.ai_insight_generations` stores advisory snapshots, output, and generation history separately from ingestion-run status; it cannot modify authoritative data or replace deterministic KPIs.

## 6. Current Implemented Architecture - M1 to M9

**IMPLEMENTED:** Typed settings resolve project-relative paths and protect the database URL as a secret. Standard logging writes structured context to console and rotating local files with basic credential redaction. The database layer provides a lazy PostgreSQL engine, SQLAlchemy Core metadata, schema-qualified tables, Alembic migrations, and a connection smoke test.

The folder watcher performs a non-recursive startup scan and translates create, modify, and move notifications into a bounded queue. Its ingestion thread calls the reusable `IngestionService`, then passes persisted run IDs to the separate bounded `PipelineWorker`; event handlers do not process files. `IngestionService` owns path safety, file stability, file-level validation, streaming SHA-256, archive integrity, rejection, cleanup, and intake restart recovery. `IngestionRepository` owns M3 persistence and does not write analytics business tables.

M4 reads an immutable archived CSV, validates and transforms it deterministically, returns accepted validated data in an `ETLResult`, and atomically persists DQ/quarantine evidence, the run transition, and an `ops.etl_checkpoints` recovery record. The checkpoint includes accepted-data and DQ fingerprints, transformation/settings identity, and reconciliation counts. It preserves source-row identity and does not write analytics business tables.

M5 consumes the validated `ETLResult`, maps all 69 canonical columns into 12 normalized analytics tables, and loads them through transaction-scoped temporary tables, psycopg COPY, and set-based PostgreSQL merges. Conservative master merging, immutable facts, conflict and FK validation, per-table reconciliation, and successful-run idempotency execute inside one atomic batch transaction.

M6 adds 20 canonical KPI contracts over PostgreSQL using parameterized SQLAlchemy aggregate queries and four row-safe analytical views: `analytics.vw_production_performance`, `analytics.vw_inventory_health`, `analytics.vw_delivery_performance`, and `analytics.vw_freight_cost_analysis`. Immutable filters/results support trends, supported breakdowns, and previous-period comparisons, with filter validation. KPI calculations aggregate in PostgreSQL; M6 does not use pandas full-table KPI computation or duplicate formulas in UI code. Weighted ratios use ratio-of-sums, and service metrics preserve order-line grain across split shipments. KPI-specific business dates and eligibility are defined in the PRD. M6 is read-only and leaves `ANALYTICS_READY` unchanged; it does not render a dashboard, call AI, or provide full end-to-end orchestration.

M7 introduced an eight-entry Streamlit dashboard with an AI Insights placeholder. M8 made that page functional through an explicit `Generate Insights` action, saved generation history, and M6 evidence references. The M8 migration `a91d6e4c2b8f` added AI persistence. M9 added guarded `AI_PENDING` and `COMPLETED` run transitions and migration `d4f82c9a17b3` for M4 checkpoints; that revision is applied and verified on primary `supply_chain_analytics` after backup and isolated restore verification. The four M6 views remain unchanged.

## 7. Folder Ingestion Architecture

```mermaid
flowchart TD
    E[Watchdog event or startup scan] --> Q[Bounded deduplicating queue]
    Q --> W[Single worker]
    W --> S[Stability and readability checks]
    S --> V[Safe path and file validation]
    V --> H[Streaming SHA-256]
    H --> R[Register or resume ingestion run]
    R --> D{Canonical content exists?}
    D -->|No| A[Copy and verify immutable archive]
    A --> N[Attach canonical file and mark RECEIVED]
    D -->|Yes| U[Reuse canonical file and mark DUPLICATE]
    V -->|Deterministic invalid input| J[Move to rejected and write reason sidecar]
    S -->|Recoverable technical failure| F[Mark FAILED and retain recoverable source]
    N --> C[Remove inbox copy]
    U --> C
```

Repeated notifications for an active path are collapsed while queued. Repository uniqueness and checksum identity provide the durable concurrency boundary.

## 8. File Lifecycle and Ingestion States

- `data/inbox/`: temporary ownership while a receipt is being stabilized or remains recoverable.
- `data/archive/YYYY/MM/`: immutable accepted raw content named with its full checksum and sanitized filename.
- `data/rejected/`: deterministic file-level rejection plus a machine-readable reason sidecar.

Current states are:

- `RECEIVED`: new canonical content is archived and ready for ETL.
- `DUPLICATE`: content already has a canonical file and no second archive is created.
- `REJECTED`: deterministic file-level validation makes processing unsafe.
- `FAILED`: an unexpected technical failure occurred and recovery evidence is preserved.

## 9. PostgreSQL Architecture

The `ops` schema owns ingestion, audit, data-quality, and quarantine lifecycle. The `analytics` schema owns normalized manufacturing masters and transactions. Application objects are explicitly schema-qualified. Alembic owns schema evolution; its version table remains in `public`.

M2 created analytics tables and constraints, M3 deliberately left analytics business tables empty, and M5 now owns authoritative normalized production loading.

## 10. Entity Relationship Overview

Current operational tables:

- `ops.ingestion_files`
- `ops.ingestion_runs`
- `ops.data_quality_events`
- `ops.quarantined_records`

Current analytics masters:

- `analytics.customers`
- `analytics.products`
- `analytics.suppliers`
- `analytics.plants`
- `analytics.warehouses`
- `analytics.carriers`
- `analytics.vehicles`

Current transactional tables:

- `analytics.orders`
- `analytics.order_lines`
- `analytics.production_records`
- `analytics.inventory_fulfillment`
- `analytics.shipments`

```mermaid
erDiagram
    INGESTION_FILES ||--o{ INGESTION_RUNS : identifies
    INGESTION_RUNS ||--o{ INGESTION_RUNS : replay_of
    INGESTION_RUNS ||--o{ DATA_QUALITY_EVENTS : records
    INGESTION_RUNS ||--o{ QUARANTINED_RECORDS : quarantines
    QUARANTINED_RECORDS o|--o{ DATA_QUALITY_EVENTS : explains
    INGESTION_RUNS ||--o{ CUSTOMERS : traces
    INGESTION_RUNS ||--o{ PRODUCTS : traces
    INGESTION_RUNS ||--o{ SUPPLIERS : traces
    INGESTION_RUNS ||--o{ PLANTS : traces
    INGESTION_RUNS ||--o{ WAREHOUSES : traces
    INGESTION_RUNS ||--o{ CARRIERS : traces
    INGESTION_RUNS ||--o{ VEHICLES : traces
    CUSTOMERS ||--o{ ORDERS : places
    ORDERS ||--|{ ORDER_LINES : contains
    PRODUCTS ||--o{ ORDER_LINES : identifies
    SUPPLIERS ||--o{ ORDER_LINES : supplies
    ORDER_LINES ||--o{ PRODUCTION_RECORDS : produces
    PLANTS ||--o{ PRODUCTION_RECORDS : operates
    ORDER_LINES ||--o| INVENTORY_FULFILLMENT : fulfills
    WAREHOUSES ||--o{ INVENTORY_FULFILLMENT : stocks
    ORDER_LINES ||--o{ SHIPMENTS : ships
    CARRIERS ||--o{ SHIPMENTS : carries
    VEHICLES ||--o{ SHIPMENTS : transports
```

The diagram is intentionally conceptual; current SQLAlchemy metadata and migrations remain authoritative for columns, nullability, constraints, and exact cardinality enforcement.

## 11. M4 - ETL and Data Quality Architecture [IMPLEMENTED]

M4 begins from the immutable archived CSV and produces validated, traceable processing results:

```text
archived raw input
  -> parser and explicit type coercion
  -> Pandera schema validation
  -> deterministic business rules
  -> correction only when safe
  -> advisory flags
  -> accepted validated DataFrames
  -> quarantined records and DQ events
  -> source/accepted/quarantined/duplicate reconciliation
```

The accepted `ETLResult` staging representation is transient and controlled. M4 retains source-row identity and does not load authoritative analytics tables. DQ/quarantine persistence is operational evidence, not production business loading.

## 12. M5 - PostgreSQL Loading Architecture [IMPLEMENTED]

M5 consumes the M4 `ETLResult` directly and maps all 69 canonical business columns into deterministic frames for seven masters and five transaction tables. It streams those frames through psycopg COPY into fixed, transaction-scoped temporary tables and performs set-based PostgreSQL merges on the same SQLAlchemy-managed connection.

Master records allow deterministic null-to-value enrichment but reject conflicting non-null attributes. Transactional facts are immutable: identical existing facts are no-ops and changed facts fail the batch. Conflict checks, targeted FK validation, merges, reconciliation, and the transition from `TRANSFORMING` through `LOADING` to `ANALYTICS_READY` occur inside one atomic transaction. A successful same-run replay returns controlled already-loaded behavior without adding rows.

At the M5 boundary, `ANALYTICS_READY` meant normalized relational data was ready for M6; it did not mean KPI calculations or analytical views existed. M6 leaves this state unchanged. Shipment `pickup_timestamp` and `delivered_timestamp` preserve timezone-naive source wall-clock values; operational and audit timestamps retain their separately defined timezone-aware semantics.

## 13. M6 - KPI Architecture [IMPLEMENTED]

M6 owns twenty deterministic KPI formulas, parameterized SQLAlchemy queries with PostgreSQL-side aggregation, and four row-safe analytical views: `analytics.vw_production_performance`, `analytics.vw_inventory_health`, `analytics.vw_delivery_performance`, and `analytics.vw_freight_cost_analysis`. Immutable filter/result contracts support filters, trends, supported breakdowns, and previous-period comparisons, with filter validation. No pandas full-table KPI computation is used. Critical service metrics use split-shipment-safe order-line grain; six weighted ratio-of-sums KPIs are Production Attainment, Good Yield, Defect Rate, Damage, Freight Cost/kg, and Vehicle Utilization. KPI-specific date basis, eligibility, exclusions, and units are defined in the PRD. M6 is read-only and leaves `ANALYTICS_READY` unchanged. M7 must consume these contracts, not query raw tables to recalculate or duplicate KPI formulas.

## 14. M7 - Dashboard Architecture [IMPLEMENTED]

`src/supply_chain_analytics/dashboard/app.py` is the Streamlit entrypoint; `dashboard/pages/` contains eight pages selected through native Streamlit sidebar navigation. M7 delivered seven analytical/operational pages; M8 completed AI Insights. Shared `state.py` builds page-appropriate M6 filters from session state; `components.py` renders KPI cards, Plotly charts, tables, empty states, and sanitized errors.

Shared `queries.py` delegates business KPIs, trends, and breakdowns to M6 `KPIService`. It also makes bounded, page-scoped, read-only PostgreSQL queries for filter options, Data Quality evidence, run history, and freshness; pages do not reread raw CSV or recalculate KPI formulas. Resource caches hold the engine and KPI service, while data caches use 30–300-second TTLs. Manual refresh clears the data cache and reruns the page. `ANALYTICS_READY` is the successful-load boundary even if `completed_at` is null; a newer incomplete or failed run is shown as stale without mislabeling `received_at` as completion. Presentation remains responsive. M7 introduced no migration; at M7 closeout, Alembic head was `f6a7b8c9d0e1`.

## 15. M8 - AI Insights Architecture [IMPLEMENTED]

`AIInsightService.generate()` supports a manual `Generate Insights` action for the latest eligible analytical run and M9's optional automatic request. A read-only repeatable-read transaction uses M6 `KPIService` to capture bounded, cumulative analytical evidence and run-scoped DQ counts. The snapshot is associated with that run, but its aggregate KPIs need not come solely from that run's rows. Evidence IDs are unique; the snapshot is limited to 16 KiB. Page-local filters retain each M6 domain's supported scope.

The service claims a separate generation record before inference, then closes database transactions while Groq responds. Groq model `openai/gpt-oss-20b` uses prompt `m8b-prompt-v5` and strict schema `m8b-output-v3`. It selects from seven approved observation codes across six categories and cites evidence IDs; it does not write prose, numbers, units, dates, or suggested checks. Python validates the code's category, evidence kind, KPI/domain, non-null values, conditions, and filter/date meaning. Python derives each suggested check and renders the advisory `ValidatedInsight`; M6 values remain authoritative. The six output fields are `executive_summary`, `positive_signals`, `risks`, `possible_drivers`, `recommended_checks`, and `data_quality_caveats`. The executive summary is mandatory; optional arrays may be empty.

`ops.ai_insight_generations` stores the evidence snapshot, validated output, request identity, token usage when available, and safe failure state. Its `PENDING`, `SUCCEEDED`, and `FAILED` lifecycle is separate from ingestion-run status. The request key includes run, filters, evidence, model, prompt, and schema versions; matching successful requests are reused and prior attempts remain historical records. The AI Insights page displays saved findings and their saved M6 evidence, labels different-filter output as historical, and makes no provider call on reload. Provider or output failure does not mutate analytics; M9 may finish a run after a recorded known AI failure while preserving that failure in generation history.

## 16. M9 - End-to-End Processing and Recovery [IMPLEMENTED]

The bounded `PipelineWorker` receives persisted M3 run IDs and periodically sweeps incomplete folder runs, including at startup. It checks for the M9-A1 schema, acquires one PostgreSQL advisory lock, and stops if lock ownership is lost. M3 checksum identity and M5 transactional merge keep ingestion and loading idempotent. M4 persists DQ evidence and its checkpoint together, so completed M4 evidence is not reinserted on replay.

For a `TRANSFORMING` run, read-only M4 reconstruction checks the registered archive path, size and SHA-256; transformation and settings identity; accepted-data and DQ fingerprints; and persisted counts. Missing legacy checkpoints, altered evidence, unsafe run states, or unresolved AI outcomes require manual recovery. An interrupted `VALIDATING` run is retried only when it has no checkpoint or DQ evidence. M5 loads atomically, M6 verifies KPI readiness, and optional automatic AI reuses M8 `AIInsightService`. `AUTOMATIC_AI_GENERATION` defaults to disabled. Loaded analytics stay valid after AI failure; ambiguous provider requests are never automatically replayed.

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> VALIDATING
    VALIDATING --> TRANSFORMING
    TRANSFORMING --> LOADING
    LOADING --> ANALYTICS_READY
    ANALYTICS_READY --> AI_PENDING
    ANALYTICS_READY --> COMPLETED: AI skipped
    AI_PENDING --> COMPLETED: generated or skipped
    RECEIVED --> DUPLICATE
    RECEIVED --> REJECTED
    RECEIVED --> FAILED
    VALIDATING --> REJECTED
    VALIDATING --> FAILED
    TRANSFORMING --> REJECTED
    TRANSFORMING --> FAILED
    LOADING --> FAILED
    AI_PENDING --> COMPLETED: AI failure recorded
```

All shown states are implemented. `ANALYTICS_READY` is the successful load checkpoint; `COMPLETED` means pipeline processing ended and does not prove AI success. AI generations retain their own `PENDING` / `SUCCEEDED` / `FAILED` history. Dashboard operational reads and manual AI selection recognize `ANALYTICS_READY`, `AI_PENDING`, and `COMPLETED`. M6 remains the sole KPI authority.

### M10 local verification and operational boundary

The local implementation uses PostgreSQL 18. M10-A2 processed 100,000 source rows against an isolated PostgreSQL instance: 98,000 accepted, 2,000 exact duplicates removed, and 443,644 relational rows loaded in 46.50 seconds. Peak Python private memory was 1.350 GiB; minimum available system RAM was 1.619 GiB. No production optimization was required. The four individual opt-in 100K tests were not all rerun at the final head.

M10-C2 exercised the same folder watcher, worker, M4 checkpoint, M5 load, M6 queries, and eight-page Streamlit dashboard with separate July and August 2026 CSVs. The supported polling observer processed both; an immediate post-start drop with the native observer did not register in that test and was not isolated as a production defect. Successful August ingestion retained July data. Date-range filters selected July, August, or both; KPI-specific business dates still govern each metric, including inventory's `order_date_proxy`. KPI cards use equal-length previous-period comparisons where supported: August 1-31 compared with July 1-31. The dashboard has no dedicated calendar-month selector, Last 30/60 Days presets, or universal month-over-month control. Deleting a source CSV does not remove already loaded PostgreSQL rows.

M10 hardening includes restricted local Windows ACLs for `.env`, accepted archives, and rejected inputs; rejected-file moves preserve restricted destination inheritance. The ACL backup is local and ignored by Git. Environment-based secrets, parameterized SQLAlchemy queries, path containment, deterministic DQ, checkpoint identity and archive verification, transactional loading, duplicate protection, startup recovery, and separate AI generation history remain the security and reliability boundaries. The M9 database backup was verified through an isolated restore and retained; no backup contents or credentials belong in documentation. Ambiguous Groq requests require manual review rather than automatic replay.

The Google Meet rehearsal on the 8 GB laptop was deferred and has not been tested. With a browser, dashboard, and isolated PostgreSQL open, M10-C2 observed about 1.59 GiB available RAM before Meet. Screen-sharing responsiveness is therefore an unverified operational risk, not an accepted performance result.

## 17. Cross-Cutting Concerns

- **Configuration:** Typed environment settings with safe defaults and no secret disclosure.
- **Logging:** Structured stage, severity, run ID, and safe error context.
- **Traceability:** Files, runs, DQ evidence, loaded records, KPIs, and AI output connect to an ingestion run where applicable.
- **Errors and retry:** Deterministic failures are recorded once; only transient technical failures receive bounded retry.
- **Idempotency:** Event identity and SHA-256 prevent duplicate canonical intake; M4 avoids duplicate DQ persistence and M5 repeated loads add no rows.
- **Recovery:** Startup scans, persisted-run sweeps, checkpoint verification, immutable archives, advisory locking, and database transactions support restart safety; ambiguous outcomes require manual review.
- **Security:** Secrets remain outside source control; paths are constrained; logs and AI payloads minimize sensitive content.
- **Performance:** The primary workload is about 100,000 rows on an approximately 8 GB RAM development machine. Processing favors bounded memory, vectorization, bulk loading, and evidence-based chunking.
- **Observability:** Major stages should expose timing or duration telemetry where practical; the owning milestone defines persistence.

## 18. Dependency Direction

- Dashboard code depends on analytical/KPI query contracts, never raw files.
- AI depends on curated analytics, never raw operational persistence or full raw datasets by default.
- ETL/DQ does not depend on dashboard or AI modules.
- Domain and database modules must not import UI code.
- Ingestion detects and registers files but does not implement ETL business rules.
- Database migrations depend on approved metadata design, not runtime UI behavior.

## 19. Repository Structure

```text
data/
  inbox/                 monitored intake
  archive/               immutable accepted raw files
  rejected/              rejected files and reason sidecars
  sample/                protected synthetic dataset and test oracle
migrations/              Alembic environment and revisions
scripts/                 protected dataset generator and utilities
src/supply_chain_analytics/
  ai/                    implemented M8 insight service and history
  config/                implemented typed settings
  dashboard/             implemented M7 Streamlit pages, queries, state, and components
  database/              implemented connection and schema metadata
  etl/                   implemented M4 parsing, validation, DQ, reconciliation, and handoff
  ingestion/             implemented M3 folder ingestion
  loading/               implemented M5 relational mapping and PostgreSQL loading
  kpi/                   implemented M6 KPI service and query contracts
  orchestration/         implemented M9 bounded worker and recovery
  utils/                 implemented shared logging
tests/                   unit and PostgreSQL integration tests
```

## 20. Component Boundaries and Non-Responsibilities

- **Folder watcher:** Enqueues candidate paths and passes persisted run IDs to M9; it must not perform business validation or database loading.
- **IngestionService:** Owns file-level intake; it must not parse business rows or calculate KPIs.
- **IngestionRepository:** Persists receipt metadata; it must not write analytics business records.
- **ETL/DQ:** Produces accepted and quarantined results; it must not render UI, call AI, or silently invent data.
- **Loading layer:** Persists already validated data; it must not redefine DQ or KPI formulas.
- **KPI layer:** Computes deterministic analytics; it must not depend on AI output.
- **Dashboard:** Presents database-backed results; it must not treat raw CSV or AI text as authoritative.
- **AI service:** Explains curated results; it must not modify authoritative records or replace deterministic calculations.
