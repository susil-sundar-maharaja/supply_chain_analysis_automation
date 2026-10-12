# B2B Manufacturing Supply Chain Analysis Automation — Architecture

## 1. Purpose and Scope

This document describes how technical components connect, where data is owned, and which responsibilities belong to each milestone. It complements the canonical PRD without replacing its product requirements.

## 2. Architecture Status Legend

- **IMPLEMENTED:** Present in the verified M1-M5 baseline.
- **NEXT:** Approved M6 boundary, not implemented.
- **PLANNED:** Approved M7+ architecture, not implemented.

## 3. System Context

The business or data user supplies one CSV through the monitored local folder. The application owns intake, deterministic processing, persistence, analytics, and optional advisory insights. Gmail and all other email intake are out of scope.

```mermaid
flowchart LR
    U[Business or data user] --> I[data/inbox]
    I --> A[Python application]
    A --> P[(PostgreSQL)]
    P --> S[Streamlit and Plotly dashboard - PLANNED]
    P --> G[Curated aggregate context - PLANNED]
    G --> R[Groq AI service - PLANNED]
    R --> S
```

## 4. End-to-End Architecture

Processing is implemented through immutable archive, run registration, ETL/DQ, and normalized PostgreSQL business loading. KPI computation is next; downstream consumers are planned.

```mermaid
flowchart LR
    C[CSV] --> I[data/inbox]
    I --> W[Folder watcher - IMPLEMENTED]
    W --> S[IngestionService - IMPLEMENTED]
    S --> V[File validation - IMPLEMENTED]
    V --> H[SHA-256 and idempotency - IMPLEMENTED]
    H --> A[Immutable archive - IMPLEMENTED]
    A --> E[ETL and DQ - IMPLEMENTED]
    E --> T[Accepted validated ETLResult - IMPLEMENTED]
    T --> L[Relational loader - IMPLEMENTED]
    L --> P[(PostgreSQL analytics - IMPLEMENTED)]
    P --> K[KPI layer - NEXT]
    K --> D[Streamlit and Plotly - PLANNED]
    K --> G[Optional Groq AI insights - PLANNED]
    G --> D
```

## 5. Data Ownership

- **Raw file:** The archived CSV is immutable audit and replay input.
- **Operational metadata:** The PostgreSQL `ops` schema owns file identity, runs, DQ evidence, and quarantine lifecycle.
- **Authoritative cleaned business data:** The PostgreSQL `analytics` schema owns normalized accepted records after M5.
- **Quarantine and DQ:** `ops` records why a row was corrected, flagged, excluded, or quarantined.
- **KPI outputs:** Deterministic derived analytical contracts own formulas, denominators, exclusions, and drill-down reconciliation.
- **AI output:** Advisory derived content only; it cannot modify authoritative data or replace deterministic KPIs.

## 6. Current Implemented Architecture - M1 to M5

**IMPLEMENTED:** Typed settings resolve project-relative paths and protect the database URL as a secret. Standard logging writes structured context to console and rotating local files with basic credential redaction. The database layer provides a lazy PostgreSQL engine, SQLAlchemy Core metadata, schema-qualified tables, Alembic migrations, and a connection smoke test.

The folder watcher performs a non-recursive startup scan and translates create, modify, and move notifications into a bounded queue. A single worker calls the reusable `IngestionService`; event handlers do not process files. `IngestionService` owns path safety, file stability, file-level validation, streaming SHA-256, archive integrity, rejection, cleanup, and restart recovery. `IngestionRepository` owns M3 persistence and does not write analytics business tables.

M4 reads an immutable archived CSV, validates and transforms it deterministically, returns accepted validated data in an `ETLResult`, and persists DQ/quarantine evidence only in `ops`. It preserves source-row identity and does not write analytics business tables.

M5 consumes the validated `ETLResult`, maps all 69 canonical columns into 12 normalized analytics tables, and loads them through transaction-scoped temporary tables, psycopg COPY, and set-based PostgreSQL merges. Conservative master merging, immutable facts, conflict and FK validation, per-table reconciliation, and successful-run idempotency execute inside one atomic batch transaction.

M1-M5 do not calculate aggregate KPIs, create KPI analytical views, render a dashboard, call AI, or provide full end-to-end orchestration.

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

`ANALYTICS_READY` means normalized relational data is ready for M6. It does not mean KPI calculations or analytical views exist. Shipment `pickup_timestamp` and `delivered_timestamp` preserve timezone-naive source wall-clock values; operational and audit timestamps retain their separately defined timezone-aware semantics.

## 13. M6 - KPI Architecture [NEXT]

M6 owns deterministic, tested KPI formulas and controlled SQL views or versioned query contracts. Critical rates expose numerator, denominator, exclusions, period, and filter context. Dashboard drill-down totals must reconcile with displayed values; formulas must not be independently reimplemented in each UI page.

## 14. M7 - Dashboard Architecture [PLANNED]

Streamlit and Plotly depend on the PostgreSQL analytical/KPI query layer. Pages query accepted database state, run history, and DQ evidence; they never reread the raw CSV. Refresh and caching follow durable run state so incomplete or failed processing cannot masquerade as current successful data.

## 15. M8 - AI Insights Architecture [PLANNED]

M8 builds bounded context from curated KPI aggregates, deltas, anomaly summaries, and DQ caveats. Groq `openai/gpt-oss-20b` returns a structured advisory response associated with a run. AI is downstream of deterministic analytics, cannot mutate authoritative data, and may fail without blocking ETL, PostgreSQL, KPI, or dashboard availability.

## 16. M9 - End-to-End Processing State Model [PLANNED]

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

`RECEIVED`, `VALIDATING`, `TRANSFORMING`, `LOADING`, `ANALYTICS_READY`, `DUPLICATE`, `REJECTED`, and `FAILED` are implemented today. `AI_PENDING`, `COMPLETED`, and full end-to-end orchestration remain planned and must be durable, timestamped, restart-safe, and monotonic for a normal attempt.

## 17. Cross-Cutting Concerns

- **Configuration:** Typed environment settings with safe defaults and no secret disclosure.
- **Logging:** Structured stage, severity, run ID, and safe error context.
- **Traceability:** Files, runs, DQ evidence, loaded records, KPIs, and AI output connect to an ingestion run where applicable.
- **Errors and retry:** Deterministic failures are recorded once; only transient technical failures receive bounded retry.
- **Idempotency:** Event identity prevents duplicate handling; SHA-256 prevents duplicate canonical content; later loads require production idempotency.
- **Recovery:** Startup scan, unresolved-run recovery, immutable archive, and database transactions preserve restart safety.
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
  ai/                    planned AI boundary
  config/                implemented typed settings
  dashboard/             planned dashboard boundary
  database/              implemented connection and schema metadata
  etl/                   implemented M4 parsing, validation, DQ, reconciliation, and handoff
  ingestion/             implemented M3 folder ingestion
  loading/               implemented M5 relational mapping and PostgreSQL loading
  kpi/                   planned KPI boundary
  utils/                 implemented shared logging
tests/                   unit and PostgreSQL integration tests
```

## 20. Component Boundaries and Non-Responsibilities

- **Folder watcher:** Enqueues candidate paths; it must not perform business validation or database loading.
- **IngestionService:** Owns file-level intake; it must not parse business rows or calculate KPIs.
- **IngestionRepository:** Persists receipt metadata; it must not write analytics business records.
- **ETL/DQ:** Produces accepted and quarantined results; it must not render UI, call AI, or silently invent data.
- **Loading layer:** Persists already validated data; it must not redefine DQ or KPI formulas.
- **KPI layer:** Computes deterministic analytics; it must not depend on AI output.
- **Dashboard:** Presents database-backed results; it must not treat raw CSV or AI text as authoritative.
- **AI service:** Explains curated results; it must not modify authoritative records or replace deterministic calculations.
