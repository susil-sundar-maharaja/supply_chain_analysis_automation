# B2B Manufacturing Supply Chain Analysis Automation — Architecture

## Current SQLite application contract — aligned 2026-10-30

The approved local single-user default is now SQLite. Active sections below
describe permanent SQLite. Explicitly labeled historical
M1–M10/PostgreSQL sections preserve their original baseline. P0-PG2 has
reportedly retired PostgreSQL runtime paths in this isolated candidate. No
PostgreSQL server, database account, or service startup is part of normal
execution. A pre-existing `DATABASE_URL` cannot select a backend;
`SCA_BACKEND=postgresql` is not a supported rollback procedure in this candidate.

Both the folder watcher and all eight dashboard pages use shared typed settings.
The default durable file is `<project>/storage/database/application.sqlite`;
scratch is separate at `<project>/storage/scratch` (`storage/` is git-ignored).
When the database file does not exist, the watcher and dashboard create a new empty
database on first start (DEMO-M1) through the same exclusive initializer as
`python -m supply_chain_analytics.sqlite_ops.configuration initialize`, under a
short creation lock plus the OS worker lease. Startup never initializes over,
replaces, repairs or upgrades an existing, damaged, foreign or incompatible
database. Versioned SQLite migrations and schema checks live in
`database/sqlite_schema.py` and `database/sqlite_storage.py`; PostgreSQL Alembic
revisions do not run on SQLite startup.

SQLite is authoritative for twelve business tables, six operational tables and
four analytical views. The immutable raw archive stays separate. Bounded source
batches (at most 5,000), internal chunks (at most 128), global DQ/quarantine,
atomic loading, checkpoint validation, idempotent replay, restart recovery, worker
coordination, backup/restore, all twenty KPI formulas/contracts and eight pages
retain their reviewed behavior. Ordinary dashboard pages share one read snapshot
per render. The existing AI page uses short evidence/history reads and separate
generation claim/outcome writes; snapshots close before inference.
Groq consumes bounded advisory evidence and saves generation history in SQLite;
automatic generation defaults to disabled. Backup/restore requires separate
private backup storage and immutable archives and restores exclusively into new
storage. Rollback after new SQLite loads requires a reviewed replay/transfer plan.

S5-F2 small-data default cutover is complete (baseline `eb9da9d`). Legacy S6
records 100K output verification but partial overall acceptance: full processor
replay and unfinished-boundary crash/recovery remain open. S6-O1 is closed; its
small-workload measurements do not close those 100K gates.
Windows execution, live Groq, cloud/multi-user hosting and the existing quarantine-
denominator business-policy question remain separate open gates. See README for
current setup and BATCH_OPTIMIZATION_PLAN.md for verified results.


**Current status (2026-11-17):** P0-CUTOVER and CHATBOT-M1 through CHATBOT-M5 are complete.
The runtime agent harness (CHATBOT-M5H) was delivered as AGENT-M1 through AGENT-M8, followed by AGENT-M9 acceptance (former CHATBOT-M6) and audit fixes AGENT-FIX-P0 through P2D, all complete. DASH-M1, QUOTE-M0 and QUOTE-M1 are complete (2026-11-17). Next milestone is QUOTE-M2, then QUOTE-M3 (PROJECT_ROADMAP.md). Normal live Groq dispatch remains disabled. The dated record below is historical.

**Historical stage (2026-11-02):** documentation consolidation and authoritative roadmap alignment (PROJECT_ROADMAP.md).
P0 recovery preservation and supervised historical 100K audit Trial 2 were complete (PASS, 431.37s, peak memory 929 MB, swap 0).
The then-next milestone: P0-R1 (100K historical backup/restore readiness and isolated acceptance),
followed by P0-R2 (reconciliation), P0-PG1..3 (PostgreSQL removal review and code removal), P0-CUTOVER (live integration),
and then Chatbot M1–M6. The chatbot is **NOT YET IMPLEMENTED**.
The chatbot plan defines detailed future scope;
its proposed thresholds, ranking, attribution and budgets remain pending review.
Current status: P0-R1 through P0-PG3 have reported milestone verifications;
P0-CUTOVER is blocked pending live-work backup, full unified regression, native
runtime reproducibility and the operator-approved 15 GiB cutover admission
preflight. The former 25 GiB requirement is superseded for current cutover
planning, and this admission check does not apply to normal application startup.
No live cutover occurred.
Mandatory Code Improvement Advisor review is active (`CODE_IMPROVEMENT_ADVISOR.md`) at each milestone exit.

## 1. Purpose and Scope

This document describes how technical components connect, where data is owned, and which responsibilities belong to each milestone. It complements the canonical PRD without replacing its product requirements.

## 2. Architecture Status Legend

- **IMPLEMENTED:** Current permanent SQLite application and reused original M1–M9 contracts; later SQLite evidence is in the batch plan.
- **LEGACY:** Retained PostgreSQL implementations/history, pending separately approved P0 removal.
- **COMPLETE:** CHATBOT-M1 read-only analytics contracts and 20-KPI query engine.
- **COMPLETE:** CHATBOT-M2 conversational interpretation and session state; normal live dispatch remains disabled.
- **COMPLETE:** CHATBOT-M3 carrier comparisons; 375 regression tests pass.
- **COMPLETE:** CHATBOT-M4 KPI diagnosis recipes and corrective actions; 436 regression tests pass.
- **COMPLETE:** CHATBOT-M5 rolling/calendar periods and business timezone; 473 regression tests pass.
- **COMPLETE:** AGENT-M1..AGENT-M8 runtime agent harness (CHATBOT-M5H; PRD §16.2–§16.5).
- **COMPLETE:** AGENT-M9 security, accuracy, performance, integration & acceptance (former CHATBOT-M6).
- **COMPLETE:** AGENT-FIX-P0..P2D audit fixes and hardening (live harness path, transport pinning, entity scope, typed planner outcome, tracing guard, audit sink, question-part coverage, argument validation, relative-period anchor). Final regression 1153 tests: 1152 passed, 1 Windows skip.
- **COMPLETE:** DASH-M1 monthly freight spend chart on the Delivery and Freight page (PRD §15).
- **COMPLETE:** QUOTE-M0 quotation docs review and QUOTE-M1 synthetic quotation generator (`scripts/generate_carrier_quotations.py`, sample files in `data/quotes/sample/`; PRD §10.5).
- **PLANNED:** QUOTE-M2..M3 transporter quotation intake (`data/quotes/inbox`, `.xlsx`, SQLite revision 2 `carrier_quotes`) and quoted rate in carrier answers (PRD §10.5, §16.3).
- **VERIFIED:** M10 local hardening, performance, monthly demo, and documentation; operational acceptance remains open.
- **DEFERRED:** Google Meet screen-sharing rehearsal; not tested.

## 3. System Context

The business or data user supplies one CSV through the monitored local folder. The application owns intake, deterministic processing, persistence, analytics, and optional advisory insights. Gmail and all other email intake are out of scope.

```mermaid
flowchart LR
    U[Business or data user] --> I[data/inbox]
    I --> A[Folder watcher and M9 worker]
    A --> P[(Permanent SQLite)]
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

Implemented components extend from immutable archive and run registration through durable ETL/DQ checkpoints, normalized permanent SQLite loading, the read-only M6 KPI layer, the M7 dashboard, and manual or optional automatic M8 AI Insights. M9 connects those stages; M10 has locally verified hardening, performance, and a two-month demo without changing these component boundaries.

```mermaid
flowchart LR
    C[CSV] --> I[data/inbox]
    I --> W[Folder watcher - IMPLEMENTED]
    W --> S[M3 ingestion, SHA-256, idempotency and archive]
    S -->|persisted run ID| O[M9 bounded worker and recovery sweep]
    O --> E[M4 ETL and DQ]
    E --> C[(etl_checkpoints and DQ evidence)]
    C -->|verified reconstruction on restart| L[M5 transactional loader]
    E -->|accepted rows| L
    L --> P[(Permanent SQLite business tables)]
    P --> AV[M6 analytical views]
    AV --> K[M6 KPI readiness and query service]
    K --> D[M7 Streamlit dashboard]
    P -->|ops read-only| D
    K --> G[M8 bounded evidence]
    D -->|manual request| G
    O -->|optional automatic request| G
    G --> R[Groq approved codes and evidence IDs]
    R --> X[Python validation and advisory rendering]
    X --> H[(ai_insight_generations)]
    H --> D
```

## 5. Data Ownership

- **Raw file:** The archived CSV is immutable audit and replay input.
- **Operational metadata:** Six SQLite tables own file identity, runs, DQ evidence, quarantine lifecycle, checkpoints and separate AI generation history.
- **Authoritative cleaned business data:** Twelve permanent SQLite business tables own accepted normalized records after atomic M5 loading. Monthly new-key files accumulate history; identical facts are no-ops and changed facts/conflicting masters fail closed. Inbox deletion/restart does not remove history. Capacity is finite and long-history performance must be measured.
- **Quarantine and DQ:** SQLite operational tables record why a row was corrected, flagged, excluded, or quarantined.
- **KPI outputs:** Deterministic derived analytical contracts own formulas, denominators, exclusions, and drill-down reconciliation.
- **AI output:** SQLite `ai_insight_generations` stores advisory snapshots, output, and generation history separately from ingestion-run status; it cannot modify authoritative data or replace deterministic KPIs.

## 6. Current Implemented Architecture — permanent SQLite

Shared typed settings select SQLite by default for watcher and dashboard. A
pre-existing URL cannot switch backends. `sqlite_ops/configuration.py` provides
initialize/check, plus first-start creation of a missing database only; startup never replaces or upgrades storage.
`sqlite_ops/intake.py` reuses folder validation, SHA-256/archive identity and
receipt persistence. `sqlite_ops/processing.py` reuses bounded whole-run ETL/DQ,
commits M4 evidence/checkpoints, then loads twelve business tables atomically.
`sqlite_ops/orchestration.py` coordinates recovery/readiness and optional existing
M8 generation under `sqlite_ops/reliability.py` OS worker ownership and WAL/FULL.
`sqlite_ops/kpi.py` supplies canonical contracts; ordinary dashboard renders borrow
one snapshot, while AI generation closes evidence reads before provider inference.

### Legacy M1–M9 PostgreSQL implementation baseline

The following retained description records the earlier implementation and its
migrations. It does not define the current default backend or authorize rollback.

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

### 7.1 Transporter quotation intake (QUOTE-M2, 2026-11-17; PRD §10.5)

A second, separate intake channel handles `.xlsx` quotations from `data/quotes/inbox` to `data/quotes/archive` or `data/quotes/rejected`. Code lives in `src/supply_chain_analytics/quotes/`:

- `workbook.py` reads one workbook directly with `openpyxl` (read-only, no persisted CSV) and raises whole-file rejects (unreadable, encrypted, macro, size caps, multiple sheets, header mismatch, too many rows, no data rows).
- `validation.py` and `update_rule.py` are pure: row validation against known carriers, customers and shipment locations, and the update rule `decide(valid_rows, current_by_key)`; they read no database and no clock.
- `repository.py` persists to the five quotation tables; each file is applied in one `BEGIN IMMEDIATE` transaction guarded by a SQLite authorizer that allows writes to quote tables only.
- `intake.py` (`QuoteIntakeService`) reuses the shipment file-safety, checksum and content-addressed archive pipeline (`IngestionService` seam) and overrides only file validation (`.xlsx` only, size limit). Runs are `RECEIVED` after archiving and `APPLIED`, `DUPLICATE`, `REJECTED` or `IGNORED` when final; a crash or busy database leaves `RECEIVED` and the next sweep re-applies.
- `cli.py` provides `run-once` (takes the worker lease) and a read-only `status`.

Watcher integration: `FolderWatcher` optionally takes a quote service, schedules the quote inbox non-recursively on the same observer, and handles quote paths on the same single worker thread, never handing them to the shipment pipeline. Startup posts a quote sweep (re-apply `RECEIVED` runs, then rescan the inbox) and `tick()` repeats it every `quote_sweep_seconds` (30). A quote failure is logged and never stops shipment intake; unsafe quote folders disable quotes only. The quote service shares the pipeline worker's database lease.

Boundary: quote code writes only the quotation tables. It never writes shipments, shipment `quarantined_records`, `ingestion_runs`, checkpoints or KPI inputs, and no KPI or dashboard formula reads quote tables in QUOTE-M2.

## 8. File Lifecycle and Ingestion States

- `data/inbox/`: temporary ownership while a receipt is being stabilized or remains recoverable.
- `data/archive/YYYY/MM/`: immutable accepted raw content named with its full checksum and sanitized filename.
- `data/rejected/`: deterministic file-level rejection plus a machine-readable reason sidecar.

Current states are:

- `RECEIVED`: new canonical content is archived and ready for ETL.
- `DUPLICATE`: content already has a canonical file and no second archive is created.
- `REJECTED`: deterministic file-level validation makes processing unsafe.
- `FAILED`: an unexpected technical failure occurred and recovery evidence is preserved.

## 9. Permanent SQLite storage and legacy PostgreSQL

Current permanent storage uses private local `application.sqlite`, twelve business
tables, six operational tables, (from schema revision 2, QUOTE-M2) five quotation tables
(`quote_files`, `quote_intake_runs`, `carrier_quotes`, `carrier_quote_history`, `quote_quarantine`) and four views, with separate disposable ETL scratch.
`database/sqlite_schema.py` freezes revision 1 DDL/digests and defines revision 2 (additive; rev-1 DDL digest unchanged);
`database/sqlite_storage.py` guards schema identity, version/history, drift, FKs,
paths and permissions. Physical tables/views are unqualified; PostgreSQL schema
prefixes do not apply. Explicit operator migrations alone change schema. Source
wall-clock timestamps use canonical naive text; audit times use canonical UTC
text, and decimals use reviewed scaled-integer codecs.

Worker connections require WAL/FULL and bounded waits. Guarded analytics uses
read-only snapshots. Backups use the SQLite backup API, audit archives/checkpoints,
and restore exclusively into new private storage; raw archives remain separate.
There is no implicit replacement, startup upgrade, dual write or automatic transfer. A revision-1 database is moved to revision 2 only by the explicit `sqlite_ops.configuration upgrade` command (one transaction, worker lease required). Backups include the quotation tables; a revision-1 backup is refused by revision-2 code. Because revision 2 changes `database/sqlite_schema.py` and `config/settings.py`, the native M4 logic digest changed; native checkpoints created before revision 2 no longer validate.

### Legacy PostgreSQL schema baseline — still retained

The `ops` schema owns ingestion, audit, data-quality, and quarantine lifecycle. The `analytics` schema owns normalized manufacturing masters and transactions. Application objects are explicitly schema-qualified. Alembic owns schema evolution; its version table remains in `public`.

M2 created analytics tables and constraints, M3 deliberately left analytics business tables empty, and M5 now owns authoritative normalized production loading.

## 10. Entity Relationship Overview

Current operational tables:

- `ingestion_files`
- `ingestion_runs`
- `data_quality_events`
- `quarantined_records`
- `etl_checkpoints`
- `ai_insight_generations`

Current business masters:

- `customers`
- `products`
- `suppliers`
- `plants`
- `warehouses`
- `carriers`
- `vehicles`

Current transactional tables:

- `orders`
- `order_lines`
- `production_records`
- `inventory_fulfillment`
- `shipments`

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

The diagram is intentionally conceptual and omits checkpoint/generation-history edges; current SQLite revision DDL, migration history and storage validation remain authoritative for columns, nullability, constraints, and exact cardinality enforcement.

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

## 12. M5 — Current SQLite loading and legacy baseline

`sqlite_ops/processing.py` reuses reviewed mappings and bounded staging/merge
helpers. M4 evidence/checkpoints commit before one immediate M5 transaction loads
all twelve tables and `ANALYTICS_READY` together. Temporary staging is file-backed;
source ceiling is 5,000 and internal materialization at most 128 rows. Conservative
null-to-value master enrichment, immutable facts, FK/conflict checks, reconciliation
and same-run no-op replay remain. Monthly files append valid new-key history; they
cannot overwrite changed existing facts. Restart uses immutable archives and
compatible checkpoint identities, never rewritten stored hashes.

### Legacy PostgreSQL M5 implementation — retained history

M5 consumes the M4 `ETLResult` directly and maps all 69 canonical business columns into deterministic frames for seven masters and five transaction tables. It streams those frames through psycopg COPY into fixed, transaction-scoped temporary tables and performs set-based PostgreSQL merges on the same SQLAlchemy-managed connection.

Master records allow deterministic null-to-value enrichment but reject conflicting non-null attributes. Transactional facts are immutable: identical existing facts are no-ops and changed facts fail the batch. Conflict checks, targeted FK validation, merges, reconciliation, and the transition from `TRANSFORMING` through `LOADING` to `ANALYTICS_READY` occur inside one atomic transaction. A successful same-run replay returns controlled already-loaded behavior without adding rows.

At the M5 boundary, `ANALYTICS_READY` meant normalized relational data was ready for M6; it did not mean KPI calculations or analytical views existed. M6 leaves this state unchanged. Shipment `pickup_timestamp` and `delivered_timestamp` preserve timezone-naive source wall-clock values; operational and audit timestamps retain their separately defined timezone-aware semantics.

## 13. M6 — Current SQLite KPI architecture

`SQLiteKPIService` reads four row-safe SQLite views through secure storage and
reuses twenty canonical result/filter/eligibility/date contracts. It streams bounded
512-row cursor pages and performs exact Python Decimal aggregation; it does not
load a complete DataFrame or imply all KPI aggregation happens inside SQL. A
bundle shares one snapshot; ordinary page/evidence adapters borrow a common
snapshot across calls. Breakdown limits raise instead of silently truncating.
Dates, nulls, ratio-of-sums and split-line service semantics remain unchanged.
Current carrier filters are non-exclusive `EXISTS` cohorts; canonical carrier
service breakdown remains unsupported. Product-ID and route/location filters are
not present in `AnalyticsFilters`; proposed extensions need reviewed contracts.

### Legacy PostgreSQL M6 implementation — retained history

M6 owns twenty deterministic KPI formulas, parameterized SQLAlchemy queries with PostgreSQL-side aggregation, and four row-safe analytical views: `analytics.vw_production_performance`, `analytics.vw_inventory_health`, `analytics.vw_delivery_performance`, and `analytics.vw_freight_cost_analysis`. Immutable filter/result contracts support filters, trends, supported breakdowns, and previous-period comparisons, with filter validation. No pandas full-table KPI computation is used. Critical service metrics use split-shipment-safe order-line grain; six weighted ratio-of-sums KPIs are Production Attainment, Good Yield, Defect Rate, Damage, Freight Cost/kg, and Vehicle Utilization. KPI-specific date basis, eligibility, exclusions, and units are defined in the PRD. M6 is read-only and leaves `ANALYTICS_READY` unchanged. M7 must consume these contracts, not query raw tables to recalculate or duplicate KPI formulas.

## 14. M7 - Dashboard Architecture [IMPLEMENTED]

`src/supply_chain_analytics/dashboard/app.py` is the Streamlit entrypoint; `dashboard/pages/` contains eight pages selected through native Streamlit sidebar navigation. M7 delivered seven analytical/operational pages; M8 completed AI Insights. Shared `state.py` builds page-appropriate M6 filters from session state; `components.py` renders KPI cards, Plotly charts, tables, empty states, and sanitized errors.

Shared `queries.py` routes SQLite calls through `sqlite_backend.py` to the
permanent KPI service and bounded operational queries for options, DQ, history and
freshness. Ordinary pages share one secure read transaction across the render;
rerun/stop/error releases it. SQLite bypasses legacy PostgreSQL TTL caches and
reopens storage on each render, so newly committed state appears on the next
interaction. There is no cross-render analytical result cache. The AI page uses
short evidence/history reads and separate claim/outcome writes. Pages never reread
raw CSV or duplicate KPI formulas. Existing eight-page navigation and domain-safe
filters remain. Original M7 introduced no migration; its historical Alembic head
was `f6a7b8c9d0e1`.

## 15. M8 - AI Insights Architecture [IMPLEMENTED]

`AIInsightService.generate()` supports a manual `Generate Insights` action for the latest eligible analytical run and M9's optional automatic request. For the current default, `SQLiteAIInsightService` and `build_sqlite_evidence` use one guarded SQLite read transaction and borrowed M6 service connection to capture bounded, cumulative analytical evidence and run-scoped DQ counts. The snapshot is associated with that run, but its aggregate KPIs need not come solely from that run's rows. Evidence IDs are unique; the snapshot is limited to 16 KiB. Page-local filters retain each M6 domain's supported scope.

The service claims a separate generation record before inference, then closes database transactions while Groq responds. Groq model `openai/gpt-oss-20b` uses prompt `m8b-prompt-v5` and strict schema `m8b-output-v3`. It selects from seven approved observation codes across six categories and cites evidence IDs; it does not write prose, numbers, units, dates, or suggested checks. Python validates the code's category, evidence kind, KPI/domain, non-null values, conditions, and filter/date meaning. Python derives each suggested check and renders the advisory `ValidatedInsight`; M6 values remain authoritative. The six output fields are `executive_summary`, `positive_signals`, `risks`, `possible_drivers`, `recommended_checks`, and `data_quality_caveats`. The executive summary is mandatory; optional arrays may be empty.

Current SQLite `ai_insight_generations` stores the evidence snapshot, validated output, request identity, token usage when available, and safe failure state. Its `PENDING`, `SUCCEEDED`, and `FAILED` lifecycle is separate from ingestion-run status. The request key includes run, filters, evidence, model, prompt, and schema versions; matching successful requests are reused and prior attempts remain historical records. The AI Insights page displays saved findings and their saved M6 evidence, labels different-filter output as historical, and makes no provider call on reload. Provider or output failure does not mutate analytics; M9 may finish a run after a recorded known AI failure while preserving that failure in generation history.

## 16. M9 - End-to-End Processing and Recovery [IMPLEMENTED]

The current SQLite automation adapter reuses bounded M9 run dispatch and startup sweeps. `SQLiteWorker` validates permanent schema and holds a kernel-backed OS lease; every leased write checks ownership and a competing worker is refused. Legacy `PipelineWorker` PostgreSQL advisory-lock behavior remains retained code, not the SQLite coordination mechanism. M3 checksum identity and M5 transactional merge keep ingestion and loading idempotent. M4 persists SQLite DQ evidence and its checkpoint together, so completed M4 evidence is not reinserted on replay.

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

### Historical PostgreSQL M10 local verification and operational boundary

The historical M10 implementation used PostgreSQL 18; these measurements are not SQLite/chatbot acceptance. M10-A2 processed 100,000 source rows against an isolated PostgreSQL instance: 98,000 accepted, 2,000 exact duplicates removed, and 443,644 relational rows loaded in 46.50 seconds. Peak Python private memory was 1.350 GiB; minimum available system RAM was 1.619 GiB. No production optimization was required. The four individual opt-in 100K tests were not all rerun at the final head.

M10-C2 exercised the same folder watcher, worker, M4 checkpoint, M5 load, M6 queries, and eight-page Streamlit dashboard with separate July and August 2026 CSVs. The supported polling observer processed both; an immediate post-start drop with the native observer did not register in that test and was not isolated as a production defect. Successful August ingestion retained July data. Date-range filters selected July, August, or both; KPI-specific business dates still govern each metric, including inventory's `order_date_proxy`. KPI cards use equal-length previous-period comparisons where supported: August 1-31 compared with July 1-31. The dashboard has no dedicated calendar-month selector, Last 30/60 Days presets, or universal month-over-month control. Deleting a source CSV does not remove already loaded PostgreSQL rows.

M10 hardening includes restricted local Windows ACLs for `.env`, accepted archives, and rejected inputs; rejected-file moves preserve restricted destination inheritance. The ACL backup is local and ignored by Git. Environment-based secrets, parameterized SQLAlchemy queries, path containment, deterministic DQ, checkpoint identity and archive verification, transactional loading, duplicate protection, startup recovery, and separate AI generation history remain the security and reliability boundaries. The M9 database backup was verified through an isolated restore and retained; no backup contents or credentials belong in documentation. Ambiguous Groq requests require manual review rather than automatic replay.

The Google Meet rehearsal on the 8 GB laptop was deferred and has not been tested. With a browser, dashboard, and isolated PostgreSQL open, M10-C2 observed about 1.59 GiB available RAM before Meet. Screen-sharing responsiveness is therefore an unverified operational risk, not an accepted performance result.

## 17. Cross-Cutting Concerns

- **Configuration:** Typed environment settings with safe defaults and no secret disclosure.
- **Logging:** Structured stage, severity, run ID, and safe error context.
- **Traceability:** Files, runs, DQ evidence, loaded records, KPIs, and AI output connect to an ingestion run where applicable.
- **Errors and retry:** Deterministic failures are recorded once; only transient technical failures receive bounded retry.
- **Idempotency:** Event identity and SHA-256 prevent duplicate canonical intake; M4 avoids duplicate DQ persistence and M5 repeated loads add no rows.
- **Recovery:** Startup scans, persisted-run sweeps, checkpoint verification, immutable archives, SQLite OS worker ownership, and database transactions support restart safety; ambiguous outcomes require manual review.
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
  quotes/                quotation intake: inbox/, archive/, rejected/; sample/ is protected test data
migrations/              retained legacy PostgreSQL Alembic revisions
scripts/                 protected dataset generator and utilities
src/supply_chain_analytics/
  ai/                    implemented M8 insight service and history
  chatbot/               implemented CHATBOT-M1..M5 queries, parser, carriers, diagnosis, periods
  config/                implemented typed settings
  dashboard/             implemented M7 Streamlit pages, queries, state, and components
  database/              permanent SQLite revision/storage guards; legacy metadata/connection
  etl/                   implemented M4 parsing, validation, DQ, reconciliation, and handoff
  ingestion/             implemented M3 folder ingestion
  quotes/                implemented QUOTE-M2 quotation intake (workbook, validation, update rule, repository, CLI)
  loading/               shared relational mapping and retained legacy PostgreSQL loading
  kpi/                   implemented M6 KPI service and query contracts
  orchestration/         shared/legacy M9 bounded worker contracts
  sqlite_ops/            current SQLite intake, processing, KPI, AI, recovery and backups
  utils/                 implemented shared logging
tests/                   SQLite/storage, offline unit/consumer and retained legacy integration tests
```

## 20. Component Boundaries and Non-Responsibilities

- **Folder watcher:** Enqueues candidate paths and passes persisted run IDs to M9; it must not perform business validation or database loading.
- **Quote intake (`quotes/`):** Reads quotation workbooks and writes only the quotation tables; it must not write shipment records, shipment quarantine, ingestion runs, checkpoints or KPIs.
- **IngestionService:** Owns file-level intake; it must not parse business rows or calculate KPIs.
- **IngestionRepository:** Persists receipt metadata; it must not write analytics business records.
- **ETL/DQ:** Produces accepted and quarantined results; it must not render UI, call AI, or silently invent data.
- **Loading layer:** Persists already validated data; it must not redefine DQ or KPI formulas.
- **KPI layer:** Computes deterministic analytics; it must not depend on AI output.
- **Dashboard:** Presents database-backed results; it must not treat raw CSV or AI text as authoritative.
- **AI service:** Explains curated results; it must not modify authoritative records or replace deterministic calculations.


## 21. Conversational Analytics & Runtime Agent Harness (PRD §16.2–§16.5)

CHATBOT-M1 through CHATBOT-M5 are completed. The runtime agent harness (CHATBOT-M5H) wraps the analytical engine and was delivered across AGENT-M1 through AGENT-M8, followed by AGENT-M9 acceptance (former CHATBOT-M6) and AGENT-FIX-P0 through P2D. The orchestration across nodes is implemented with **LangGraph** (`langgraph==1.2.22`, operator-approved in AGENT-FIX-P0; PRD §16.2).

```mermaid
flowchart TD
    UserQuery["User Input (Max 500 chars)"] --> Sanitizer["Local Pre-Pass (Tokenize Names, Redact PII)"]
    Sanitizer --> Planner["LLM Planner (NLU inside; Emits Plan JSON)"]
    Planner --> PlanValidator{"Code PlanValidator (Allowlist, Schema, Args)"}
    PlanValidator -- "Violation (Retry Budget: 2)" --> Planner
    PlanValidator -- "Valid Plan" --> Executor["Code Executor (Max 5 steps/plan, 8/turn)"]
    Executor --> SQLiteRead[("Read-Only SQLite Snapshot (Mode=ro)")]
    SQLiteRead --> EvidenceBuilder["Code EvidenceBuilder (Max 16 KB, IDs E1, E2, ...)"]
    EvidenceBuilder --> AnswerLLM["Answer LLM (JSON: statement_code + evidence_ids)"]
    AnswerLLM --> FinalVerifier{"Code FinalVerifier (Values, IDs, Token Leaks)"}
    FinalVerifier -- "Violation (Retry Budget: 2)" --> AnswerLLM
    FinalVerifier -- "Verified" --> Render["Python Deterministic Renderer (Detokenize Last)"]
    Render --> Output["Safe Grounded Answer / UI Display"]
    PlanValidator -- "Exhausted" --> SafeFallback["Safe Fallback ('Cannot confirm')"]
    FinalVerifier -- "Exhausted" --> SafeFallback
```

### Architectural Guarantees & Boundaries
1. **Single LLM Gateway:** All LLM calls pass through `LLMGateway`; graph nodes never import or call the Groq SDK directly. Model: `openai/gpt-oss-20b`; JSON schema output; `tool_choice=none`; zero native function calling. Live Groq dispatch is disabled (`CHATBOT_LIVE_GROQ_ENABLED=False`) by default; the local interpreter serves as offline fallback.
2. **Deterministic Code Execution:** The LLM Planner outputs a plan of tool calls and executes nothing. Code validates the plan against a strict allowlist and executes all steps against read-only SQLite without LLM calls between steps.
3. **Internal Feedback Loops & Budgets:** Contract violations provide structured feedback to the model within two independent retry budgets: Plan stage (max 2) and Answer stage (max 2). Exhaustion leads deterministically to safe fallback ("cannot confirm"). Hard cap of 6 LLM calls per turn.
4. **Tokenization & Privacy:** Master customer and carrier names are tokenized (`CUST_1`, `SUP_2`) before prompt construction. Real names never reach the LLM. Detokenization is performed solely by code at the final render step after verification.
5. **Carrier Recommendation Rules (PRD §16.3):** Customer + route + carrier comparisons using cost per kg as primary metric, latest 10 shipments per group with a 6-month stale warning, and top 3 ranking per priority. Supersedes former 30-shipment, 70% coverage floor, and strata standardization defaults.
6. **Code Recipes & Action Catalog (PRD §16.5):** Diagnosis uses code recipes; corrective actions come strictly from `action_catalog`. Evidence IDs (`E1`, `E2`, ...) are code-generated and validated. Answer LLM emits only codes and evidence IDs, rendered via Python templates.
7. **Read-Only SQLite Snapshot:** Analytic queries execute exclusively against `mode=ro` snapshots; no DDL or DML is ever permitted. Full turn audit is recorded with privacy safety (no raw question text, real names, or raw LLM output).

### Decisions and contract notes (AGENT-FIX, 2026-11-16)

- **P2B decision D7:** P2B made no PRD change; its optional PRD text was deferred to the DOCS milestone and is recorded in PRD §16.4/§16.5 (DOCS-P2).
- **Contract note P3-06 (AuditRecorder):** `record_turn(record, *, forbidden_texts=())`. A sink with the old one-argument signature is refused when `ChatbotHarness` is built (fail fast), not at the first turn.
- **Contract note P3-08 (transitive imports):** `chatbot/harness.py` imports `langchain_core.globals`, `langchain_core.tracers.context` and `langsmith.run_helpers` for the tracing guard. `pyproject.toml` pins only `langgraph==1.2.22`; langchain-core 1.8.0 and langsmith 0.14.17 are pinned by hash only in `linux-py312-runtime.lock`. Any dependency upgrade must keep these modules importable or the whole chatbot fails to import.
