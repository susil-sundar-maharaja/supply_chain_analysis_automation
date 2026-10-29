# B2B Manufacturing Supply Chain Analysis Automation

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


## Product Requirements Document

## 1. Document Control

| Field | Value |
| --- | --- |
| Project | B2B Manufacturing Supply Chain Analysis Automation |
| Document | Product Requirements Document |
| Canonical format | Markdown |
| Status | Active implementation source of truth |
| Architecture version | Folder-only ingestion architecture |
| Current delivery status | M1-M9 complete; M10 local technical and documentation verification complete; operational acceptance open; Google Meet rehearsal deferred and untested |
| Pre-M10-C3 Git baseline | `1c7075e03bbac526a0f83d75f827d2f57287503d` |
| M9 implementation baseline | `85825502db863da492002e0c168100a0dc6ff232` |
| Current primary Alembic revision | `d4f82c9a17b3` |

This document is the single canonical product and implementation specification. Earlier PRDs that included email or Gmail ingestion are superseded and are not part of the active repository documentation set.

Architecture changes must be approved here before implementation. Milestones are gated: completing or reviewing one milestone does not authorize starting the next.

## 2. Product Overview

Manufacturing businesses receive large operational CSV datasets covering orders, production, inventory, suppliers, outbound shipments, freight, and delivery performance. Manual preparation is slow, repetitive, difficult to audit, and prone to inconsistent data-quality decisions.

The product automates the path from one local file drop to trustworthy operational analytics. A business or demonstration user places a CSV in `data/inbox/`; the system detects it, protects against partial or duplicate intake, archives the immutable source, validates and transforms its records, loads PostgreSQL, calculates KPIs, refreshes a database-backed dashboard, and optionally generates grounded AI explanations.

The primary objective is **zero-touch analytics after file drop**. The only ingestion channel is the monitored local folder. M9 connects the implemented downstream stages; automatic M8 insight generation is optional and disabled by default, while manual generation remains available.

Core design principles:

- Deterministic code owns ingestion, validation, correction, loading, and KPI calculations.
- Every batch and material data-quality decision is traceable.
- Raw input remains immutable and replayable.
- Unsafe records are quarantined rather than silently discarded or invented.
- AI explains curated results but never becomes an authoritative data processor.
- A failure in an optional downstream capability must not invalidate a successful deterministic stage.

## 3. Primary User Journey

The user copies or drops one CSV directly into `data/inbox/`. The system then:

1. Detects the arrival through the monitored folder and startup scan.
2. Waits until the file is stable and readable.
3. Validates file-level requirements and safe-path constraints.
4. Calculates a streaming SHA-256 checksum.
5. Checks source-event and content idempotency.
6. Creates and verifies an immutable raw archive copy.
7. Registers an ingestion run.
8. Executes deterministic ETL and data-quality rules.
9. Loads accepted relational data into PostgreSQL transactionally.
10. Quarantines unsafe records with reasons and run traceability.
11. Refreshes KPI-ready database state.
12. Allows the dashboard to query the updated PostgreSQL state.
13. Optionally generates aggregate operational insights automatically when `AUTOMATIC_AI_GENERATION` is enabled, or through the dashboard's manual `Generate Insights` action.

No email, mailbox, or remote API intake is part of the journey. No CSV-to-JSON intermediate conversion is required.

## 4. Project Scope

### 4.1 In Scope

- B2B manufacturing operations.
- Orders and order lines.
- Customers and products.
- Suppliers and procurement-related master attributes present in the dataset.
- Manufacturing production, plants, planned and actual quantities, defects, and downtime.
- Warehouse inventory and fulfillment.
- Outbound shipments, carriers, vehicles, capacity, freight, and delivery performance.
- OTIF and its on-time and in-full components.
- Deterministic data quality, anomaly flags, quarantine, and audit evidence.
- A PostgreSQL-backed Streamlit and Plotly dashboard.
- Optional AI operational summaries based on curated aggregates.
- Automated local-folder intake and operational recovery.

### 4.2 Out of Scope

- Gmail or other email ingestion.
- Logistics transshipment and hub operations.
- Reverse logistics and returns.
- Driver management.
- Fuel and toll analysis.
- Machine-level telemetry and shifts.
- Production-cost accounting.
- Live ERP integration or write-back.
- Autonomous AI modification of authoritative records.
- Multi-tenant SaaS hosting, enterprise identity management, or real-time IoT ingestion.

## 5. Dataset

The primary validation dataset is `data/sample/manufacturing_supply_chain_100k.csv`. It is generated by `scripts/generate_manufacturing_supply_chain_dataset.py`. Its testing oracle is `data/sample/manufacturing_supply_chain_100k_issue_manifest.csv`.

The current generated sample contains:

- Exactly 100,000 rows and 69 columns.
- Approximately 12 months of operational history.
- One order-line, product, and outbound-shipment business event per denormalized row.
- Orders that may contain multiple order lines.
- 2,000 controlled missing-value injections.
- 2,000 controlled outlier injections.
- 2,000 controlled exact duplicate-row injections.

The issue manifest is a **testing oracle**, not production or business input. It identifies deliberately injected defects so automated tests can measure expected detection behavior. It must never enter ingestion, ETL, analytical tables, KPIs, or dashboard business data.

The generator seed and business logic are frozen unless an explicitly approved change requires them. The sample CSV and issue manifest must not be edited by milestone implementation work.

## 6. Approved Business Fields and Scope Decisions

Retained business concepts include:

- `order_id`, `order_line_id`, order dates, status, quantities, value, and customer relationships.
- Product identity, category, weight, unit price, and value.
- Supplier identity, location, lead time, and rating.
- Plant and production-order identity, planned and actual production quantities and dates, defective quantity, and `downtime_minutes`.
- Warehouse identity, opening, received, available, dispatched, and closing inventory, reorder level, and `stockout_flag`.
- Shipment, carrier, vehicle, origin, destination, distance, weight, damage, and freight metrics.
- `pickup_timestamp`, `delivered_timestamp`, `transit_time_hours`, `turnaround_time_hours`, delivery-delay measures, and `delay_reason` for supported delay analysis and drill-down.
- OTIF helpers such as on-time, in-full, and OTIF flags.

Intentionally excluded concepts are `priority`, `machine_id`, `shift`, `production_cost`, `defect_reason`, `fuel_cost`, `toll_cost`, `driver_id`, hub arrival/departure, out-for-delivery timestamp, returns, and reverse-logistics fields.

Field inclusion does not imply that every value is trustworthy. M4 must validate required columns, types, ranges, keys, and cross-field invariants before any production load.

## 7. System Architecture

```text
data/inbox/
    -> Watchdog Folder Monitor
    -> IngestionService
    -> File Validation
    -> SHA-256 / Idempotency
    -> Immutable Raw Archive
    -> ETL / Data Quality Engine
    -> PostgreSQL
    -> KPI Engine
    -> Streamlit / Plotly Dashboard
    -> manual M8 Generate Insights
    -> bounded M6 evidence / Groq structured codes
    -> Python validation and advisory rendering
    -> saved PostgreSQL insight / AI Insights page
```

### 7.1 Stage Responsibilities

**Folder monitor.** Watches only the configured inbox without recursion, performs a startup scan, normalizes duplicate filesystem notifications through a bounded queue, and shuts down cleanly.

**Ingestion service.** Enforces safe file paths, waits for stable readable files, accepts CSV files only, checks size, computes the checksum, prevents duplicate processing, archives accepted content, registers runs, rejects invalid files, and supports restart recovery.

**ETL and data-quality engine.** Validates the 69-column business schema and types, applies deterministic conversions and approved corrections, removes logged exact duplicates, checks invariants, flags anomalies, and separates accepted from quarantined rows.

**PostgreSQL.** Stores typed relational operational metadata, masters, and transactions. It is the authoritative source for cleaned business data and dashboard queries.

**KPI engine.** Computes tested metrics from accepted PostgreSQL data and exposes consistent, filterable outputs with explicit exclusions and denominators.

**Dashboard.** Presents the latest successful state, historical runs, KPIs, exceptions, DQ evidence, and optional AI insights. It never computes from the raw CSV.

**AI insight service.** On explicit request, builds bounded M6 evidence, asks Groq to select approved codes and evidence IDs, validates their factual compatibility, renders advisory wording in Python, and stores generation history associated with a run. It fails independently of ETL and dashboard availability.

There is no CSV-to-JSON persistence step. The raw CSV remains in the archive for audit and replay; PostgreSQL stores typed relational records.

## 8. Technology Stack

Approved technologies are:

- Python 3.12.
- pandas and NumPy for vectorized data processing.
- Pandera for schema and rule validation.
- SQLAlchemy and psycopg for PostgreSQL access and bulk loading.
- PostgreSQL as the authoritative cleaned relational store.
- Alembic for migrations.
- watchdog for monitored-folder events.
- scikit-learn as an optional advisory anomaly-scoring dependency.
- Streamlit and Plotly for the dashboard.
- pydantic-settings and python-dotenv for typed local configuration.
- tenacity for bounded retries around transient external failures.
- pytest and pytest-cov for automated verification.
- Standard-library facilities including `logging`, `pathlib`, `hashlib`, `csv`, `datetime`, and `json` where appropriate.

The AI provider is Groq API and the approved model is `openai/gpt-oss-20b`.

AI is not authoritative for cleaning, deletion, record mutation, or KPI calculation. It consumes curated aggregates and anomaly summaries. Core ingestion, ETL, PostgreSQL loading, KPI calculation, and dashboard use must continue when AI is unavailable.

## 9. Repository Architecture

```text
data/
  inbox/                 monitored input
  archive/               immutable accepted raw files
  rejected/              rejected inputs and reason sidecars
  sample/                synthetic sample and test oracle
docs/
  archive/               superseded historical documents
logs/                    local application logs
migrations/              Alembic environment and revisions
scripts/                 dataset generator and approved utilities
src/supply_chain_analytics/
  ai/
  config/
  dashboard/
  database/
  etl/
  ingestion/
  loading/
  kpi/
  utils/
tests/                   unit and integration tests
.env.example
README.md
AGENTS.md
MILESTONES.md
B2B_Manufacturing_Supply_Chain_Automation_PRD.md
```

Future modules may be added only within the active milestone and must preserve these responsibility boundaries.

## 10. Ingestion Requirements

M3 is implemented and must remain stable while later milestones are built.

### 10.1 Monitoring and Coordination

- Use a watchdog observer for long-running monitoring.
- Monitor only the configured inbox root; do not recurse into subdirectories.
- Scan the inbox at startup so files present after a crash or shutdown are recovered.
- Use a bounded queue and one worker to serialize processing and prevent unbounded event growth.
- Deduplicate repeated create/move notifications without losing legitimate changed content.
- Support clean observer and worker shutdown.

### 10.2 File Stabilization and Validation

- Require a regular, readable file directly within the configured inbox.
- Reject symbolic links, reparse points, traversal, and files outside the inbox root.
- Ignore common temporary or partial-file patterns such as `~$`, `.tmp`, `.part`, `.partial`, `.crdownload`, and `.download`.
- Observe size and modification time until the configured number of identical checks is reached.
- Enforce configurable stability interval, required-check count, and timeout.
- Recheck file identity after streaming the checksum to detect changes during reading.
- Accept `.csv` only.
- Reject zero-byte files and files above the configured maximum size.
- Sanitize filenames for bounded Windows-compatible archive and rejection paths.

### 10.3 Identity, Archive, and Recovery

- Compute SHA-256 by streaming bounded chunks.
- Treat SHA-256 as canonical content identity.
- Record a deterministic folder source identifier for event-level idempotency.
- Store one canonical `ops.ingestion_files` row per checksum.
- Archive accepted content under a date-based directory with a checksum-based immutable name.
- Verify archive size and checksum after copy.
- Detect path collisions and never overwrite different content.
- Move structurally invalid files to `data/rejected/` with a machine-readable reason sidecar.
- Leave recoverable technical failures available for restart recovery.
- Resume unresolved folder runs safely after restart.

### 10.4 Implemented Ingestion Statuses

- `RECEIVED`: a new canonical file is safely registered and ready for ETL.
- `DUPLICATE`: the receipt resolves to existing canonical content and does not create a second archive.
- `REJECTED`: file-level validation makes the input unsafe to process.
- `FAILED`: an unexpected technical failure occurred and recovery evidence is retained.

M3 does not parse business rows, execute M4 ETL, or populate analytical tables.

## 11. Data Quality and ETL Philosophy

The required sequence is:

```text
DETECT
  -> VALIDATE
  -> CORRECT ONLY WHEN SAFE
  -> FLAG
  -> QUARANTINE WHEN UNSAFE
  -> LOAD CLEAN DATA
```

Raw CSV data must never load directly into authoritative `analytics` tables. The required logical boundary is:

```text
IMMUTABLE ARCHIVED CSV
  -> PARSING AND TYPE NORMALIZATION
  -> VALIDATION AND DATA QUALITY
  -> ACCEPTED VALIDATED STAGING REPRESENTATION
  -> TRANSACTIONAL PRODUCTION LOAD
```

Unsafe records branch to quarantine with DQ evidence. The accepted staging representation may initially be validated DataFrames or other controlled transient structures; a permanent PostgreSQL staging schema or table is not required unless later milestone inspection justifies it. M4 owns validation, accepted/quarantined separation, DQ evidence, and reconciliation output. M5 owns authoritative production loading.

The pipeline must not blindly call `dropna()`, delete all statistical outliers, or silently choose a winner among conflicting duplicate business keys.

Rules:

- Critical missing identifiers such as order, order-line, product, or shipment identity are quarantined; they are never invented.
- Recoverable master text may be restored only from a trusted master relationship when the mapping is deterministic, and the correction must be logged.
- Missing numeric or date values remain null, cause a documented KPI exclusion, or enter quarantine according to explicit business rules. Generic imputation is prohibited.
- Exact duplicate rows are retained once, removed from the load once, and logged with counts.
- Duplicate business keys with identical business values are treated as duplicates; conflicting values are flagged and quarantined.
- Impossible quantities, negative costs, invalid chronology, and broken relationships produce deterministic DQ errors.
- Statistical outliers are advisory flags first. They remain in accepted data unless an explicit invariant proves them invalid.
- Optional IsolationForest scores may support investigation but cannot delete or rewrite records.
- Every correction, exclusion, flag, and quarantine action includes a rule code, affected key, run ID, and reason.
- Run reconciliation must explain raw, accepted, quarantined, and removed exact-duplicate counts.
- The configurable quarantine-ratio batch-rejection threshold is 10%, calculated as `quarantined_rows / (source_rows - removed_duplicate_rows)`. A ratio greater than `0.10` rejects the batch; exactly 10% remains acceptable. Structural or systemic failures may reject independently, and statistical anomaly counts alone do not contribute to this threshold. Record-level quarantine remains required regardless of any batch-level decision.

## 12. Database Architecture

The database uses `ops` for operational traceability and `analytics` for normalized business data. Alembic owns schema evolution. Application objects are schema-qualified.

### 12.1 Operational Tables

- `ops.ingestion_files`: canonical immutable file identity, unique SHA-256 checksum, original filename, archive path, size, and receipt metadata.
- `ops.ingestion_runs`: one row per receipt or replay attempt, its source identifier, optional canonical file relationship, status, timestamps, counts, and failure/replay metadata.
- `ops.data_quality_events`: rule-level corrections, flags, exclusions, and quarantine-linked evidence.
- `ops.quarantined_records`: rejected row payload/context, reason code, source row number, resolution state, and run relationship.

### 12.2 Analytical Master Tables

- `analytics.customers`
- `analytics.products`
- `analytics.suppliers`
- `analytics.plants`
- `analytics.warehouses`
- `analytics.carriers`
- `analytics.vehicles`

Master records retain first-seen and last-seen run traceability where defined by the schema.

### 12.3 Transactional Tables

- `analytics.orders`: order header and customer/date state.
- `analytics.order_lines`: product, supplier, quantities, prices, and order relationships.
- `analytics.production_records`: plant production plan/actual quantities, dates, defects, and downtime.
- `analytics.inventory_fulfillment`: warehouse stock movement, reorder levels, and stock-out state.
- `analytics.shipments`: order-line delivery, carrier/vehicle, quantity, timing, distance, damage, freight, utilization, and OTIF state.

Shipment `pickup_timestamp` and `delivered_timestamp` preserve the source business wall-clock values as PostgreSQL timestamps without time zone. No UTC, machine-local, session, or other timezone may be inferred while the source contract remains timezone-naive.

Foreign keys connect facts to masters, transactions to their parent records, and loaded data to `ops.ingestion_runs`. Checksum uniqueness prevents duplicate canonical files. Production loading uses transactional boundaries, bulk operations, reconciliation, and rollback on failure. PostgreSQL stores no raw CSV blob; the archive holds the raw file.

M5 consumes the validated M4 `ETLResult` directly and intentionally maps all 69 canonical columns into 12 normalized analytics tables. One batch uses one atomic database transaction with psycopg COPY into transaction-scoped temporary tables, set-based merges, conservative master enrichment, immutable facts, conflict and FK validation, reconciliation, and successful-run idempotency. Permanent staging tables are not used.

### 12.4 Analytical Query Contracts

The KPI and dashboard layers consume controlled PostgreSQL views and versioned service/query contracts rather than independently rebuilding critical formulas in UI pages. M6 installs exactly these four analytical views:

- `analytics.vw_production_performance`
- `analytics.vw_inventory_health`
- `analytics.vw_delivery_performance`
- `analytics.vw_freight_cost_analysis`

Previously proposed concepts such as `vw_kpi_overview`, `vw_otif_trend`, and `vw_carrier_performance` are fulfilled through parameterized M6 service/query contracts where applicable, not additional fixed views. Data-quality presentation remains separate from the M6 business KPI layer; M7 may query operational DQ evidence independently.

## 13. Idempotency and Replay

SHA-256 is the canonical content identity.

- Same content and same filename: record a duplicate receipt without another canonical file or archive.
- Same content and different filename: record duplicate content while preserving receipt traceability.
- Same filename and different content: create a new canonical file because the checksum differs.
- Repeated filesystem notification for the same physical receipt: do not create another run.
- Concurrent attempts to register the same checksum must converge on one canonical file.
- A deliberate replay is an explicit run linked to the prior run; it is never inferred from a duplicate event.

Every receipt and replay attempt remains traceable by `ingestion_run_id`, even when content is duplicate, rejected, or failed. M5 production loading is idempotent so a retry cannot duplicate analytical records.

## 14. KPI Requirements

Required KPIs are:

- OTIF percentage.
- On-time delivery percentage.
- In-full percentage.
- Production attainment percentage.
- Schedule adherence percentage.
- Defect rate percentage.
- Good yield percentage.
- Total and average downtime.
- Stock-out rate.
- Reorder breach count and percentage.
- Average transit time.
- Average turnaround time.
- Delivery delay.
- Damage percentage.
- Total and average freight cost.
- Freight cost per kilogram.
- Vehicle utilization percentage.

M6 implements these twenty canonical metrics across service, production, inventory, delivery, freight, and vehicle utilization. Preserve these semantics in every consumer:

- OTIF, on-time, and in-full use order-line grain across all shipments. Split shipments are aggregated per line; in-full uses total delivered quantity, and on-time compares the latest actual delivery with one consistent promised date. Conflicting promise dates or missing required actual dates exclude the line. Carrier filters use `EXISTS` semantics; carrier breakdown is unsupported for canonical service KPIs.
- Production attainment is actual output divided by planned output. Schedule adherence passes when `actual_completion_date <= planned_completion_date`. Reorder breach is strictly `closing_stock < reorder_level`; equality is not a breach. Average delivery delay is the average of valid `delivery_delay_days`, including legitimate zero-day deliveries.
- Six weighted ratio-of-sums KPIs are Production Attainment, Good Yield, Defect Rate, Damage, Freight Cost/kg, and Vehicle Utilization; Vehicle Utilization is capacity-weighted. Do not average row-level ratios. A zero denominator yields null/`None`; freight outputs remain currency-neutral (`currency` and `currency/kg`), with no assumed currency code.
- Date bases are KPI-specific: promised delivery for service KPIs; actual completion for production attainment, defects, yield, and downtime; **planned completion for Schedule Adherence**; `order_date_proxy` for inventory; actual delivery for transit, turnaround, delay, and damage; and pickup date for freight and utilization. `order_date_proxy` is explicitly not an inventory snapshot timestamp. Schedule Adherence still passes when `actual_completion_date <= planned_completion_date`.

The service returns immutable filter and KPI result contracts, and supports parameterized filters, trends, supported breakdowns, and previous-period comparisons. It reads PostgreSQL and does not mutate business records or change `ANALYTICS_READY`.

Critical formulas must have unit tests against hand-calculated fixtures. Missing required inputs must be excluded and counted, never silently converted to zero. Rates must expose numerator, denominator, exclusion count, period, and filter context where relevant. Dashboard drill-down totals must reconcile with displayed KPI values.

## 15. Dashboard Requirements

The Streamlit dashboard requires eight pages:

1. Executive Overview.
2. Manufacturing.
3. Inventory.
4. Delivery and Freight.
5. Customer and Product.
6. Data Quality.
7. AI Insights.
8. Run History.

M7 delivered seven functional pages and an AI Insights placeholder; M8 made the eighth page functional. Global filters are date, plant, warehouse, customer, product category, and carrier where applicable. Date, customer, and product category are shared across business pages, while plant, warehouse, and carrier controls appear on applicable domain pages. The M8 AI page has its own applied filters and discloses the supported scope for each evidence domain. M7 consumes M6 KPI/filter/trend/breakdown/period-comparison service contracts for KPI values; it must not independently query raw business tables to recalculate or duplicate KPI formulas. Its direct PostgreSQL queries outside the M6 service are limited to bounded operational run/DQ evidence, freshness, and filter options. Pages must not reread raw CSV. The latest-run state can requery through cache expiry or manual refresh without rebuilding the application. Charts require usable hover values and supporting drill-down tables. AI-generated numbers cannot replace database-computed KPIs.

## 16. AI Insights

The implemented provider is Groq API with model `openai/gpt-oss-20b`, prompt `m8b-prompt-v5`, and strict output schema `m8b-output-v3`. A user can click `Generate Insights` for the latest eligible analytical run (`ANALYTICS_READY`, `AI_PENDING`, or `COMPLETED`). M9 can call the same M8 service automatically when `AUTOMATIC_AI_GENERATION` is enabled; it defaults to disabled. M8 captures an at-most-16-KiB M6 evidence snapshot, including selected KPI results, bounded trends and breakdowns, and run-scoped DQ counts. KPI evidence is **cumulative analytics at capture**, associated with the selected run; it does not necessarily describe only that run's rows. Raw CSV, customer identities, and full source records are not sent to Groq.

Groq selects from seven approved observation codes across six required category fields: `executive_summary`, `positive_signals`, `risks`, `possible_drivers`, `recommended_checks`, and `data_quality_caveats`. `executive_summary` is mandatory; the five optional category arrays may be empty. Each coded finding cites an evidence ID. Python checks the code, category, evidence kind, KPI/domain, value conditions, and applicable filter/date semantics. It derives the suggested-check code from the validated observation code and renders all advisory wording deterministically. Groq does not supply arbitrary finding prose, KPI numbers, units, dates, or suggested-check codes. The AI cannot claim unsupported causation, mutate authoritative data, or replace M6 KPI calculations.

M8 stores separate AI generation records with `PENDING`, `SUCCEEDED`, or `FAILED` states, an evidence snapshot, safe failure code, and token usage when available. Request identity includes run, filters, evidence, model, prompt, and schema versions. Matching successful requests are reused; prior attempts remain in history. A dashboard reload reads saved output without another provider call. Invalid output and provider failure are nonblocking and do not change business records. M9 can advance a loaded run through `AI_PENDING` to `COMPLETED`; a recorded known AI failure remains visible in generation history, and ambiguous provider outcomes require manual review without automatic replay. `COMPLETED` means pipeline processing ended, not that AI succeeded.

## 17. Automation State Model

The implemented later-stage state model is:

```text
RECEIVED
  -> VALIDATING
  -> TRANSFORMING
  -> LOADING
  -> ANALYTICS_READY
     -> COMPLETED (automatic AI disabled)
     -> AI_PENDING -> COMPLETED (automatic AI enabled; recorded success or known failure)
```

Terminal or error states are `DUPLICATE`, `REJECTED`, and `FAILED`.

M1-M3 implement receipt-level `RECEIVED`, `DUPLICATE`, `REJECTED`, and `FAILED`. M4 implements `VALIDATING`, `TRANSFORMING`, and ETL reconciliation. M5 implements `TRANSFORMING -> LOADING -> ANALYTICS_READY` and load reconciliation. M8 stores AI generation status separately. M9 implements guarded `ANALYTICS_READY`, `AI_PENDING`, and `COMPLETED` transitions. Loaded analytics remain valid if AI fails; an unresolved AI attempt remains for manual review rather than automatic replay.

State transitions must be durable, timestamped, monotonic for a normal attempt, and safe to resume. A deterministic validation rejection is not retried as a transient technical failure.

Major stages should expose timing or duration telemetry where practical, including ingestion, validation, transformation, loading, KPI readiness, and AI generation. Each owning milestone decides the exact measurement and persistence model; no additional database column is required by this documentation update.

## 18. Security

- `.env` and local secrets remain ignored by Git.
- Passwords and API keys must never be committed, printed, or included in documentation.
- `DATABASE_URL` must be handled as a secret and never logged in full.
- PostgreSQL uses the dedicated `supply_chain_app` application role with least privilege for `supply_chain_analytics`.
- Raw archive integrity is verified with size and SHA-256 and protected against overwrite collisions.
- Local paths are normalized, constrained to configured roots, and protected against traversal, links, and reparse points.
- Logs use run IDs, stages, and error codes while redacting credentials and sensitive connection data.
- AI receives curated aggregates by default, not the raw 100,000-row dataset or unnecessary identifiers.
- Quarantine and DQ evidence must support audit without exposing secrets.
- Dependencies and migrations are reviewed and pinned or constrained as needed during hardening.

## 19. Testing Strategy

- **Unit tests:** configuration, sanitization, stability checks, hashing, identity, business transformations, DQ rules, and KPI formulas.
- **Integration tests:** repository behavior, folder-to-ingestion flow, PostgreSQL constraints, transactions, and data access.
- **Migration tests:** upgrade from base, downgrade to base, current-head checks, and schema drift detection.
- **DQ tests:** use the issue manifest solely as an oracle for the deliberately injected missing, outlier, and duplicate cases.
- **KPI tests:** compare all critical formulas with hand-calculated records, including missing-value exclusions.
- **Dashboard data-access tests:** prove M7 consumes M6 KPI contracts, uses PostgreSQL for run/DQ data, and respects filters and run state; dashboard pages must not recalculate KPI formulas independently.
- **AI tests:** mock provider responses, retries, structured output, caching, redaction, and nonblocking failure.
- **End-to-end tests:** file drop through completed deterministic and optional stages.
- **Failure and recovery tests:** locked/incomplete file, duplicate events, archive/database failure, interrupted processing, and restart.
- **Performance tests:** measure the 100,000-row sample for memory, transformation, load, and dashboard query behavior.

Tests must not depend on Gmail, an email account, or mailbox state. External provider calls are mocked unless a separately approved live smoke test is explicitly requested.

## 20. Failure and Recovery Design

| Failure | Required behavior |
| --- | --- |
| Database unavailable | Retry only bounded transient failures; retain raw file and run evidence; never mark complete or partially commit production data. |
| File copy incomplete | Continue stable-file checks until stable or timeout; reject with a specific reason if stability never occurs. |
| Locked Windows file | Retry observation/read within the stability deadline; preserve recoverability and avoid destructive moves on technical failure. |
| Duplicate watchdog events | Collapse repeated events through queue/pending coordination and deterministic source identity. |
| Archive failure | Mark the run failed, retain the source when safe, and allow restart recovery without creating duplicate canonical content. |
| Application crash | Startup scan and unresolved-run recovery resume safe work; transactions prevent partial database state. |
| Invalid file-level CSV input | Reject before ETL, move to the rejected area, and write a reason sidecar. |
| ETL validation failure | Record DQ events, quarantine unsafe rows, and apply an explicit batch-rejection threshold where approved. |
| Conflicting business keys | Quarantine or flag all unsafe conflicting records; do not silently select a winner. |
| AI API failure | Preserve successful deterministic analytics, record AI failure/pending state, and permit bounded retry or manual regeneration. |

Retries are reserved for transient technical failures. Schema errors, invariant violations, and unsafe business conflicts are deterministic outcomes and must not be retried blindly.

## 21. Performance Expectations

The primary validation workload is approximately 100,000 rows. The project should remain usable on a Windows development machine with approximately 8 GB RAM. This is a practical engineering target, not a guarantee of unlimited dataset scale, and performance is measured rather than assumed.

Avoid:

- Row-by-row database inserts.
- Sending the full dataset to an LLM.
- Unnecessary repeated CSV reads.
- Excessive indexes before query evidence justifies them.
- Unbounded queues, retries, payloads, or logs.

Prefer bounded memory, vectorized pandas/NumPy operations, PostgreSQL `COPY` or equivalent bulk loading, SQL aggregation and views, bounded API/database retries, streaming checksums, and explicit memory/time measurements. Avoid unnecessary in-memory duplication and repeated full-file copies. The design should allow evidence-based chunking without changing business rules or audit semantics.

## 22. Final Ten-Milestone Roadmap

### M1 - Project Foundation

**Status: COMPLETE**

Scope: repository, Python environment, dependency manifest, typed settings, logging, PostgreSQL connection, and smoke tests.

### M2 - Database Schema

**Status: COMPLETE**

Scope: `ops` and `analytics` schemas, normalized tables, constraints, indexes, Alembic migrations, and schema tests.

### M3 - Folder Ingestion

**Status: COMPLETE**

Scope: watchdog, monitored inbox, startup scan, stable-file detection, file validation, SHA-256, idempotency, immutable archive, rejection handling, run registration, and crash/restart recovery.

### M4 - ETL and Data Quality

**Status: COMPLETE**

Scope: CSV schema and type validation, Pandera, deterministic conversion, missing-value policy, exact duplicate business rows, conflicting business keys, invariants, outlier flags, safe corrections, quarantine, and DQ events.

### M5 - PostgreSQL Data Loading

**Status: COMPLETE**

Scope: accepted DataFrame normalization, dimensions, facts, transactional bulk load, upsert policy, run reconciliation, and idempotent database loading.

Verified baseline: commit `ed22d3db3c68cf2f52d7a4578472f1042fd57faa`; Alembic revision `c8f2a1d4e6b7`.

### M6 - KPI Engine

**Status: COMPLETE**

Scope delivered: twenty canonical KPI contracts, four PostgreSQL analytical views, parameterized filters, trends, supported breakdowns, previous-period comparisons, and KPI-specific formula/eligibility semantics. Verified baseline: commit `5b25a6c669831441c722ffeaf0ef9567fb835b09`; Alembic revision `f6a7b8c9d0e1`.

### M7 - Streamlit Dashboard

**Status: COMPLETE**

Scope delivered: eight navigation entries with seven functional pages and an M8 AI placeholder; M6-backed KPI cards, charts, and tables; shared and domain-specific filters; bounded read-only operational DQ/run-history queries; data caching and manual refresh. No M7 PostgreSQL migration. Verified baseline: commit `acad75694ff5f776d74401e10da9e89c5855949a`; Alembic head `f6a7b8c9d0e1`.

### M8 - AI Insights

**Status: COMPLETE**

Delivered: bounded M6 evidence and PostgreSQL generation history (M8-A); Groq structured-code selection, evidence validation, deterministic advisory rendering, and bounded retry (M8-B); and a manual Streamlit AI Insights workflow with saved evidence references (M8-C). Model `openai/gpt-oss-20b`; prompt `m8b-prompt-v5`; schema `m8b-output-v3`. Alembic revision `a91d6e4c2b8f`.

Final live Groq generation, persistence, and populated desktop/mobile dashboard review passed; reload made no new provider call. Final regression: 407 passed, 5 intentional skips, 0 failures; focused AI integration: 13 passed. Alembic check, PostgreSQL smoke, and pip check passed. All 33 acceptance fixture rows were removed; all 17 application tables returned to their empty baseline and the four M6 views remained unchanged. Optional finding categories were not all required to be populated, and opt-in 100K tests were not rerun for this closeout.

### M9 - End-to-End Automation

**Status: COMPLETE**

Delivered: a bounded worker receives persisted M3 run IDs from the folder watcher and sweeps incomplete runs on startup; PostgreSQL advisory locking prevents concurrent workers and lock loss stops processing. M4 persists `ops.etl_checkpoints` atomically with DQ evidence and its stage transition. Reconstruction verifies archived source integrity, transformation and settings identity, accepted-data and DQ fingerprints, and counts before M5 receives rows. Missing legacy checkpoints or mismatches require manual recovery; repeated processing does not duplicate DQ evidence. M5 loads transactionally and idempotently, M6 verifies KPI readiness, and optional automatic AI reuses M8 while preserving manual generation and loaded analytics.

Migration `d4f82c9a17b3` added `ops.etl_checkpoints` and was applied and verified on primary `supply_chain_analytics` after a complete backup and isolated restore test. All four M6 views remained unchanged. M9-C isolated regression: 460 passed, 5 opt-in skipped; focused verification separately passed 97 tests. Two older M8 integration modules were excluded from the current-schema regression and separately passed 13 tests at their pinned `a91d6e4c2b8f` revision. Primary watcher acceptance loaded 3 of 3 source rows, quarantined 0, inserted 36 analytics rows, passed all 6 KPI queries, and ended `COMPLETED`; a worker restart added no duplicates. Automatic AI was disabled, no Groq call occurred, and dashboard read-only checks passed. Cleanup removed exactly 41 test-owned database rows and the verified archive; all 18 application tables returned to the original zero-row baseline, the four M6 views and migration revision remained unchanged, PostgreSQL smoke passed, and the verified backup was retained. Live automatic Groq generation was not part of primary acceptance.

### M10 - Hardening and Interview Demo

**Status: LOCAL TECHNICAL AND DOCUMENTATION VERIFICATION COMPLETE; OPERATIONAL ACCEPTANCE OPEN**

Scope: 100,000-row performance test, failure simulations, security audit, final documentation, architecture diagrams, clean demo reset, scripted interview walkthrough, and acceptance testing.

M10-A2 processed the 100,000-row sample in an isolated PostgreSQL environment on the local 8 GB Windows laptop: 98,000 accepted, 2,000 exact duplicates removed, and 443,644 relational rows loaded. Total processing took 46.50 seconds; peak Python private memory was 1.350 GiB and minimum available system RAM was 1.619 GiB. All three provisional benchmark targets passed without production optimization. The four individual opt-in 100K tests were not all rerun at the final project head; this end-to-end measurement is not a service-level guarantee.

M10-C2 verified the existing watcher and bounded worker with July and August 2026 synthetic CSVs in an isolated PostgreSQL instance. The July run accepted 3,998 of 4,000 source rows and the August run accepted 3,999 of 4,001; each removed two exact duplicates and reached `COMPLETED`. July remained available after August ingestion. All twenty M6 KPI results matched the tested July, August, and combined date ranges, and August's equal-length preceding comparison used July 1-31. The dashboard's eight pages rendered, and the demo database returned to its empty baseline after ownership-checked cleanup. These measurements describe the local test, not guaranteed operating targets.

The Google Meet screen-sharing rehearsal was deferred by the project owner and has not been tested. It is optional operational verification, not evidence of screen-sharing performance. The definition-of-done criterion for resetting and demonstrating locally **from documented commands** still needs a separate operator execution and review of this final written guide; the M10-C2 local run used ignored helper scripts and was reset afterward. Documentation verification passed, but that reproducibility check remains open before the whole project can be declared accepted.

## 23. Definition of Done

The project is complete when all of the following are demonstrated and verified:

- A user drops one valid CSV into `data/inbox/` and processing begins automatically.
- Duplicate file content cannot create duplicate production data.
- Dirty data follows the documented deterministic DQ policy.
- Unsafe rows are quarantined with reasons and run traceability.
- Accepted data loads into PostgreSQL transactionally and reconciles to the source run.
- Required KPIs are correct, tested, filterable, and expose relevant denominators/exclusions.
- The dashboard reflects the latest successful PostgreSQL state without reading the raw CSV.
- Groq optionally produces grounded structured insights from curated aggregate context.
- AI failure does not block or invalidate deterministic analytics.
- Technical failures remain recoverable without corrupting prior accepted data.
- Every major stage and loaded record is traceable through `ingestion_run_id`.
- The 100,000-row validation dataset processes successfully within measured local resource expectations.
- The project can be reset and demonstrated locally in an interview from documented commands without exposing secrets.
