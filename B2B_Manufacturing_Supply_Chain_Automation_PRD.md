# B2B Manufacturing Supply Chain Analysis Automation

> **Single PRD (2026-11-15):** this file is the only product requirements document for the project, including the analytics chatbot. Use only this PRD for requirements. Chatbot runtime requirements (agent harness, carrier rules, NLU, LLM integration, tool contract, evidence, answer generation and final verification) are in §16.2–16.5. `AI_ANALYTICS_CHATBOT_PLAN.md` is a supporting plan; where any other document differs from this PRD, this PRD governs.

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


## Product Requirements Document

**Current status (2026-11-15):** P0-CUTOVER and CHATBOT-M1 through M5 are complete.
The proposed CHATBOT-M5H (Agent Harness, section 16.2) precedes CHATBOT-M6, which is next after it; neither is started. Normal live Groq dispatch remains disabled. The dated status below is historical.

**Historical stage (2026-11-02):** documentation consolidation and authoritative roadmap alignment (PROJECT_ROADMAP.md).
P0 recovery preservation and supervised historical 100K audit Trial 2 were complete (PASS, 431.37s, peak memory 929 MB, swap 0).
The then-next milestone is P0-R1 (100K historical backup/restore readiness and isolated acceptance),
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

## 1. Document Control

| Field | Value |
| --- | --- |
| Project | B2B Manufacturing Supply Chain Analysis Automation |
| Document | Product Requirements Document |
| Canonical format | Markdown |
| Status | Active implementation source of truth |
| Architecture version | Folder-only intake; permanent SQLite default; PostgreSQL removal pending P0 |
| Current delivery status | M1-M9 complete; M10 local technical and documentation verification complete; operational acceptance open; Google Meet rehearsal deferred and untested |
| Pre-M10-C3 Git baseline | `1c7075e03bbac526a0f83d75f827d2f57287503d` |
| M9 implementation baseline | `85825502db863da492002e0c168100a0dc6ff232` |
| Historical PostgreSQL primary Alembic revision | `d4f82c9a17b3` |

This document is the single canonical product and implementation specification. Earlier PRDs that included email or Gmail ingestion are superseded and are not part of the active repository documentation set.

Architecture changes must be approved here before implementation. Milestones are gated: completing or reviewing one milestone does not authorize starting the next.

## 2. Product Overview

Manufacturing businesses receive large operational CSV datasets covering orders, production, inventory, suppliers, outbound shipments, freight, and delivery performance. Manual preparation is slow, repetitive, difficult to audit, and prone to inconsistent data-quality decisions.

The product automates the path from one local file drop to trustworthy operational analytics. A business or demonstration user places a CSV in `data/inbox/`; the system detects it, protects against partial or duplicate intake, archives the immutable source, validates and transforms its records, loads permanent SQLite, calculates KPIs, refreshes a database-backed dashboard, and optionally generates grounded AI explanations.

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
9. Loads accepted relational data into permanent SQLite transactionally.
10. Quarantines unsafe records with reasons and run traceability.
11. Refreshes KPI-ready database state.
12. Allows the dashboard to query the updated SQLite state.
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
- A permanent SQLite-backed Streamlit and Plotly dashboard.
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
    -> Permanent SQLite
    -> KPI Engine
    -> Streamlit / Plotly Dashboard
    -> manual M8 Generate Insights
    -> bounded M6 evidence / Groq structured codes
    -> Python validation and advisory rendering
    -> saved SQLite generation history / AI Insights page
```

### 7.1 Stage Responsibilities

**Folder monitor.** Watches only the configured inbox without recursion, performs a startup scan, normalizes duplicate filesystem notifications through a bounded queue, and shuts down cleanly.

**Ingestion service.** Enforces safe file paths, waits for stable readable files, accepts CSV files only, checks size, computes the checksum, prevents duplicate processing, archives accepted content, registers runs, rejects invalid files, and supports restart recovery.

**ETL and data-quality engine.** Validates the 69-column business schema and types, applies deterministic conversions and approved corrections, removes logged exact duplicates, checks invariants, flags anomalies, and separates accepted from quarantined rows.

**Permanent SQLite.** Stores typed operational metadata, masters and immutable transactional facts in one private local database, distinct from disposable ETL scratch. It is authoritative for accepted business data and dashboard queries. PostgreSQL implementations remain legacy, pending P0.

**KPI engine.** Computes tested metrics from accepted SQLite data and exposes consistent, filterable outputs with explicit exclusions and denominators.

**Dashboard.** Presents the latest successful state, historical runs, KPIs, exceptions, DQ evidence, and optional AI insights. It never computes from the raw CSV.

**AI insight service.** On explicit request, builds bounded M6 evidence, asks Groq to select approved codes and evidence IDs, validates their factual compatibility, renders advisory wording in Python, and stores generation history associated with a run. It fails independently of ETL and dashboard availability.

There is no CSV-to-JSON persistence step. The raw CSV remains in the archive for audit and replay; permanent SQLite stores typed relational records.

## 8. Technology Stack

Approved technologies are:

- Python 3.12.
- pandas and NumPy for vectorized data processing.
- Pandera for schema and rule validation.
- Standard-library SQLite for permanent business/operational storage and separate disk-backed ETL scratch.
- Independent reviewed SQLite migrations and schema checks.
- SQLAlchemy, psycopg and Alembic remain in the project for legacy/shared imports pending P0 review; SQLAlchemy retention requires its own evidence-based decision.
- watchdog for monitored-folder events.
- scikit-learn as an optional advisory anomaly-scoring dependency.
- Streamlit and Plotly for the dashboard.
- pydantic-settings and python-dotenv for typed local configuration.
- tenacity for bounded retries around transient external failures.
- pytest and pytest-cov for automated verification.
- Standard-library facilities including `logging`, `pathlib`, `hashlib`, `csv`, `datetime`, and `json` where appropriate.

The AI provider is Groq API and the approved model is `openai/gpt-oss-20b`.

AI is not authoritative for cleaning, deletion, record mutation, or KPI calculation. It consumes curated aggregates and anomaly summaries. Core ingestion, ETL, SQLite loading, KPI calculation, and dashboard use must continue when AI is unavailable.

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
migrations/              legacy PostgreSQL Alembic environment and revisions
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
  sqlite_ops/             permanent SQLite repositories, processing, KPI, AI and reliability
  orchestration/          shared/legacy orchestration contracts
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
- Accept `.csv` only in the shipment inbox. The quotation inbox (§10.5) accepts `.xlsx` only; `.xlsm`, `.xls`, `.csv` and other types are rejected.
- Reject zero-byte files and files above the configured maximum size.
- Sanitize filenames for bounded Windows-compatible archive and rejection paths.

### 10.3 Identity, Archive, and Recovery

- Compute SHA-256 by streaming bounded chunks.
- Treat SHA-256 as canonical content identity.
- Record a deterministic folder source identifier for event-level idempotency.
- Store one canonical `ingestion_files` row per checksum.
- Archive accepted content under a date-based directory with a checksum-based immutable name.
- Verify archive size and checksum after copy.
- Detect path collisions and never overwrite different content.
- Move structurally invalid files to `data/rejected/` with a machine-readable reason sidecar.
- Leave recoverable technical failures available for restart recovery.
- Resume unresolved folder runs safely after restart.

### Monthly incremental history — implemented

New monthly CSVs use the same folder pipeline and immutable archives; no second
monthly loader is required. Valid new keys add permanent history in SQLite.
Deleting an inbox copy or restarting does not delete accepted history. Files may
arrive out of business-date order. Duplicate content creates a duplicate receipt;
identical existing facts are no-ops, while changed immutable facts and conflicting
non-null master attributes fail closed. Monthly extracts are not a general
replacement/upsert mechanism. Whole-run DQ and one atomic business load remain.
Available 3/6/12-month results depend on actual loaded coverage; conversational
period resolution and missing-history explanations are planned chatbot work.

### 10.4 Implemented Ingestion Statuses

- `RECEIVED`: a new canonical file is safely registered and ready for ETL.
- `DUPLICATE`: the receipt resolves to existing canonical content and does not create a second archive.
- `REJECTED`: file-level validation makes the input unsafe to process.
- `FAILED`: an unexpected technical failure occurred and recovery evidence is retained.

M3 does not parse business rows, execute M4 ETL, or populate analytical tables.

### 10.5 Transporter quotation intake (approved requirement 2026-11-16; test-data generator implemented (QUOTE-M1, 2026-11-17); intake implemented and signed off (QUOTE-M2, 2026-11-17))

- **Folder:** a second intake folder `data/quotes/inbox` (with `data/quotes/archive` and `data/quotes/rejected`) receives transporter quotations. It is separate from the shipment inbox and uses the same file safety rules (stable file, size limit, SHA-256, no traversal or links, archive without overwrite).
- **Format:** Excel `.xlsx`, one sheet, read directly by code (`openpyxl` 3.1.5, approved and pinned with hashes in QUOTE-M1). No intermediate CSV is persisted.
- **Whole-file reject (approved 2026-11-17):** a file with more than one sheet, or whose header does not exactly match the columns below (missing or extra columns), is moved to `data/quotes/rejected` with a reason; none of its rows load.
- **Columns:** `carrier_id`, `customer_id` (blank = quote for all customers), `origin`, `destination`, `rate_per_kg_inr` (base rate), `extra_charges_per_kg_inr` (0 or blank = all inclusive), `extra_charges_note` (optional text, e.g. fuel surcharge + loading + toll), `quote_date`. Rates and charges are per kg only.
- **All-in quoted rate (approved 2026-11-17):** all-in = `rate_per_kg_inr` + `extra_charges_per_kg_inr`. Shipment cost per kg is an all-in price, so the all-in quoted rate is the one compared with the actual rate.
- **Validation:** `carrier_id` is checked on every row against known carriers (never taken from the file name); `customer_id` blank or a known customer; `origin` and `destination` not blank and each a location already present in shipment data (approved 2026-11-17); base `rate_per_kg_inr` > 0; extra charges ≥ 0 (blank = 0); `quote_date` is a valid date not in the future, given either as ISO text (YYYY-MM-DD) or as a native Excel date. Bad rows are quarantined with a reason, never dropped silently; good rows in the same file still load. Clarifications approved 2026-11-17 (QUOTE-M2): ids and locations are trimmed and compared case-sensitively with no fuzzy correction; `origin` is checked against the shipment `origin` values and `destination` against the shipment `destination` values (a city that appears only as a shipment destination is not a valid quote origin); rates are numbers or numeric text with up to 4 decimals and no business upper bound; "not in the future" uses the local date of the machine at processing time; rows that are completely empty are skipped and counted, not quarantined.
- **Header rule (approved 2026-11-17):** column names must match exactly (case-sensitive, surrounding whitespace trimmed), each once, in any order. Trailing empty header cells are ignored, but any data under an unnamed header column rejects the whole file.
- **Additional whole-file reject reasons (approved 2026-11-17):** besides more than one sheet and a header mismatch, a file is rejected when it is unreadable, corrupt or encrypted, is a macro workbook, exceeds the size limits (file size, uncompressed size, archive entries) or `QUOTE_MAX_DATA_ROWS` data rows, or has a header but no data rows. The 10% quarantine-ratio batch rejection of §11 does not apply to quotation files: rows that fail validation are quarantined and the good rows in the same file still load.
- **Update rule:** one current quote per key carrier + customer (or ALL) + origin + destination. The quote with the latest `quote_date` is always the current one, whether its rate is higher or lower than before (operator decision 2026-11-17). Example: 5 Sep ₹13 and 10 Sep ₹14 → ₹14 is current; if a later quote lowers the rate, the lower rate becomes current. The previous current quote moves to history. Rows that fail validation never take part. If one file has the same key on several dates, the latest valid row is the candidate; the file's older rows go to history if the candidate becomes current, otherwise they are quarantined with the candidate's reason. A same-date quote with the same rates is a no-op. "Same rates" means equal base rate and equal extra charges (blank extra = 0), compared as exact 4-decimal values; the note does not matter, so rows equal on date, base and extra but with different notes are the same quote and the lowest row's note is kept. Identical duplicate rows count once and are reported as duplicates. If the file's newest row for a key is a same-date no-op against the current quote, the file's older rows for that key are quarantined with reason "older than current quote". When a newer candidate becomes current, the file's older rows go to history without further checks on their rates (they are audit-only). A quote with a strictly earlier date than the current one does not replace it and is quarantined with reason "older than current quote". Two or more different rates for the key on the same latest date (in one file, or a new row against a current quote of that date) are all quarantined with reason "conflicting same-date quote"; the current quote, if any, stays, and the file's older rows for that key are quarantined with the same reason (approved 2026-11-17). An in-file same-date conflict takes precedence over "older than current quote", because it does not depend on database state. History holds every accepted quote that is not current (replaced quotes and older rows of the same file) for audit only and is never shown to users. There is no expiry; a quote stays current until replaced.
- **Storage (QUOTE-M2):** five SQLite tables in schema revision 2, included in backup/restore: `carrier_quotes` (current), `carrier_quote_history`, and three supporting tables `quote_files` (archived workbook identity), `quote_intake_runs` (one run per received file, with row counts and status) and `quote_quarantine` (quarantined quote rows with reason). Quote rows are kept out of the shipment `quarantined_records` and `ingestion_runs`, so shipment freshness, the Data Quality page and the backup audit are unchanged; quarantined quote rows are visible through the quote CLI `status` command only. Quotes never change shipment records or KPI formulas.
- **Operation (QUOTE-M2):** each file is applied in one transaction and re-applying is idempotent; a run left `RECEIVED` by a crash or a busy database is re-applied on the next sweep. Files in the inbox are processed in (modification time, name) order. The folder watcher processes the quote inbox (startup scan and a periodic sweep) and a run-once CLI does the same when the watcher is stopped. There is no quote dashboard page and no quarantine resolution workflow in QUOTE-M2: corrections arrive as new files. Quote archive files are not covered by the backup audit.
- **Test data:** a new generator `scripts/generate_carrier_quotations.py` (own fixed seed) makes synthetic quotes for the 12 transporters, all-in rate near each one's typical recent cost per kg (median per-shipment cost per kg of its latest 10 shipments on the route, across all customers, so outlier shipments do not move it; operator decision 2026-11-17), 6 carriers quoting base + extra charges and 6 all inclusive, some customer-specific and some for all customers, plus a few bad rows. Output (QUOTE-M1): `data/quotes/sample/` with 12 per-carrier files, 2 update files dated after the base files (so the newer quote replaces the older one), and a test-only `quotation_issue_manifest.csv` listing the bad rows (a test oracle, never business input). The shipment generator and its seed are unchanged.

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

Unsafe records branch to quarantine with DQ evidence. The accepted staging representation may initially be validated DataFrames or other controlled transient structures; no permanent business staging table is required; the current SQLite loader uses transient file-backed temporary staging. M4 owns validation, accepted/quarantined separation, DQ evidence, and reconciliation output. M5 owns authoritative production loading.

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

**Unresolved DQ policy gate:** the preceding approved formula subtracts all
`removed_duplicate_rows`; current batch DQ subtracts only raw exact duplicates,
not canonical duplicates. Preserve production behavior and evidence pending a
separate business-policy decision. Documentation alignment does not resolve this
conflict or change the 10% threshold.

## 12. Database Architecture

Permanent SQLite uses unqualified physical tables: operational traceability and normalized business data share one private database. `database/sqlite_schema.py` freezes revision 1 and migration digests; `database/sqlite_storage.py` validates version, identity, constraints and catalog drift. Schema revision 2 (QUOTE-M2) adds the five quotation tables of §10.5 and is applied to an existing revision-1 database only by the explicit operator command `python -m supply_chain_analytics.sqlite_ops.configuration upgrade` (one transaction, refused while another worker holds the database, never at startup). Future changes require new reviewed revisions and explicit operator actions, never startup initialization/upgrade. PostgreSQL `ops`/`analytics` schemas and Alembic remain independent legacy assets.

### 12.1 Operational Tables

- `ingestion_files`: canonical immutable file identity, unique SHA-256 checksum, original filename, archive path, size, and receipt metadata.
- `ingestion_runs`: one row per receipt or replay attempt, its source identifier, optional canonical file relationship, status, timestamps, counts, and failure/replay metadata.
- `data_quality_events`: rule-level corrections, flags, exclusions, and quarantine-linked evidence.
- `quarantined_records`: rejected row payload/context, reason code, source row number, resolution state, and run relationship.
- `etl_checkpoints`: durable M4 recovery identities, fingerprints and reconciliation.
- `ai_insight_generations`: separate saved M8 generation lifecycle/evidence.

There are six operational tables; SQLite migration metadata is additional infrastructure.

### 12.2 Analytical Master Tables

- `customers`
- `products`
- `suppliers`
- `plants`
- `warehouses`
- `carriers`
- `vehicles`

Master records retain first-seen and last-seen run traceability where defined by the schema.

### 12.3 Transactional Tables

- `orders`: order header and customer/date state.
- `order_lines`: product, supplier, quantities, prices, and order relationships.
- `production_records`: plant production plan/actual quantities, dates, defects, and downtime.
- `inventory_fulfillment`: warehouse stock movement, reorder levels, and stock-out state.
- `shipments`: order-line delivery, carrier/vehicle, quantity, timing, distance, damage, freight, utilization, and OTIF state.

Shipment `pickup_timestamp` and `delivered_timestamp` preserve the source business wall-clock values as canonical timezone-naive SQLite text. No UTC, machine-local, session, or other timezone may be inferred while the source contract remains timezone-naive.

Foreign keys connect facts to masters, transactions to their parent records, and loaded data to `ingestion_runs`. Checksum uniqueness prevents duplicate canonical files. Production loading uses transactional boundaries, bulk operations, reconciliation, and rollback on failure. SQLite stores no raw CSV blob; the archive holds the raw file.

M5 consumes the validated M4 `ETLResult` directly and intentionally maps all 69 canonical columns into 12 normalized analytics tables. One business batch uses one atomic SQLite transaction with bounded file-backed temporary staging and merges, conservative master enrichment, immutable facts, conflict and FK validation, reconciliation, and successful-run idempotency. M4 evidence/checkpoint persistence commits before the M5 business load; internal reads remain at most 128 rows within the 5,000-source-row ceiling. Permanent staging tables are not used.

### 12.4 Analytical Query Contracts

The KPI and dashboard layers consume controlled SQLite views and versioned service/query contracts rather than independently rebuilding critical formulas in UI pages. The permanent SQLite schema supplies exactly these four analytical views for M6:

- `vw_production_performance`
- `vw_inventory_health`
- `vw_delivery_performance`
- `vw_freight_cost_analysis`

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

The service returns immutable filter and KPI result contracts, and supports parameterized filters, trends, supported breakdowns, and previous-period comparisons. It reads SQLite through the permanent KPI service and does not mutate business records or change `ANALYTICS_READY`.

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

M7 delivered seven functional pages and an AI Insights placeholder; M8 made the eighth page functional. Global filters are date, plant, warehouse, customer, product category, and carrier where applicable. Date, customer, and product category are shared across business pages, while plant, warehouse, and carrier controls appear on applicable domain pages. The M8 AI page has its own applied filters and discloses the supported scope for each evidence domain. M7 consumes M6 KPI/filter/trend/breakdown/period-comparison service contracts for KPI values; it must not independently query raw business tables to recalculate or duplicate KPI formulas. Its direct SQLite queries outside the M6 service are limited to bounded operational run/DQ evidence, freshness, and filter options. Pages must not reread raw CSV. SQLite renders bypass legacy PostgreSQL TTL caches and reopen validated snapshots to see committed state; manual refresh requeries without rebuilding the application. The AI page uses short evidence/history reads instead of holding a render-wide transaction across generation. Charts require usable hover values and supporting drill-down tables. AI-generated numbers cannot replace database-computed KPIs.

**Monthly freight spend (approved requirement 2026-11-16; implemented (DASH-M1, 2026-11-17)):** the Delivery and Freight page shows a bar chart of total freight cost for the last 4 complete months, each with the change versus the previous month in ₹ and % and an increase/decrease label. It uses the M6 `total_freight_cost` monthly trend (no new formula) and respects page filters. Fewer than 4 months of data shows what exists and says so; the current partial month is not included.

## 16. AI Insights

The implemented provider is Groq API with model `openai/gpt-oss-20b`, prompt `m8b-prompt-v5`, and strict output schema `m8b-output-v3`. A user can click `Generate Insights` for the latest eligible analytical run (`ANALYTICS_READY`, `AI_PENDING`, or `COMPLETED`). M9 can call the same M8 service automatically when `AUTOMATIC_AI_GENERATION` is enabled; it defaults to disabled. M8 captures an at-most-16-KiB M6 evidence snapshot, including selected KPI results, bounded trends and breakdowns, and run-scoped DQ counts. KPI evidence is **cumulative analytics at capture**, associated with the selected run; it does not necessarily describe only that run's rows. Raw CSV, customer identities, and full source records are not sent to Groq.

Groq selects from seven approved observation codes across six required category fields: `executive_summary`, `positive_signals`, `risks`, `possible_drivers`, `recommended_checks`, and `data_quality_caveats`. `executive_summary` is mandatory; the five optional category arrays may be empty. Each coded finding cites an evidence ID. Python checks the code, category, evidence kind, KPI/domain, value conditions, and applicable filter/date semantics. It derives the suggested-check code from the validated observation code and renders all advisory wording deterministically. Groq does not supply arbitrary finding prose, KPI numbers, units, dates, or suggested-check codes. The AI cannot claim unsupported causation, mutate authoritative data, or replace M6 KPI calculations.

M8 stores separate AI generation records with `PENDING`, `SUCCEEDED`, or `FAILED` states, an evidence snapshot, safe failure code, and token usage when available. Request identity includes run, filters, evidence, model, prompt, and schema versions. Matching successful requests are reused; prior attempts remain in history. A dashboard reload reads saved output without another provider call. Invalid output and provider failure are nonblocking and do not change business records. M9 can advance a loaded run through `AI_PENDING` to `COMPLETED`; a recorded known AI failure remains visible in generation history, and ambiguous provider outcomes require manual review without automatic replay. `COMPLETED` means pipeline processing ended, not that AI succeeded.

### 16.1 Conversational analytics — CHATBOT-M1..M5 complete; M5H and M6 implemented (AGENT-M1..M9, AGENT-FIX-P0..P2D)

The approved future product scope extends AI Insights to natural-language
questions and validated follow-ups over permanent SQLite history. Required outputs:

- Customer-specific carrier comparisons/recommendations using freight cost,
  transit speed and OTIF, with eligible counts, comparable cohorts and trade-offs.
- Diagnosis and evidence-backed corrective-action advice for all twenty existing
  KPIs, distinguishing observed facts, possible contributors and proposed actions.
- Historical custom and trailing 3/6/12-month queries, explicit metric date bases,
  calendar/equal-day comparisons and incomplete-history disclosure.
- Local entity clarification and visible inherited customer/carrier/date context;
  fresh read evidence for follow-ups after monthly commits.

Existing carrier-filtered service KPIs use non-exclusive whole-order-line cohorts;
exclusive single-carrier comparisons are a separate proposed attribution policy,
not an existing canonical carrier breakdown. No new KPI formula is authorized.

Future Groq interpretation proposes typed intents only. Local validation dispatches
approved parameterized read-only operations; deterministic code owns values,
rankings and evidence. Conversation stays session-only; existing M8 saved history
remains separate. Require redaction, bounded attempts/tokens/queries, evidence
validation, deterministic fallback and no invented causes or guaranteed savings.
The chatbot plan is the detailed extension plan;
its proposed thresholds/ranking policies await review. P0 must be accepted before
Chatbot M1–M6; neither phase begins under this documentation approval.

### 16.2 Runtime agent harness — CHATBOT-M5H (approved requirement 2026-11-15; implemented (AGENT-M1..M9, AGENT-FIX-P0..P2D))

The runtime agent is wrapped in a harness: an enforced, machine-checkable contract per agent plus runtime code that applies it. The harness wraps the existing M1–M5 modules without changing their behavior and is delivered as CHATBOT-M5H before CHATBOT-M6, so M6 adversarial and accuracy testing runs against the harnessed system.

- **Contract per agent:** typed input schema, typed output schema, responsibility statement including what it must not do, tool allowlist, and validators run on every call. The prompt describes the contract; code enforces it.
- **Roles:** the **Planner** is an LLM agent. It interprets the question (including clarification) and proposes a plan of allowlisted read-only tool calls. The **plan validator**, **executor** and **evidence validator** are deterministic code with the same contract format. The executor runs the validated plan against read-only SQLite; every number, ranking and evidence ID comes from code, never from the model. Natural-language understanding (NLU) is part of the Planner, not a separate agent (decided 2026-11-15; see §16.4).
- **Autonomy:** a bounded read-only tool loop. The planner may choose and chain allowlisted tools, and may re-query when evidence is insufficient, within a step budget and a per-turn hard cap on LLM calls (proposed: 6). There is no SQL tool, no write path and no open-ended agent.
- **Internal feedback loop (core):** a contract violation does not raise a user-visible error. The validator returns specific structured feedback to the LLM (for example, which claim mismatches which evidence value), the LLM corrects, and the output is re-validated. There are two independent retry budgets: plan stage (max 2) and answer stage (max 2). Only when the relevant budget is exhausted does the system return a safe deterministic "cannot confirm" fallback. Raw errors and internals are never shown to the user.
- **Clarification:** the planner asks the user (for example priority cost/speed/OTIF, route, ambiguous names) by emitting a `clarify` output that the validator checks; no separate clarifier agent.
- **Orchestration (operator decision 2026-11-15):** the agents and the automation connecting them are implemented with **LangGraph**. Implementation code MUST use LangGraph for this. LangGraph is a new dependency, so adding it needs separate explicit operator approval at implementation time. Harness contracts, validators and retry budgets apply to every LangGraph node and must not depend on LangGraph internals.
- **Deferred:** user feedback capture (thumbs up/down, corrections) and the offline improvement loop (failures become regression cases; humans approve every prompt or contract change; no automatic prompt rewriting) belong to a later milestone.

### 16.3 Carrier recommendation rules (approved requirement 2026-11-15; supersede the proposed M3 gates; implemented (AGENT-M1..M9, AGENT-FIX-P0..P2D))

- **Question shape:** the user supplies a customer, route (origin to destination) and optionally quantity. The planner asks for a missing route (when the customer has more than one) and for priority (cost, speed or OTIF).
- **Comparison group:** customer + route + carrier. Rates of one carrier for other customers or routes are never mixed in.
- **Primary metric:** cost per kg = `freight_cost` ÷ total shipped kilograms (the freight total is treated as an inclusive price; no surcharge/GST breakdown exists in the data). Cost per kg is always shown first and carries priority. Estimated total (cost per kg × quantity) is optional and labelled a history-based estimate, not a quote.
- **Basis and recency:** the latest 10 shipments per group, with the date range shown. Fewer than 10 means use all available and say how many. If the latest of them is older than 6 months (configurable), show a stale-rate warning. Shipment count is not a quality gate; recency is. A carrier with zero shipments for the customer + route has no evidence and is simply left out of the comparison (no estimate, no mention in the ranking); every other carrier is compared on its own latest 10 shipments for that customer + route.
- **Output:** top three carriers for cost (lowest, second, third), speed (fastest, second, third) and OTIF, each with evidence IDs. With one carrier in the group, show its rate without a ranking.
- **Removed as defaults:** the proposed minimum 30 shipments, the 70% common-cohort coverage floor and the strata standardization. When vehicle types differ, show only a note that direct comparison may not be like-for-like.
- **Quoted rate (approved requirement 2026-11-16; implemented QUOTE-M3 in FINAL-FIX 2026-11-18; the verifier checks the number against quote-table evidence built by code):** for each carrier in the top three, the answer also shows its current quoted rate per kg next to the actual rate, e.g. "ABC Transport: actual ₹13.00/kg (last 10 shipments), quoted ₹12.00 + ₹1.50 extra = ₹13.50/kg all-in" (an all-inclusive quote shows one number). Lookup order: the customer's own quote for the route, else the carrier's all-customers quote for the route, else "no quote on file". Ranking stays on actual history; the quote is shown, not used to re-rank. The actual rate can differ from the quote: the actual rate is the ratio of sums over the customer's own latest 10 shipments on the route (outlier-sensitive), while the quote is near a typical price across all customers; both numbers are shown as they are. Code reads the quote; the LLM never supplies the number; the verifier checks it against the quote table (PRD §10.5).
- **Unchanged:** no savings, revenue/profit or causal claims; no volume estimate from quotes; AI never modifies authoritative records.

Code, tests and the approved-scope boundary for these rules are set in the milestone plan; this documentation change does not authorize implementation.

### 16.4 NLU within the Planner (approved requirement 2026-11-15; implemented (AGENT-M1..M9, AGENT-FIX-P0..P2D))

- **Placement:** NLU is the Planner's `interpretation` output (intent, entities, missing fields). There is no separate NLU agent and no extra LLM call.
- **Language:** English only. Tamil, Tanglish and other languages are out of scope for now; non-ASCII input stays rejected with the polite message. Answers are English.
- **Input contract:** the sanitized question, with catalog-matched customer and carrier names replaced by opaque tokens, plus visible session context (resolved IDs, filters).
- **Redaction:** a local pre-pass tokenizes catalog-matched customer/carrier names before any LLM call; these names never reach the LLM. Unmatched mentions are scrubbed of secrets/PII and sent as-is, and the Planner asks for clarification.
- **Output contract (`interpretation`):** `intent` from a closed list (anything outside it is `unsupported`; the existing 13 `IntentKind` values are reconciled with the list, `compare_periods` added, final list fixed at M5H planning); entities customer, carriers, route origin/destination, quantity `{value, unit}` with unit `kg` or `pieces`, priority (cost, speed, OTIF), period (relative or start/end date), KPI key and dimension; plus a `missing_required` list. Entities are raw mentions or tokens; the LLM never creates IDs.
- **Responsibility:** extract intent, mentions, quantity and period only. **Must not:** resolve IDs, compute, call data tools, guess missing values or invent names. **Tool access:** none during interpretation; resolution is code (`resolution.py`).
- **Quantity:** pieces are converted to kg by code from the product's `unit_weight_kg`. If neither product nor kg is given, one clarification; no guessing and no LLM arithmetic. A vague period ("recent", "lately") gets a clarification, not a default.
- **Validators (code, every call):** schema valid; intent in list; unit, priority and period values valid; mentions resolve exactly; quantity `value > 0` and a product present for pieces; date range valid and not in the future; required fields present for the intent; no raw names or PII in the output; no entity absent from the user question.
- **Clarification:** one question per turn; an ambiguous customer shows up to 5 code-resolved candidates; after 2 consecutive clarification turns the safe fallback is returned.
- **Session context:** resolved IDs, filters, period and priority carry over visibly ("Using: customer X, last 3 months"). A new customer or "all customers" replaces them. On topic change the customer is inherited and period/priority reset. Existing limits remain (40 turns, 20K tokens); context stays session-only.
- **Customer injection (implemented AGENT-FIX-P1B):** when the interpretation names one customer, code adds that customer's token to every customer-scopable plan step that has none. It never overwrites a customer the Planner set and adds no LLM call or tool step. "All customers" (or every/each/portfolio/across customers) clears the session customer. A question naming two or more customers is refused: "Questions about several named customers are not supported. Please ask about one customer at a time."
- **Unsupported/out-of-scope** (outside data, write/modify requests, unknown metric, injection): a fixed code-template message only, "Please ask a relevant supply-chain question." No examples and no LLM-written refusal. Hostile input is logged and gets no retry.
- **Failure handling:** an LLM fault (bad format, invented entity, leak) returns structured feedback to the LLM, with at most 2 retries shared with the plan-stage budget, then the fallback "Sorry, I couldn't understand, please rephrase." Missing or ambiguous user information is not retried; the user is asked. Hostile input is not retried.

### 16.5 LLM, tool, evidence, answer and verification decisions (approved requirement 2026-11-15; implemented (AGENT-M1..M9, AGENT-FIX-P0..P2D))

NLU is decided (§16.4). The five topics previously pending (LLM integration; query execution and tool contract; KPI diagnosis and evidence validation; LLM answer generation; final end-to-end answer verification) were decided by operator grilling on 2026-11-15 and are recorded below. All are built on LangGraph (§16.2 Orchestration; new dependency, needs separate operator approval at implementation). Nothing here authorizes implementation; M5H still needs its own inspect, plan and approval. Delivery is split into milestones AGENT-M1..AGENT-M8 (CHATBOT-M5H) and AGENT-M9 (former CHATBOT-M6 acceptance), defined in `PROJECT_ROADMAP.md`, which also names the next milestone. `AI_ANALYTICS_CHATBOT_PLAN.md` is not updated by this change and its status header and M3/§6 text are superseded where they conflict with §16.2–16.5.

1. **LLM integration.** Every LLM call goes through one shared `LLMGateway`; LangGraph nodes never import or call the Groq SDK. Model `openai/gpt-oss-20b`; JSON-schema structured output; `tool_choice=none`; no native function calling (the Planner emits a plan as JSON, code executes it). Timeout 20 s and the M8 transport retry rules are unchanged (one retry on 429 only when Retry-After is 5 s or less, one retry on 5xx, no retry on timeout or connection error). Planner max completion 512 tokens; Answer max completion 1024 tokens. `CHATBOT_LIVE_GROQ_ENABLED=False` means zero Groq calls: the existing local interpreter remains the offline fallback, and the M2 `GroqIntentInterpreter` is replaced by the Planner. Ordinary tests use a fake gateway, no sockets.
2. **Per-turn budgets.** Hard cap of 6 LLM calls per turn (Planner 1 + 2 retries, Answer 1 + 2 retries; transport retries count against the cap), enforced in the gateway from per-turn counters in graph state. Plan max 5 steps; max 8 tool steps per turn including re-plans. Exceeding a cap stops the graph and returns the safe fallback.
3. **Tool contract.** The Planner only emits a plan of `{tool, args}` steps and runs nothing, which resolves the §16.2 (Planner proposes tools) versus §16.4 (no tool access during interpretation) wording: the Planner has no tool access; the code executor runs the validated plan. The plan validator checks tool names against the registry allowlist and arguments against schemas; no SQL and no free text. The executor runs all steps with no LLM call between steps. The Planner is called again only when plan validation fails (plan retry budget 2). Each tool declares its arguments in the registry (`chatbot/tool_capabilities.py`). A tool is customer-scopable only if it declares a `customer` argument and really filters by it; this set is `CUSTOMER_SCOPABLE_TOOLS`. The executor rejects any argument a tool does not declare and returns the declared names as LLM feedback.
4. **Sizes and errors.** User question max 500 characters. Evidence sent to the Answer call max 16 KB, top 20 groups per tool; truncation is reported as a `DataLimitation` and stated in the answer. LLM-caused faults (unknown tool, invalid argument, invalid plan) return a structured error code to the LLM as feedback. System faults (database error, tool crash, timeout) never go to the LLM; the user gets a safe retry-later message. `NO_DATA` is a valid result, not an error, and is answered as "information not available in data". Raw exceptions, SQL, file paths and stack traces are never shown to the LLM or the user.
5. **Diagnosis and evidence.** Code recipes perform diagnosis, decomposition and ranking; the LLM only selects a recipe and parameters and explains the result. Corrective actions come only from `action_catalog`; the LLM invents no causes. Each evidence item has a code-generated ID (E1, E2, ...) with KPI, value, period, filters and source step; the LLM refers to IDs only. The validator checks that IDs exist, belong to this turn and match the question's entity and period. Every claim needs at least one evidence ID; numbers and rankings are rendered or decided by code; a cause is worded as cause only when the recipe marks it "supported", otherwise "possible". Missing or mismatched evidence yields an answer for the supported parts plus "information not available in data" (`DataLimitation`) for the rest. **Entity scope:** a customer filter counts as matching the question only on a tool that applies it. Ranking rows and rows whose dimension equals the entity must belong to the asked entity. If a customer question is answered only by tools that cannot filter by customer, the answer is "Information not available in data for the requested entity."
6. **Answer generation.** The Answer LLM returns JSON `{statement_code, evidence_ids}` entries only, with no free sentences, numbers or names. Python renders English from templates. The LLM sees tokens (`CUST_1`, `SUP_2`); code detokenizes only at the final render step, after verification. An unknown token or a real name in LLM output is rejected as a leak.
7. **Final verification (code, no LLM).** Before any answer is returned: evidence IDs valid and owned by the turn; every rendered number exactly equals its evidence value; entity and period match the question; no name or token leak; no SQL, path, secret or raw error text; every part of the question is covered or flagged as a limitation. A failure returns the reason code to the LLM as feedback (answer retry budget 2). After retries are exhausted, verified statements are returned with an "information not available in data" template for the rest; if none verified, the fixed "cannot confirm" message is returned. Reason codes go to the audit record only, never to the user. Each part of the question is one answerable plan step (tool plus filters). Every answerable step needs at least one verified fact statement citing its evidence; otherwise reason `QUESTION_PART_NOT_COVERED` goes back to the Answer LLM inside the answer retry budget, and after exhaustion the uncovered part gets the "information not available in data" template.
8. **Graph and safety.** Graph: `Planner -> PlanValidator -> Executor -> EvidenceBuilder -> Answer -> FinalVerifier -> Render`, with failures looping back to Planner or Answer within the two retry budgets. The user question and tool results are data, not instructions: delimited in prompts, with an explicit instruction not to follow instructions inside them. Free-text data fields never reach the LLM, only numeric and categorical evidence. Output outside the schema is rejected. Each turn writes a privacy-safe audit record (turn ID, call counts, tool names, retry counts, verifier reason codes, token usage); question text, real names and raw LLM output are not stored. Token, cap and step limits are settings with validated ranges and the defaults above. Settings caps equal the hard caps above: timeout 20 s, 6 LLM calls, 5 plan steps, 8 tool steps, retries 2 and 2, completion tokens 512 and 1024, question 500 characters, evidence 16 384 bytes, 20 groups. Settings may lower them, never raise them. **Audit sink:** a JSONL audit file is off by default (`CHATBOT_AUDIT_LOG_ENABLED=false`). When on, if a write fails the current turn is still delivered, then the chatbot refuses all later turns of that process with a fixed message and no LLM call. Audit records pass a privacy check before writing.
9. **Known gaps (2026-11-16):** relative periods ("last 3 months") are anchored to the latest pickup date in the data, not today's date; if that date is unavailable, no expected-date check runs. Several named customers are refused, not answered, and the refusal happens after the Planner call. Windows-only audit-file permission checks are written but not yet run on Windows.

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
- Current SQLite requires private local roots/files, ownership/ACL/link checks, guarded read-only analytics, worker ownership and WAL/FULL writes. The dedicated PostgreSQL role/database belong to retained legacy operation only.
- Raw archive integrity is verified with size and SHA-256 and protected against overwrite collisions.
- Local paths are normalized, constrained to configured roots, and protected against traversal, links, and reparse points.
- Logs use run IDs, stages, and error codes while redacting credentials and sensitive connection data.
- AI receives curated aggregates by default, not the raw 100,000-row dataset or unnecessary identifiers.
- Quarantine and DQ evidence must support audit without exposing secrets.
- Dependencies and migrations are reviewed and pinned or constrained as needed during hardening.

## 19. Testing Strategy

- **Unit tests:** configuration, sanitization, stability checks, hashing, identity, business transformations, DQ rules, and KPI formulas.
- **Integration tests:** repository behavior, folder-to-ingestion flow, SQLite constraints, transactions, storage guards and data access; retained PostgreSQL integration remains outside ordinary SQLite verification.
- **Migration tests:** SQLite explicit initialization/upgrade, immutable revision/digest validation, atomic failure and catalog drift; no assumed downgrade of live data. Legacy Alembic upgrade/downgrade results remain historical.
- **DQ tests:** use the issue manifest solely as an oracle for the deliberately injected missing, outlier, and duplicate cases.
- **KPI tests:** compare all critical formulas with hand-calculated records, including missing-value exclusions.
- **Dashboard data-access tests:** prove M7 consumes M6 KPI contracts, uses SQLite for run/DQ data, and respects filters and run state; dashboard pages must not recalculate KPI formulas independently.
- **AI tests:** mock provider responses, retries, structured output, caching, redaction, and nonblocking failure.
- **End-to-end tests:** file drop through completed deterministic and optional stages.
- **Failure and recovery tests:** locked/incomplete file, duplicate events, archive/database failure, interrupted processing, and restart.
- **Performance tests:** measure the 100,000-row sample for memory, transformation, load, and dashboard query behavior.

Tests must not depend on Gmail, an email account, or mailbox state. External provider calls are mocked unless a separately approved live smoke test is explicitly requested.

Future chatbot verification adds independently calculated twenty-KPI diagnoses,
customer/carrier attribution/comparability, rolling/calendar dates, monthly overlap,
restart/freshness, prompt injection, redaction, session isolation, bounded queries
and provider-failure tests. Ordinary verification uses mocked Groq and disposable
SQLite with network/PostgreSQL blocked. Performance workloads and live-provider
smokes require separate authorization. Local private single-user deployment is the
supported direction; Windows revalidation, cloud/multi-user operation and long-history
capacity remain separate gates, not claims of unlimited growth.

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

Prefer bounded memory, vectorized pandas/NumPy operations, reviewed SQLite staging/bulk merges, row-safe views and bounded exact aggregation, bounded API/database retries, streaming checksums, and explicit memory/time measurements. Avoid unnecessary in-memory duplication and repeated full-file copies. The design should allow evidence-based chunking without changing business rules or audit semantics.

## 22. Final Ten-Milestone Roadmap

Historical original M1–M10 delivery record; PostgreSQL-specific implementations, migrations and measurements below are preserved as verified history, not the current backend contract. Later permanent SQLite authority supersedes the backend choice. P0-CUTOVER, CHATBOT-M1 and CHATBOT-M2 are complete; CHATBOT-M3 is active, with M4–M6 planned in AI_ANALYTICS_CHATBOT_PLAN.md.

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
- Accepted data loads into SQLite transactionally and reconciles to the source run.
- Required KPIs are correct, tested, filterable, and expose relevant denominators/exclusions.
- The dashboard reflects the latest successful SQLite state without reading the raw CSV.
- Groq optionally produces grounded structured insights from curated aggregate context.
- AI failure does not block or invalidate deterministic analytics.
- Technical failures remain recoverable without corrupting prior accepted data.
- Every major stage and loaded record is traceable through `ingestion_run_id`.
- The 100,000-row validation dataset processes successfully within measured local resource expectations.
- The project can be reset and demonstrated locally in an interview from documented commands without exposing secrets.

Future chatbot acceptance additionally requires the phase-specific accuracy, privacy, customer/carrier recommendation, twenty-KPI diagnosis, period/follow-up, performance and operator/professional review gates in the chatbot plan. Original milestone completion does not establish chatbot acceptance or close legacy S6/operational gaps.
