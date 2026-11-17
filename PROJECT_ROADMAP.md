# Project Roadmap & Authoritative Status Record

**Project:** B2B Manufacturing Supply Chain Analysis Automation  
**Authoritative Status Record Date:** 2026-11-04  
**Isolated Development Root:** `/home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development`  
**Live Production Root (Strictly Protected):** `/home/susil/Projects/supply_chain_analysis_automation`  
**Authoritative Reference:** This document is the single source of truth for current project status, verified evidence, milestone classifications, and execution order. Technical plans (`AI_ANALYTICS_CHATBOT_PLAN.md`, `BATCH_OPTIMIZATION_PLAN.md`, `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`) define technical design details.

---

## Current milestone status (2026-11-06)

P0-CUTOVER is complete: the retained live cutover advisor report records PASS,
56 live smoke tests and 12 application integration tests. CHATBOT-M1 is complete:
`/home/susil/sca_workspace/evidence/CHATBOT-M1/junit.xml` records 120 passing
tests and its independent advisor report records PASS. CHATBOT-M2 is complete:
its retained final advisor and integration reports record PASS, including one
controlled live Groq smoke; normal live dispatch remains disabled. CHATBOT-M3
is complete: `/home/susil/sca_workspace/evidence/CHATBOT-M3/final-regression.xml`
records 375 passing tests and its independent advisor report records PASS. CHATBOT-M4
is complete: `/home/susil/sca_workspace/evidence/CHATBOT-M4/final-regression.xml`
records 436 passing tests (197 chatbot suite tests, 32 Stage 1 foundation tests,
29 Stage 2 integration tests) and its independent advisor report records PASS
with zero P0/P1 issues. Two optional P2 suggestions are recorded (zero-delta wording
polish in `inspect_otif_components` and UI form caption polish). Manual Streamlit
user-acceptance testing is recorded as pending. CHATBOT-M5 (Rolling & Calendar Periods)
is complete: `/home/susil/sca_workspace/evidence/CHATBOT-M5/rereview-regression.xml`
records 473 passing tests (234 chatbot suite tests, 20 Stage 1 period tests, 17 Stage 2
freshness and calendar integration tests) and its separate independent advisor re-review
report records PASS with zero open P0/P1/P2 issues. All 20 KPI date mappings and the
`Asia/Kolkata` business timezone are conclusively verified.

**Update 2026-11-15 (documentation only; no code changed, nothing implemented):** a new
milestone **CHATBOT-M5H (Runtime Agent Harness)** is proposed and sits BEFORE CHATBOT-M6.
CHATBOT-M6 (Security, Accuracy, Performance, Integration & Acceptance) follows M5H and
tests the harnessed system. M5H is not started and needs operator approval to begin.
Approved requirements are in PRD §16.2 (agent harness: enforced per-agent contracts, LLM
Planner, code plan-validator/executor/evidence-validator, bounded read-only tool loop,
internal feedback loop with two retry budgets, safe fallback) and §16.3 (carrier
recommendation: customer + route + carrier, cost per kg primary, latest 10 shipments,
stale warning at 6 months, top 3 per priority). §16.3 supersedes the earlier proposed
CHATBOT-M3 gates (minimum 30 shipments, 70% coverage, strata standardization); the
existing M3 code still implements those gates until M5H or a later approved milestone
changes it. **NLU decided 2026-11-15:** part of the Planner, English only, names tokenized before the LLM, quantity in kg or pieces (PRD §16.4). **LangGraph** is the chosen orchestration for connecting all agents; code must use it (new dependency, needs separate operator approval at implementation; PRD §16.2). **Decided 2026-11-15 (PRD §16.5, documentation only, implementation not started and not approved):** LLM integration (single `LLMGateway`, Groq `openai/gpt-oss-20b`, JSON schema, no native function calling, live dispatch stays disabled), query execution and tool contract (Planner emits plan only; code validates and executes; 5 steps per plan, 8 tool steps and 6 LLM calls per turn), KPI diagnosis and evidence validation (code recipes, code-generated evidence IDs), LLM answer generation (codes plus evidence IDs only, Python renders, names detokenized last), and final end-to-end verification (code checks, retry budget 2, partial answer or safe fallback). AI_ANALYTICS_CHATBOT_PLAN.md status header, §6, §7, M2/M3/M6 sections, §11A and §12 were reconciled to PRD §16.2–16.5 on 2026-11-15. The PRD is the only PRD. Not yet reconciled: older rows later in this file (M2/M3 descriptions, M5H "proposed", chatbot guardrails diagram) and other docs (RULES.md, ARCHITECTURE.md, AGENTS.md, README.md, MILESTONES.md, DESIGN.md). M5H implementation still needs its own inspect, plan and operator approval.


### Chatbot agent milestones AGENT-M1..AGENT-M9 (approved naming 2026-11-15)

**Chatbot agent milestones and AGENT-FIX-P0..P2D complete (2026-11-16).** DASH-M1, QUOTE-M0, QUOTE-M1 and QUOTE-M2 complete (2026-11-17); QUOTE-M3 and FINAL-FIX complete (2026-11-18). No next milestone approved (see the quotation and freight-spend section below). Open items stay in MEMORY.md. Update this line when each milestone closes. Every milestone follows the AGENTS.md workflow (inspect, plan, operator approval, TDD, evidence, advisor and architecture review, MEMORY.md update, sign-off). Requirements: PRD §16.2–16.5 (the only PRD). AGENT-M1..M8 together are CHATBOT-M5H; AGENT-M9 is the former CHATBOT-M6 scope. The names AGENT-M1..M9 are distinct from the completed project M1–M10 and CHATBOT-M1..M5.

| Milestone | Scope | Depends on |
|---|---|---|
| **AGENT-M1** | Docs reconcile only (no code): stale chatbot text in RULES.md, ARCHITECTURE.md, AGENTS.md project state, README.md, MILESTONES.md, DESIGN.md and older rows of this file, aligned to PRD §16.2–16.5 | Operator approval |
| **AGENT-M2** | `LLMGateway`, chatbot settings with validated ranges, per-turn caps (6 LLM calls), fake gateway for tests, privacy-safe audit record; live Groq stays disabled | AGENT-M1 |
| **AGENT-M3** | Planner with NLU inside (PRD §16.4), name tokenization, plan JSON schema, code plan validator; replaces M2 `GroqIntentInterpreter`, local interpreter kept as offline fallback | AGENT-M2 |
| **AGENT-M4** | Executor and tool contract: registry allowlist, 5 steps per plan, 8 tool steps per turn, 16 KB evidence / top 20 groups, structured error codes, `NO_DATA` handling | AGENT-M3 |
| **AGENT-M5** | KPI diagnosis wiring (code recipes, `action_catalog`), code-generated evidence IDs, evidence validator | AGENT-M4 |
| **AGENT-M6** | Carrier recommendation rules PRD §16.3 (customer + route + carrier, cost per kg, latest 10 shipments, 6-month stale warning, top 3 per priority) replacing the old M3 gates | AGENT-M5 |
| **AGENT-M7** | Answer generation: `{statement_code, evidence_ids}` schema, Python templates, detokenize at final render | AGENT-M6 |
| **AGENT-M8** | Final verifier, full LangGraph graph wiring, retry loops and fallbacks (LangGraph dependency approval needed here) | AGENT-M7 |
| **AGENT-M9** | Security, accuracy, performance, integration and acceptance of the harnessed chatbot (former CHATBOT-M6) | AGENT-M8 |

Audit fixes after AGENT-M9 (all complete; evidence under `/home/susil/sca_workspace/evidence/AGENT-FIX-*`; offline regression totals from JUnit XML):

| Milestone | Scope | Status / evidence |
|---|---|---|
| **AGENT-FIX-P0** | Live flag runs the LangGraph harness; LangGraph approved and locked | Complete; regression 588 passed |
| **AGENT-FIX-P1** | Gateway transport hardening; executor fault routing; old Groq interpreter removed | Complete; 615 passed |
| **AGENT-FIX-P1B** | Verifier delegates to EvidenceValidator; settings capped to PRD; entity scope; customer injection | Complete; 697 passed |
| **AGENT-FIX-P2A** | Detokenize once at render; typed PlanOutcome; limits from settings | Complete; 735 passed |
| **AGENT-FIX-P2B** | Tracing guard, isolated graph run, recursion limit, forbidden-content scan, audit privacy | Complete; 912 passed |
| **AGENT-FIX-P2C** | Session-cached chat service; question-part coverage; JSONL audit sink settings | Complete; 1084 passed, 1 Windows skip |
| **AGENT-FIX-P2D** | Executor argument validation; tool_capabilities.py; multi-customer refusal; relative-period anchor; tokens in Answer prompt | Complete; 1152 passed, 1 Windows skip |

### Quotation and freight-spend milestones (approved naming 2026-11-16)

**No next milestone approved.** DASH-M1, QUOTE-M0, QUOTE-M1 and QUOTE-M2 are complete (2026-11-17); QUOTE-M3 delivered inside FINAL-FIX (2026-11-18; QUOTE-M1 was done before QUOTE-M0 at operator request). Update this line when each milestone closes. Each follows the AGENTS.md workflow (inspect, plan, operator approval, TDD, evidence, advisor review, MEMORY.md update, sign-off). Requirements: PRD §10.5 (quotation intake), §15 (monthly freight spend), §16.3 (quoted rate in carrier answers). Planning notes: `/home/susil/sca_workspace/evidence/QUOTE-DASH-PLAN/`.

| Milestone | Scope | Depends on / status |
|---|---|---|
| **DASH-M1** | Delivery and Freight page: bar chart of total freight cost for the last 4 complete months with change vs previous month (₹, %, up/down); uses M6 `total_freight_cost` monthly trend, no new formula; respects filters; fewer-than-4-months message | **Complete 2026-11-17** |
| **QUOTE-M0** | Docs: PRD §10.5, §16.3 quoted rate, AGENTS.md intake rule (applied 2026-11-16; reviewed and updated 2026-11-17: status lines, validation gaps G1–G4, QUOTE-M2 notes) | **Complete 2026-11-17** |
| **QUOTE-M1** | `scripts/generate_carrier_quotations.py` (own seed): synthetic `.xlsx` quotes for the 12 transporters near recent actual cost per kg, customer-specific and all-customers quotes, a few bad rows; `openpyxl` dependency with hash in the lock | **Complete 2026-11-17** (done before QUOTE-M0 at operator request) |
| **QUOTE-M2** | `data/quotes/inbox` intake with file safety, row validation and quarantine; SQLite revision 2 `carrier_quotes` (current) + `carrier_quote_history`; newer quote replaces current; backup/restore support; follow every PRD §10.5 validation and update rule (incl. Excel/ISO dates, per-row carrier check, same-date conflict, whole-file reject) | **Complete 2026-11-17** (evidence `/home/susil/sca_workspace/evidence/QUOTE-M2`) |
| **QUOTE-M3** | Chatbot: quoted ₹/kg next to actual ₹/kg for each top-3 carrier (customer quote, else all-customers quote, else "no quote on file"); no re-rank; verifier checks quote number; offline tests | **Complete 2026-11-18** (in FINAL-FIX; evidence `/home/susil/sca_workspace/evidence/FINAL-FIX`) |

The 2026-11-04 cutover review below is historical.

## Historical cutover review status (2026-11-04)

P0-R1 through P0-PG3 have reported milestone verifications in the isolated candidate.
P0-CUTOVER is **BLOCKED**. The latest review found that existing live work has
no backup, the full 975-item unified regression is incomplete, and the candidate
offline runner referenced a deleted test helper (repaired in P0-CUTOVER-G1).
Final focused evidence was 314 passed. The 24-file native identity digest matches
the approved baseline. Native dependency versions still need a reproducible lock.
The operator-approved current cutover admission threshold is 15 GiB. It
supersedes the former 25 GiB requirement for current cutover planning and does
not gate normal application startup. Cutover operations must remain sequential
and bounded, calculate actual temporary disk demand before each operation, and
stop for operator review if the measured demand cannot fit safely. The recovery
supervisor's 4 GiB runtime allocation ceiling and 5 GiB abort floor remain
unchanged. No live integration has occurred.
Sections below preserve the earlier roadmap and historical decision record;
status and next-step statements there describe the 2026-11-02 baseline.

## 1. Project Objective and Existing Features

### 1.1 Objective
The project automates end-to-end B2B manufacturing supply chain analytics for single-user local deployment. It ingests CSV files placed into a drop folder (`data/inbox/`), verifies and archives the raw source files immutably, performs bounded ETL and Pandera data quality validation, loads relational business data into an authoritative SQLite database, computes 20 deterministic KPIs, presents operational dashboards across eight Streamlit pages, generates optional advisory AI insights via Groq, and provides robust crash recovery and backup/restore capabilities.

### 1.2 Implemented Native Features
- **Intake & Folder Watcher:** File stabilization, SHA-256 duplicate detection, registration in operational store, immutable archiving to `data/archive/`, moving corrupt/unreadable files to `data/rejected/`.
- **Bounded ETL & Data Quality (M4):** Streaming chunked parsing (source batch ceiling $\le 5,000$ rows, internal chunk $\le 128$ rows), 6 Pandera data quality rule categories, quarantine tracking with evidence, deterministic DQ and checkpoint fingerprinting, and disk-backed scratch evaluation (`temp_store=FILE`).
- **Transactional Relational Loading (M5):** Atomic 12-business-table loading in a single transaction, schema integrity and foreign key validation, transition to `ANALYTICS_READY`.
- **Deterministic KPI Engine (M6):** 20 canonical KPI formulas implemented with scaled-integer `Decimal` arithmetic, filter allowlists, previous-period comparisons, weekly/monthly trend points, and bounded dimensional breakdowns.
- **Streamlit Dashboard (M7):** 8 responsive operational pages (`Overview`, `Delivery Performance`, `Production & Quality`, `Inventory & Stockouts`, `Logistics & Freight`, `Data Quality`, `Run History`, `AI Insights`), render-wide read snapshots, and safe parameter handling.
- **Advisory AI Insights (M8):** Groq API client integration (`openai/gpt-oss-20b`), structured evidence assembly from committed M6 data, strict schema revalidation, token usage tracking, and SQLite generation history.
- **End-to-End Orchestration (M9):** Unified daemon coordinating folder watcher, ETL pipeline, KPI updates, and optional automatic AI insight generation.
- **Authoritative SQLite Storage (S5-A through S5-F2):** Local default single-user database with 12 business tables, 6 operational tables, 4 analytical views, OS worker lease, WAL journaling, `synchronous=FULL`, and streaming backup/restore APIs.
- **Historical Recovery & Scale Compatibility (P0-D1 through P0-D3-4):** Authenticated historical recovery wrapper (`historical_v1.py`), SHA-256 profile pinning 81 verified source files and frozen Python 3.12.3 / SQLite 3.45.1 / pandas 3.1.0 runtime, isolated `-I -B` subprocess execution, context-scoped policy scaling up to 100,000 rows / 1,800 seconds.

---

## 2. Current Implementation Architecture

```mermaid
flowchart TD
    subgraph Intake ["Intake Channel (Strictly File-Based)"]
        Inbox["data/inbox/*.csv"] --> Watcher["Folder Watcher (watchdog / polling)"]
        Watcher --> Archive["data/archive/ (Immutable Raw CSV)"]
        Watcher --> Rejected["data/rejected/ (Malformed Files)"]
    end

    subgraph ETL_DQ ["Bounded ETL & Data Quality Engine"]
        Archive --> Processor["SQLiteBatchProcessor (Chunks <=128 rows, Batch <=5000 rows)"]
        Processor --> Scratch["Private File-Backed Scratch (temp_store=FILE)"]
        Scratch --> DQ["Pandera DQ & Outlier Validation (6 Rule Categories)"]
        DQ --> Checkpoint["M4 Durable Checkpoint & Fingerprints"]
    end

    subgraph Storage ["Authoritative Store (SQLite Revision 1)"]
        Checkpoint --> M5Loader["Atomic M5 Relational Merge (12 Business Tables)"]
        M5Loader --> SQLiteDB[("application.sqlite (Authoritative Business & Ops Store)")]
        SQLiteDB --> OperationalTables["6 Operational Tables (Runs, Files, Checkpoints, DQ, AI)"]
        SQLiteDB --> AnalyticalViews["4 Pre-aggregated Analytical Views"]
    end

    subgraph Analytics_Presentation ["Analytics & User Interfaces"]
        SQLiteDB --> KPIService["SQLiteKPIService (20 Deterministic KPIs, Scaled Decimals)"]
        KPIService --> StreamlitApp["Streamlit Dashboard (8 Operational Pages, Render Snapshots)"]
        KPIService --> AIEvidence["M8 Bounded Evidence Assembler"]
        AIEvidence --> GroqProvider["Groq LLM Client (Advisory Only)"]
        GroqProvider --> AIHistory["Saved AI Generation History (in SQLite)"]
    end

    subgraph Recovery_Supervision ["Recovery & Supervision Subsystem"]
        SQLiteDB --> BackupAPI["Streaming Backup API (Dedicated Subdir + Checksum)"]
        BackupAPI --> RestoreAPI["Restore API (New Storage Exclusively)"]
        P0D1["Historical Recovery v1 (historical_v1.py)"] --> VerifiedTree["Preserved Frozen Tree (Python 3.12.3, 81 Pinned Files)"]
        Supervision["Supervised 100K Audit Harness (systemd cgroup / resource limits)"] --> P0D1
    end
```

### Key Architectural Boundaries
1. **Intake Isolation:** Folder intake only (`data/inbox/`). Gmail, email intake, OAuth, and web polling are permanently out of scope.
2. **Storage Separation:** Permanent SQLite storage is distinct from disposable scratch. The application database is outside repository boundaries.
3. **Data Immutability:** Raw CSV files are the immutable audit source of truth. Authoritative relational records can never be modified or overwritten by AI.
4. **Deterministic Calculation:** M6 KPI calculations are purely deterministic. AI never calculates primary metrics; it only interprets curated M6 evidence.
5. **Session-Scoped Advisory AI:** AI outputs are advisory. In-flight outcomes are held in SQLite operational tables; chat transcripts are not persisted.
6. **Recovery Isolation:** Historical recovery runs in an isolated `-I -B` subprocess with environment variables stripped, PostgreSQL/network calls blocked, and source fingerprints validated before and after execution.

---

## 3. Verified Completed Milestones

| Milestone | Scope / Deliverable | Status | Baseline / Commit / Evidence |
|---|---|---|---|
| **M1** | Project Foundation (venv, typed settings, structured logging) | **COMPLETED** | Commit `918891bbbacefab35e5cd5de518989ebdfd796f3` |
| **M2** | Database Schema & Migrations (PostgreSQL relational base) | **COMPLETED** | Commit `a5399abd68e8c46651e19ef2a9a7feaa8163c2ca` |
| **M3** | Folder Ingestion (watchdog, stabilization, raw archive) | **COMPLETED** | Ingestion pipeline verified in M3 |
| **M4** | ETL & Data Quality (Pandera validation, quarantine, checkpoints) | **COMPLETED** | Bounded pipeline verified in M4 |
| **M5** | Database Loading (atomic multi-table loading, idempotency) | **COMPLETED** | Loading engine verified in M5 |
| **M6** | KPI Engine (20 deterministic formulas, trend queries, breakdowns) | **COMPLETED** | Commits `7a93fc3`, `ba9f846`, `9611f38` |
| **M7** | Streamlit Dashboard (8 pages, charts, filters, operational views) | **COMPLETED** | Dashboard verified in M7 |
| **M8** | AI Insights (Groq LLM integration, evidence assembly, saved history) | **COMPLETED** | Commit `85825502db863da492002e0c168100a0dc6ff232` |
| **M9** | End-to-End Automation (orchestrated intake, ETL, KPI, optional AI) | **COMPLETED** | Commit `85825502db863da492002e0c168100a0dc6ff232` |
| **S5-A** | Persistent SQLite Foundation (12 business, 6 ops tables, views, revision 1) | **COMPLETED** | Commit `e063b34ebbd77188e32acf51ad77d1d72f6187e6` |
| **S5-B** | Durable Operational Repositories (ingestion, M4 checkpoints, AI lifecycle) | **COMPLETED** | Commit `763cb3dbe6b0f6c7ce61b255979cc37d143128ec` |
| **S5-C** | Bounded ETL & Loading (SQLiteBatchProcessor, <=128 chunk, temp_store=FILE) | **COMPLETED** | Commit `182660ce385a5b1710773573c81d9cc5bb5374df` |
| **S5-D** | Recovery, Writer Coordination & Backups (OS worker lease, WAL/FULL, backup API) | **COMPLETED** | Commit `6270c2e2ca8d7d75c547f23e3a57cc9cf689292b` |
| **S5-E1** | Persistent SQLite KPI Integration (all 20 KPI contracts, bounded cursor) | **COMPLETED** | Commit `7588b2254645615b9d93e38fbf455084401b2f8b` |
| **S5-E2** | Dashboard SQLite Wiring (render-wide read snapshot, 8 pages routed) | **COMPLETED** | Commit `cbef10e910929942010ebc3f5278cfde8f19984f` |
| **S5-E3** | AI SQLite Wiring (bounded evidence capture, short claim/outcome transactions) | **COMPLETED** | Commit `7fc5726` |
| **S5-F1** | SQLite Application Integration (single SCA_BACKEND switch, watcher routing) | **COMPLETED** | Commit `3964db0740b0ee0cc41df02939ed10ac6d33294c` |
| **S5-F2** | SQLite Default Cutover (SQLite default, initialize/check CLI, no PostgreSQL needed) | **COMPLETED** | Commit `eb9da9d` |
| **S6-O1** | Bounded Scratch Reconstruction Optimization (working-row iterator in spool.py) | **COMPLETED** | Commit `c53344c365ae721e65977dd73ec6b13bbef4a866` |
| **P0-A** | Preflight Inventory and Forensic Capture | **COMPLETED** | Evidence in `/home/susil/sca-p0-b-recovery-20261031` |
| **P0-B** | Verified Tree Recovery Preservation (1.1 GB tar, git-fsck clean, 81 source files) | **COMPLETED** | `/home/susil/sca-p0-b-recovery-20261031/verification.json` |
| **P0-C** | Standalone Restored Database & Archive Verification (11 checks PASS) | **COMPLETED** | `/home/susil/sca-p0-c-20261031-8rgyxc44/report.json` |
| **P0-D1** | Authenticated Historical Verifier (historical_v1.py, SHA-256 profile pinning) | **COMPLETED** | Verified in `tests/sqlite_storage/test_historical_recovery_v1.py` |
| **P0-D2** | Shared Contracts & Decoupling (HistoricalAuditPolicy, boundary enforcement) | **COMPLETED** | Verified in `tests/sqlite_storage/test_historical_selected_v1.py` |
| **P0-D3-1..4** | Mixed-History Recovery & Lifecycle Acceptance (314 regression tests PASS) | **COMPLETED** | Evidence in `audit-policy-evidence/` (314 passed, 0 failed) |
| **100K-Audit** | Supervised Historical 100K Audit Trial 2 (PASS, 431.37s, cgroup peak memory 929 MB, observed swap 0 under launcher limits MemoryMax=2 GiB, MemoryHigh=1.5 GiB, MemorySwapMax=256 MiB) | **COMPLETED** | Evidence in `/home/susil/sca-p0-100k-supervision/20261102-171246-audit-1ee416` |
| **ADVISOR** | Code Improvement Advisor (`CODE_IMPROVEMENT_ADVISOR.md` protocol established) | **COMPLETED** | Verified in `CODE_IMPROVEMENT_ADVISOR.md`; enforced as future milestone closure gate |

---

## 4. Partially Accepted Milestones

| Milestone | Scope / Deliverable | Status | Open Operational Gates / Unfinished Areas |
|---|---|---|---|
| **M10** | Hardening & Interview Demo | **PARTIAL** | Local technical verification and documentation complete. Whole-project operational acceptance remains open until an operator exercises and signs off on the written setup/reset guide. Google Meet rehearsal is deferred and untested. |
| **S6** | Performance Verification & Optimization (100K) | **PARTIAL** | 100K output verification complete (100,000 source, 98,000 accepted, 2,000 exact duplicates, 0 quarantined; 443,644 relational rows; all 20 KPIs checked in 643.93s). However, overall acceptance remains partial because: (1) full 100K processor replay from raw archive remains unverified, and (2) unfinished-boundary crash/recovery under 100K workload remains open. |

---

## 5. Historical pending milestones (2026-11-02 snapshot; superseded by current cutover status above)

| Milestone | Description | Prerequisites | Entry Criteria | Target Exit Artifact |
|---|---|---|---|---|
| **P0-R1** | 100K Historical Backup/Restore Readiness & Isolated Acceptance | Supervised 100K audit Trial 2 PASS | Operator approval for backup/restore run | Verified backup bundle, restore log, zero row/checksum discrepancy |
| **P0-R2** | Recovery Compatibility & Performance Reconciliation | P0-R1 complete | Documented findings from P0-R1 | Approved compatibility report and remediation verification |
| **P0-PG1** | PostgreSQL Removal Review & Dependency Inventory | P0-R1/R2 complete | All recovery gates closed | Exhaustive symbol/import dependency manifest with removal safety plan |
| **P0-PG2** | SQLite-Only Integration & Legacy PostgreSQL Code Removal | P0-PG1 review approved | Explicit user approval for code removal | Clean deletion of psycopg/Alembic legacy paths without breaking SQLite |
| **P0-PG3** | SQLite-Only Packaging, Functional & Security Verification | P0-PG2 complete | SQLite-only branch ready | Full regression suite pass in zero-PostgreSQL environment |
| **P0-CUTOVER** | Production Live Integration & Operational Acceptance | P0-PG3 complete | User approval to touch live checkout | Live project integration, verified backup/rollback, operator sign-off |
| **CHATBOT-M1** | Contracts & Approved Read-Only Analytics Engine | P0-CUTOVER complete | Approved capability registry & schemas | 20-KPI read-only query adapters, typed contracts, parameter validation (COMPLETED; 120 tests PASS) |
| **CHATBOT-M2** | Conversational UI, Intent Interpretation & Session Context | CHATBOT-M1 accepted | Approved interpreter & redaction policies | Streamlit chat UI, intent parser, local entity resolution, session state (COMPLETED) |
| **CHATBOT-M3** | Transporter Comparisons & Recommendations | CHATBOT-M2 accepted | Approved cohort & carrier recommendation rules | Carrier comparison engine, ranking, mixed-shipment handling (COMPLETED; 375 tests PASS; rules updated in PRD §16.3) |
| **CHATBOT-M4** | KPI Diagnosis & Corrective-Action Recommendation Engine | CHATBOT-M3 accepted | Approved action catalog & diagnosis recipes | 20-KPI diagnostic rules, evidence vs hypothesis distinction, action recipes (COMPLETED; 436 tests PASS) |
| **CHATBOT-M5** | History, Rolling Periods, Incremental Behavior & Follow-ups | CHATBOT-M4 accepted | Approved calendar/clock policies | 30-day, 3/6/12-month trailing windows, calendar MoM, multi-turn context (COMPLETED; 473 tests PASS) |
| **CHATBOT-M5H** | Runtime Agent Harness (requirements approved 2026-11-15; PRD 16.2–16.5) | CHATBOT-M5 accepted | Delivered as AGENT-M1..AGENT-M8 (see table above) | Per-agent contracts, LLMGateway, Planner NLU, code validators, feedback loops, carrier rules (PRD §16.2–§16.5) |
| **CHATBOT-M6** | Security, Accuracy, Performance, Integration & Acceptance | AGENT-M8 accepted | Delivered as AGENT-M9 | End-to-end acceptance, penetration/injection defense, latency p95 $\le 5$s |

---

## 6. Historical blockers and limitations (2026-11-02 snapshot)

1. **NO PRODUCTION DEPLOYMENT HAS OCCURRED (NOT DEPLOYED):**
   - The live project directory `/home/susil/Projects/supply_chain_analysis_automation` is strictly protected and remains un-cutover.
   - All recent development and recovery validation occurred in isolated copies (`/home/susil/.codex/visualizations/.../p0-d2-3-development`).
2. **CURRENT MIXED-HISTORY SUPERVISED 100K BACKUP/RESTORE NOT YET VERIFIED:**
   - P0-C preserved a successful 100K backup/restore using the authenticated historical implementation, with all-table logical parity recorded in `/home/susil/sca-p0-c-20261031-8rgyxc44/report.json`.
   - Trial 2 subsequently verified the historical 100K audit. Neither result establishes supervised 100K backup/restore acceptance of the current mixed-history implementation; that remains owned by P0-R1.
3. **POSTGRESQL REMOVAL NOT COMPLETE:**
   - Legacy PostgreSQL code, models, migrations (Alembic `d4f82c9a17b3`), and dependencies (`psycopg`) remain present in the codebase as a rollback safeguard.
4. **CONVERSATIONAL CHATBOT NOT IMPLEMENTED (HISTORICAL SNAPSHOT):**
   - At this 2026-11-02 snapshot, Chatbot M1 through M6 had not started. This statement is superseded: CHATBOT-M1 through CHATBOT-M5 are completed; runtime agent harness AGENT-M1..AGENT-M8 is active.
5. **QUARANTINE DENOMINATOR POLICY DISCREPANCY UNRESOLVED:**
   - The canonical PRD specifies that the quarantine rate denominator subtracts *all* removed duplicates. The implemented batch DQ pipeline subtracts *raw exact* duplicates only. This business policy question remains open pending operator decision.
6. **WINDOWS RUNTIME & CONCURRENCY GATES OPEN:**
   - Full WAL locking, shared-descriptor concurrency, and Windows ACL verification have not been executed on a native Windows host for recent SQLite changes.
7. **SINGLE-USER SCOPE ENFORCED:**
   - Cloud multi-user access, concurrent web clients, and distributed workers are permanently excluded from the system architecture.

---

## 7. Important Decisions and Safety Rules

### 7.1 Authority Hierarchy
1. `B2B_Manufacturing_Supply_Chain_Automation_PRD.md` defines canonical product requirements.
2. `RULES.md` defines engineering policy and standards.
3. `ARCHITECTURE.md` defines system integration and component boundaries.
4. `PROJECT_ROADMAP.md` (this document) defines current milestone status, active scope, and execution sequence.
5. Current source code, tests, and migrations describe implemented reality.
6. `MILESTONES.md` provides historical context only and must never override current specifications.

### 7.2 Strict Agent Safety Rules
- **Mandatory Workflow:** Always follow `INSPECT -> REVIEW -> APPROVAL -> IMPLEMENT -> VERIFY`.
- **Read-Only Inspection:** Never modify code, database, tests, or documentation during inspection turns.
- **Never Overwrite Live Code Without Approval:** Never modify `/home/susil/Projects/supply_chain_analysis_automation` directly without explicit cutover approval.
- **Never Overwrite Historical Facts:** Accurately reflect partial, pending, and completed states. Never label a test run as production deployment.
- **No Secret Leaks:** Never commit or display passwords, API keys, or raw `DATABASE_URL` credentials.
- **No In-Place Database Initialization:** Never run `initialize` on an existing database file.
- **Never Silently Drop Unsafe Data:** Always quarantine invalid rows with traceable error codes and source lineage.
- **AI Boundaries:** AI is strictly read-only and advisory. AI can never execute raw SQL, alter database records, or fabricate metric calculations.

---

## 8. Historical active task (2026-11-02 snapshot)

- **Task Name:** Documentation Consolidation and Authoritative Roadmap Creation.
- **Scope:** Markdown documentation only across the isolated development workspace.
- **Deliverables:**
  1. Create `PROJECT_ROADMAP.md` (this comprehensive document).
  2. Create and integrate the Code Improvement Advisor (`CODE_IMPROVEMENT_ADVISOR.md`).
  3. Synchronize `AGENTS.md`, `MEMORY.md`, `MILESTONES.md`, `README.md`, `AI_ANALYTICS_CHATBOT_PLAN.md`, and `BATCH_OPTIMIZATION_PLAN.md`.
  4. Verify documentation consistency and evidence references.
- **Mode:** Documentation-only implementation and verification. No code changes, no tests, no DB calls.

---

## 9. Historical next-milestone entry criteria (2026-11-02 snapshot)

### Next Milestone: **P0-R1 — 100K Historical Backup/Restore Readiness and Isolated Acceptance**

#### Entry Criteria:
1. Current documentation consolidation and roadmap verification completed and approved.
2. Operator reviews and approves the P0-R1 execution plan.
3. Supervised test environment verified with sufficient disk ($\ge 25$ GiB free) and swap ($\ge 2$ GiB free). **Historical record:** this 2026-11-02 entry criterion was superseded on 2026-11-04 by the operator-approved 15 GiB current cutover admission threshold.
4. Isolated disposable directories prepared; live project remain untouched.

#### Scope of P0-R1:
- Take an isolated 100K database artifact (from P0-C / S6 verification).
- Execute `sqlite_ops.backup.create_backup` in an isolated, monitored subshell.
- Execute `sqlite_ops.backup.restore_backup` into a fresh, newly created target file.
- Perform cryptographic checksum verification, schema validation, foreign key check, and row-count reconciliation across all 12 business tables and 6 operational tables.
- Verify zero corruption, zero lost checkpoints, and zero data leakage.

---

## 10. Conversational Analytics & Runtime Agent Harness (PRD §16.2–§16.5)

CHATBOT-M1 through CHATBOT-M5 are completed. The runtime agent harness (CHATBOT-M5H) wraps the analytical engine and is delivered across AGENT-M1 through AGENT-M8, followed by AGENT-M9 acceptance (former CHATBOT-M6). The orchestration across nodes is implemented with **LangGraph** (new dependency requiring operator approval; PRD §16.2).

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

### Core Chatbot Guardrails Preserved:
1. **Customer-Specific Analytics:** Customer name resolution through exact master mapping; ambiguity produces clarification requests, not assumptions.
2. **Carrier Recommendation Rules (PRD §16.3):** Customer + route + carrier comparisons using cost per kg as primary metric, latest 10 shipments per group with a 6-month stale warning, and top 3 ranking per priority (cost, speed, OTIF). Zero-shipment carriers excluded. Supersedes earlier 30-shipment, 70% coverage floor, and strata standardization defaults.
3. **Split-Shipment Attribution:** Exclusive lines attributed to single carriers; multi-carrier lines isolated and explicitly reported to avoid double-counting service failures.
4. **Complete 20-KPI Diagnostic Coverage:** Structured investigation recipes for all 20 canonical metrics, evaluating both numerators and denominators via code recipes and `action_catalog`.
5. **Evidence vs. Hypotheses Separation:** Factual observations directly linked to committed records with code-generated evidence IDs (`E1`, `E2`, ...); speculative explanations strictly categorized as hypotheses.
6. **Historical Period Comparison:** Trailing 30-day, 3-month, 6-month, and 12-month analysis with calendar-aware comparisons (MoM, QoQ) and Asia/Kolkata business timezone.
7. **Read-Only Operation:** Chat interface connects exclusively to `mode=ro` SQLite snapshots; no DDL or DML is ever permitted from chat.
8. **Multi-Turn Context & Budgets:** Session-isolated conversation state; no raw conversation transcript persistence to disk. Hard caps of 6 LLM calls per turn, 5 plan steps, 8 tool steps. Two independent retry budgets (plan 2, answer 2). Privacy-safe turn audit.

---

## 11. Milestone Evidence Paths

| Milestone / Workload | Type | Retained Filesystem Evidence Path | Key Verification Files |
|---|---|---|---|
| **P0-B Recovery** | Forensic archive | `/home/susil/sca-p0-b-recovery-20261031` | `verification.json`, `project-working-tree.tar`, `git-fsck.txt` |
| **P0-C Restored Database** | SQLite restore audit | `/home/susil/sca-p0-c-20261031-8rgyxc44` | `report.json`, `backup-evidence.json`, `restored-evidence.json` |
| **P0-D3-4 Regression** | Focused test suite | `.../audit-policy-evidence/` | `results.json`, `regression-historical.xml`, `regression-mixed.xml`, `regression-native-kpi.xml` |
| **100K Audit (Trial 1)** | Aborted audit | `/home/susil/sca-p0-100k-supervision/20261102-161852-audit-52ed5a` | `evidence/abort.json` (host swap IO > 32 MiB/s) |
| **100K Audit (Trial 2)** | Completed audit (PASS) | `/home/susil/sca-p0-100k-supervision/20261102-171246-audit-1ee416` | `evidence/audit-result.json`, `evidence/summary.json`, `evidence/worker-result.json` |
| **S6 100K Output** | ETL & loading output | `/home/susil/sca-s6-9rrovxbc` | `report.json`, `summary.json` (443,644 business rows) |
| **S6-O1 Optimization** | Scratch profiling | `/home/susil/sca-s6-profile-ravti2vn` | `report.json`, `cpu.prof`, `cpu-summary.txt`, `samples.jsonl` |
| **CHATBOT-M1** | Read-Only Registry & Contracts | `/home/susil/sca_workspace/evidence/CHATBOT-M1` | `junit.xml`, `CODE_IMPROVEMENT_ADVISOR_REPORT.md` (120 tests PASS) |
| **CHATBOT-M2** | Conversational Interpreter & Privacy | `/home/susil/sca_workspace/evidence/CHATBOT-M2` | `junit.xml`, `CODE_IMPROVEMENT_ADVISOR_REPORT.md` |
| **CHATBOT-M3** | Transporter & Carrier Comparison | `/home/susil/sca_workspace/evidence/CHATBOT-M3` | `final-regression.xml`, `CODE_IMPROVEMENT_ADVISOR_REPORT.md` (375 tests PASS) |
| **CHATBOT-M4** | Diagnostic Engine & Corrective Actions | `/home/susil/sca_workspace/evidence/CHATBOT-M4` | `final-regression.xml`, `stage1-junit.xml`, `stage2-junit.xml`, `CODE_IMPROVEMENT_ADVISOR_REPORT.md` (436 tests PASS) |
| **CHATBOT-M5** | Rolling & Calendar Periods, Freshness | `/home/susil/sca_workspace/evidence/CHATBOT-M5` | `rereview-regression.xml`, `final-regression.xml`, `CODE_IMPROVEMENT_ADVISOR_REREVIEW_REPORT.md` (473 tests PASS) |

---

## 12. Documentation Maintenance Workflow

To prevent drift between actual source code, database state, and documentation:
1. **Zero Guesswork:** If code and documentation disagree, halt and perform read-only inspection. Report discrepancies before writing.
2. **Single Roadmap Authority:** Update `PROJECT_ROADMAP.md` immediately upon completing any milestone.
3. **Preserve Historical Logs:** When adding a new milestone status, never overwrite or rewrite the dates, commits, or findings of prior milestones in `MILESTONES.md` or `BATCH_OPTIMIZATION_PLAN.md`.
4. **Status Consistency Check:** Ensure that milestone statuses (`COMPLETED`, `PARTIAL`, `PENDING`, `BLOCKED`, `DEPLOYED`) are identical across `PROJECT_ROADMAP.md`, `AGENTS.md`, and `MEMORY.md`.
5. **Evidence Cross-Checking:** Every claim of a passing test or audit must cite a concrete machine artifact (JSON report, JUnit XML, or Git commit SHA).

---

## 13. New-Chat Handoff Instructions

When a new coding agent joins the project in a fresh conversation without prior context:
1. **Step 1:** Read `AGENTS.md` to understand the agent operating contract and project rules.
2. **Step 2:** Read `PROJECT_ROADMAP.md` (this file) to identify:
   - Current active milestone and exact next task.
   - Verified completed milestones vs pending milestones.
   - Open blockers and limitations.
3. **Step 3:** Confirm current working directory:
   - Use the isolated development copy for any code/docs work.
   - Do NOT touch `/home/susil/Projects/supply_chain_analysis_automation` unless explicitly instructed for production cutover.
4. **Step 4:** Never run arbitrary test commands or 100K workloads without explicit user authorization and supervision setup.
5. **Step 5:** Follow the strict sequence: `INSPECT -> REVIEW -> APPROVAL -> IMPLEMENT -> VERIFY`.

---

## 14. Project Quality-Review Policy & Code Improvement Advisor

### 14.1 Quality-Review Policy
To ensure that code additions do not degrade system stability, performance, security, or identity integrity, every future coding milestone (starting with P0-R1) must conclude with an evidence-based Quality Review before milestone sign-off.

### 14.2 Code Improvement Advisor (`CODE_IMPROVEMENT_ADVISOR.md`)
- **Status:** **COMPLETED** (implemented in `CODE_IMPROVEMENT_ADVISOR.md`).
- **Enforcement:** Mandatory review at the conclusion of every milestone.
- **Review Core Principles:**
  1. **Read-Only by Default:** The advisor only inspects git diffs, static analysis, and test logs. It makes no automated code modifications.
  2. **Evidence-Based:** Every finding must reference specific line numbers, profiling metrics, or test outputs.
  3. **Security-Focused:** Verifies filesystem permission guards (0700/0600), path traversal defenses, input sanitization, credential non-exposure, and isolation.
  4. **Performance-Aware:** Evaluates workload-specific resource budgets against actual launcher configurations (e.g., supervised 100K cgroup limits: MemoryMax=2 GiB, MemoryHigh=1.5 GiB, MemorySwapMax=256 MiB; zero swap is recorded as an observed result rather than an enforced zero limit). Distinguishes cgroup memory measurements from process RSS. Strictly distinguishes ETL row-chunk limits ($\le 128$ data rows), incremental ingestion batch limits ($\le 5,000$ source rows), historical audit row limits (up to 100,000 rows via `HistoricalAuditPolicy`), and checkpoint-ID batching ($\le 128$ UUIDs). Treats unverified performance targets as proposed sizing guidance rather than established requirements.
  5. **Maintainability-Focused:** Ensures clean type hints, docstrings, modular decoupling, and adherence to established patterns.
  6. **Regression-Conscious:** Validates that legacy contracts, existing fixtures, and test oracles remain undamaged.
  7. **Identity-Preserving:** Re-verifies transformation digests, source hashes, and checkpoint identities to prevent silent drift.
  8. **User Approval Required:** All suggested refactors or fixes must be reviewed and explicitly authorized by the user before implementation.
