# Code Improvement Advisor

## Project Context & Mission

**Project:** B2B Manufacturing Supply Chain Analysis Automation  
**Target Environment:** Local Single-User Deployment (Linux & Windows), 8GB RAM Laptop Budget  
**Authoritative Store:** SQLite Revision 1 (12 business tables, 6 operational tables, 4 analytical views)  
**Purpose:** This document defines the mandatory, structured code review and quality assurance protocol to be executed by coding agents (Codex, Antigravity, or peer agents) and human reviewers at the conclusion of **EVERY FUTURE CODING MILESTONE** prior to milestone sign-off.

> [!IMPORTANT]
> **Advisory Instruction Document Only:**  
> This file is an operational review protocol, **not** an automated daemon or background service.  
> It prescribes a strict read-only review process. The advisor must **NEVER** autonomously modify source code, execute automated refactoring, execute unauthorized commits, alter production databases, call billable APIs, or perform destructive filesystem operations during review.

---

## 1. Mandatory Review Workflow

Every future milestone must pass through the following 10-step gate before milestone completion is approved:

```mermaid
flowchart TD
    Step1["1. Identify Changed Files & Scope"] --> Step2["2. Read Contracts & Requirements"]
    Step2 --> Step3["3. Review Affected Modules & Dependencies"]
    Step3 --> Step4["4. Examine Test & Performance Evidence"]
    Step4 --> Step5["5. Identify Defects & Improvement Opportunities"]
    Step5 --> Step6["6. Produce Prioritized Findings (P0 / P1 / P2)"]
    Step6 --> Step7["7. STOP for User Review & Explicit Approval"]
    Step7 --> Step8["8. Separately Authorized Fix Implementation"]
    Step8 --> Step9["9. Targeted Regression & Invariant Verification"]
    Step9 --> Step10["10. Confirm Milestone Acceptance Gate"]
```

### Detailed Steps:

1. **Identify Scope:** Inspect `git diff` or changed file inventory against the milestone baseline. Define exact boundary of changes.
2. **Read Contracts:** Consult `PROJECT_ROADMAP.md`, `RULES.md`, `ARCHITECTURE.md`, `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`, and active milestone plans.
3. **Scoped Inspection:** Review only affected modules, direct callers, and tightly coupled contracts. Do not perform boundless repo-wide refactorings.
4. **Examine Evidence:** Inspect verification logs, test outputs, peak memory measurements, and execution traces.
5. **Classify Findings:** Distinguish confirmed defects from hypotheses or speculative stylistic preferences.
6. **Generate Report:** Format output strictly according to the [Standard Review Output Template](#5-standard-review-output-template).
7. **STOP for User Approval:** Present findings to the user and halt. Do not write code or apply fixes during this turn.
8. **Approved Implementation Only:** Upon receiving explicit approval, implement only the agreed-upon corrections in a distinct implementation turn.
9. **Verify Regressions:** Run targeted unit, integration, and security checks to ensure zero regressions across baseline test suites.
10. **Milestone Acceptance:** Issue milestone verdict (`PASS`, `PASS WITH FINDINGS`, or `BLOCKED`).

---

## 2. Review Dimensions & Quality Criteria

Reviewers must evaluate all code changes against these eight quality dimensions:

### 2.1 Correctness
- **Logic & Edge Cases:** Verify boundary conditions across distinct limits:
  - *ETL Row-Chunk Limit:* Internal streaming chunk boundary ($\le 128$ data rows per chunk in `SQLiteBatchProcessor` / `spool.py`).
  - *Incremental Ingestion Batch Limit:* Standard source intake batch ceiling ($\le 5,000$ source CSV rows per dropped file in `data/inbox/`).
  - *Historical Audit Row Limits:* Explicit `HistoricalAuditPolicy` bounds for historical verification (default 5,000 rows / 180s, scaling up to 100,000 rows / 1,800s).
  - *Historical Checkpoint-ID Batching Limits:* Keyset recovery sweep pagination ($\le 64$ runs per sweep page) and historical verifier checkpoint-ID slicing ($\le 128$ checkpoint UUIDs per child verifier invocation via `MAX_SELECTED_RUNS = 128`).
- **Data Consistency:** Validate that relational invariants, foreign keys, and unique constraints are preserved across all operations.
- **Transaction Boundaries:** Ensure database writes use atomic transactions (`BEGIN IMMEDIATE` / single commit). Prevent partial state writes on unhandled errors; verify rollback semantics.
- **Recovery Correctness:** Ensure restart and crash recovery can resume or fail-closed cleanly from durable checkpoints without orphaned records or corrupted state.
- **Regression Risks:** Inspect all call sites of modified functions to prevent subtle behavioral drift or signature mismatches.

### 2.2 Code Quality & Modularity
- **Duplication:** Identify copy-paste logic across ETL, loader, or dashboard modules; recommend clean shared utility abstractions where appropriate.
- **Complexity & Abstractions:** Guard against premature generalizations, convoluted inheritance trees, and over-engineered wrapper layers.
- **Dead Code:** Detect unreachable branches, orphaned helper functions, unused variables, and deprecated parameters.
- **Coupling & Cohesion:** Enforce clean separation of concerns:
  - M3 Folder Ingestion does not touch business tables or compute KPIs.
  - M4 ETL/DQ validates and transforms data, outputting checkpoints without writing analytics tables.
  - M5 Loader owns transactional relational loading into the 12 business tables.
  - M6 KPI Engine is strictly deterministic and read-only.
  - M7 Dashboard consumes M6 contracts without re-implementing formulas.
  - M8 AI Insights produces advisory observations from bounded M6 evidence without altering authoritative data.
- **Readability vs. Line Count:** Never refactor solely to reduce line count. Readable, explicit, defensive code is preferred over dense, opaque one-liners.

### 2.3 Security Hardening
- **SQL Injection Prevention:** Enforce parameterized SQLAlchemy Core or SQLite queries. Absolutely ban f-strings or raw string formatting for SQL statements.
- **Untrusted Input Handling:** Ensure raw CSV values pass Pandera validation and bounded length/format checks before downstream consumption.
- **Path Traversal Protection:** Validate all filesystem paths with `pathlib.Path.resolve()`. Enforce strict confinement within configured roots (`data/inbox`, `data/archive`, `data/rejected`). Reject directory traversal (`..`), absolute paths outside roots, symlinks, and reparse points.
- **Credential & Secret Protection:** Prohibit hard-coded passwords, API tokens, or raw `DATABASE_URL` strings in code, tests, documentation, or logs. Enforce secret scrubbing in exception handlers.
- **Safe Deserialization:** Ban `pickle`, `eval()`, and unsafe yaml loaders. Use standard `json` and bounded CSV parsers.
- **Data Exposure & PII:** Mask sensitive customer or supplier identifiers in logs and before passing context to external LLM providers.
- **Filesystem Permissions:** Enforce restricted file and directory permissions (`0o600` for database and backup files, `0o700` for private scratch directories) on Linux hosts.
- **Subprocess Safety:** Disallow `shell=True` in all subprocess calls. Require explicit executable paths, argument arrays, timeout limits, stripped environment variables, and `-I -B` flags for Python isolation.

### 2.4 Performance (Workload-Specific Resource Budgets on 8GB RAM Laptop)
- **Workload-Specific Resource Accounting & Cgroup Limits:** Memory and swap limits must not be enforced as a flat universal constraint across all operations. They must be evaluated against the explicit budget approved for that specific workload type:
  - *Supervised 100K Historical Scale Workloads:* Governed by actual launcher-configured systemd cgroup limits:
    - **MemoryMax:** 2 GiB (`2,147,483,648` bytes)
    - **MemoryHigh:** 1.5 GiB (`1,610,612,736` bytes)
    - **MemorySwapMax:** 256 MiB (`268,435,456` bytes)
    In Trial 2, observed cgroup peak memory was **929 MB** with **0 swap** recorded as an *observed execution result*, not an enforced zero-swap limit (since up to 256 MiB swap is permitted by launcher configuration).
  - *Cgroup Memory Measurements vs. Process RSS:* Reviewers must strictly distinguish cgroup memory metrics from individual process RSS (`VmRSS`). Cgroup metrics measure total memory across the systemd unit hierarchy (including kernel allocations, page cache, socket buffers, and child subprocesses), whereas process RSS reflects the resident working set of a single process.
  - *Standard Incremental Batches (source batch ceiling $\le 5,000$ CSV rows):* Operates as a lightweight streaming pipeline. Proposed memory targets (such as $\le 250\text{ MB}$ RSS) are unverified design estimates, not established contractual ceilings.
  - *Test & Verification Suites:* Evaluated against test runner baselines; do not apply 100K cgroup constraints to unit tests or ad-hoc scripts.
  - *Unverified Performance Targets as Proposed:* All unverified performance goals (e.g., 8-GB laptop response times, proposed S3 memory thresholds, or component RSS targets) must be treated as proposed sizing guidance rather than established contractual requirements until formally baselined and accepted.
  - *Host Invariant:* Ensure workloads do not cause unexpected swap thrashing or out-of-memory (OOM) aborts on 8GB RAM development laptops. Note that configured SQLite cache sizes do not bound total Python process RSS.
- **Row-Level & Checkpoint-ID Limits (Strictly Distinguished):**
  - *1. ETL Row-Chunk Limits:* Streaming internal parser/processor chunk size is strictly $\le 128$ data rows (`SQLiteBatchProcessor` / `spool.py`), preventing entire datasets from being materialized into memory.
  - *2. Incremental Ingestion Batch Limits:* Single-run intake batch ceiling is strictly $\le 5,000$ source CSV rows for standard dropped files in `data/inbox/`.
  - *3. Historical Audit Row Limits:* Governed by `HistoricalAuditPolicy`, defaulting to 5,000 rows / 180s and explicitly scalable up to 100,000 rows / 1,800s for historical recovery verification.
  - *4. Historical Checkpoint-ID Batching Limits:* Slices of at most 128 checkpoint UUIDs (`MAX_SELECTED_RUNS = 128` identifiers, distinct from data rows) when invoking isolated subprocess verification, with recovery sweep keyset pagination capped at 64 runs.
- **SQLite Engine Optimization:**
  - WAL mode enabled (`journal_mode=WAL`).
  - `synchronous=FULL` for durability.
  - Permanent database cache configured as `cache_size=-4096` (~4 MiB per connection); this does not bound total process or cgroup memory.
  - Scratch processing disk-backed (`temp_store=FILE`) to preserve RAM.
  - Autocheckpoint tuned (1,000 pages).
- **Query Efficiency:** Avoid full-table scans. Ensure analytical queries utilize covering indexes on foreign keys, dates, and tenant columns. Verify with `EXPLAIN QUERY PLAN` on heavy joins.
- **Connection Management:** SQLite is single-user; enforce single-writer lease, short read transactions, and connection reuse. Always release or close database snapshots prior to external network calls (e.g., Groq API inference).

### 2.5 Maintainability & Standards
- **Typing:** Enforce full type annotations on all public functions, classes, and method signatures conforming to Python 3.12 standards.
- **Error Handling:** Fail closed on unexpected data states. Use explicit custom exceptions; never use bare `except:` or swallow critical errors silently.
- **Structured Logging:** Emit structured log records with timestamp, run ID, module name, and severity. Do not emit noisy or unformatted `print()` statements in production paths.
- **Configuration Hygiene:** Use `pydantic-settings` with validated environment variables. Ensure sensible fallback defaults for local execution.
- **Minimal Dependencies:** Strict prohibition against adding unauthorized dependencies. Keep dependencies strictly pinned and standard-library-first.

### 2.6 Test Quality & Verification
- **Test Categories:** Require appropriate coverage across unit tests, end-to-end integration tests, and regression suites.
- **Negative & Failure Scenarios:** Test malformed CSVs, missing columns, corrupted headers, non-numeric values, and duplicate submissions.
- **Crash Recovery Testing:** Simulate process crashes mid-batch, power loss, and locked database scenarios. Verify that resumption recovers cleanly without duplicate entries or dangling locks.
- **Security Test Cases:** Maintain explicit tests verifying path traversal rejection, SQL injection immunity, and credential redaction.
- **Boundary Verification:** Test empty files, 1-row files, internal ETL row-chunk boundaries (128 data rows), incremental intake batch ceilings (5,000 source CSV rows), historical audit row limits (up to 100,000 rows / 1,800s via `HistoricalAuditPolicy`), and checkpoint-ID batch boundaries (`MAX_SELECTED_RUNS = 128` checkpoint UUIDs and 64-run sweep pagination).
- **Evidence Verification:** Quantify memory usage, execution elapsed time, and row-count parity in test outputs.

### 2.7 AI / LLM Integration Quality
- **Prompt Injection Defense:** External user text or unvetted CSV text must not be concatenated directly into prompt templates.
- **Deterministic Metric Ownership:** M6 owns all 20 KPI formulas. AI is strictly prohibited from calculating, altering, or substituting primary metrics.
- **Grounded Interpretation:** Groq insights must cite specific, validated evidence IDs from the bounded M6 snapshot ($\le 16$ KiB). LLM outputs must map strictly to the predefined code taxonomy (`m8b-output-v3`).
- **Evidence vs. Hypothesis:** The advisory output must clearly segregate factual metric observations from advisory hypotheses and recommended operational checks.
- **API Resilience:** Groq API calls must implement bounded retry with exponential backoff (e.g., tenacity with max 3 attempts) and strict timeout limits (30s).
- **Cost & Quota Controls:** Limit token budgets per inference. Ensure `AUTOMATIC_AI_GENERATION` defaults to `False`. Provide explicit manual trigger gates.
- **Graceful Degradation:** An API failure, rate limit, or network disconnection must never disrupt data ingestion, database loading, or dashboard operations. AI status must cleanly record `FAILED` without crashing the application.

### 2.8 Data Integrity & Invariants
- **Checkpoint Compatibility:** Support backwards compatibility with historical checkpoints (v1 and v2 formats). Preserve SHA-256 profile pinning for preserved historical recovery wrappers (`historical_v1.py`).
- **Identity Preservation:** Never alter or overwrite historical checkpoint IDs, timestamps, or fingerprints.
- **Authoritative Database Invariants:**
  - Maintain integrity across all **12 Business Tables**:
    1. `customers`
    2. `products`
    3. `suppliers`
    4. `plants`
    5. `warehouses`
    6. `carriers`
    7. `vehicles`
    8. `orders`
    9. `order_lines`
    10. `production_records`
    11. `inventory_fulfillment`
    12. `shipments`
  - Maintain integrity across all **6 Operational Tables**:
    1. `ingestion_files`
    2. `ingestion_runs`
    3. `etl_checkpoints`
    4. `quarantined_records`
    5. `data_quality_events`
    6. `ai_insight_generations`
  - Maintain accuracy across all **4 Analytical Views**:
    1. `vw_production_performance`
    2. `vw_inventory_health`
    3. `vw_delivery_performance`
    4. `vw_freight_cost_analysis`
  - Maintain exact formula definitions for all **20 Deterministic KPIs**:
    - *Service:* OTIF, On-Time Delivery, In-Full
    - *Production:* Production Attainment, Schedule Adherence, Defect Rate, Good Yield, Downtime Total, Downtime Average
    - *Inventory:* Stock-Out Rate, Reorder Breach Count, Reorder Breach
    - *Delivery:* Average Transit Time, Average Turnaround Time, Average Delivery Delay, Damage
    - *Freight:* Total Freight Cost, Average Freight Cost, Freight Cost per KG, Vehicle Utilization
    - Exact keys, units and date bases are defined by `src/supply_chain_analytics/kpi/metadata.py` (`META`, 20 entries) and canonical PRD section 14.
- **Idempotency & Deduplication:** Raw CSV intake must verify SHA-256 file hashes. Duplicate identical files must result in a verified no-op. Conflicting master data or modified historical facts must fail closed.
- **Quarantine Safety:** Unsafe, corrupted, or schema-violating rows must be segregated into `quarantined_records` with detailed error codes, preserving original raw payloads. Never drop data silently.
- **Backup & Restore Validation:** Streaming backup APIs must generate verified checksums in dedicated backup directories. Restorations must only occur into brand-new, clean storage paths and undergo comprehensive schema and row-count reconciliation before activation.

---

## 3. Finding Classification & Prioritization

Every finding identified during the review must be categorized into one of three strict severity tiers:

### Severity Tiers:

- **P0 — Critical Blocker:**  
  *Criteria:* Severe correctness defect, data loss, silent data corruption, database deadlock, transaction failure, security vulnerability (e.g., path traversal, SQL injection, credential leak), recovery failure, or catastrophic performance regression (e.g., exceeding launcher-configured cgroup limits such as MemoryMax=2 GiB / MemoryHigh=1.5 GiB / MemorySwapMax=256 MiB under supervised 100K workloads, severe swap thrashing, or uncontained memory leaks).  
  *Action:* Milestone acceptance is immediately **BLOCKED**. Fix is mandatory before milestone sign-off.

- **P1 — Important Issue:**  
  *Criteria:* Significant functional bug, noticeable performance degradation, improper error handling, missing negative test coverage, high architectural coupling, non-adherence to project standards, or violation of M-phase separation boundaries.  
  *Action:* Milestone acceptance is **PASS WITH FINDINGS** or conditionally blocked depending on operator assessment. Fix should be scheduled prior to production cutover.

- **P2 — Optional Improvement:**  
  *Criteria:* Code cleanup, minor redundancy, typing precision enhancement, non-blocking documentation clarity, or minor readability refactoring with clear demonstrated benefit.  
  *Action:* Milestone may **PASS**. Improvements may be deferred or implemented at developer discretion.

### Required Finding Attributes:
Each reported finding must strictly contain:
1. **File & Line:** Exact path and line number range (e.g., `src/supply_chain_analytics/loading/repository.py:142-158`).
2. **Exact Problem:** Concrete, technical description of the defect or inefficiency.
3. **Evidence / Reproduction:** Command, unit test, or logic trace demonstrating the issue.
4. **Impact:** Real-world consequence on data integrity, security, memory, or runtime.
5. **Proposed Correction:** Minimal, targeted code diff or refactoring approach.
6. **Regression Risk:** Assessment of potential side-effects on adjacent modules.
7. **Required Tests:** Specific test cases needed to validate the correction.

> [!CAUTION]
> **No Hallucinated or Generic Best-Practice Findings:**  
> Do not report abstract textbook advice as verified project vulnerabilities. Every finding must be grounded in actual inspection of codebase lines and tangible runtime behavior.

---

## 4. Refactoring & Code Modification Guardrails

When proposing or implementing approved refactoring, reviewers and agents must adhere to the following non-negotiable boundaries:

### Permitted Recommendations:
- Eliminating duplicate calculation or validation logic.
- Breaking down functions with high cyclomatic complexity ($>10$) into cohesive private helpers.
- Simplifying nested conditional branches and consolidating error handling.
- Removing verified dead code or obsolete compatibility shims.
- Optimizing database queries, indices, and memory buffers.
- Strengthening defensive type assertions and input validations.

### Absolute Refactoring Restrictions:
1. **No Cosmetic Line-Count Reductions:** Never compress a clear, maintainable 400-line module into 200 lines at the expense of readability, logging, error handling, or type safety.
2. **Preserve Public API Contracts:** Function signatures, return dataclasses, and module interfaces in established layers must remain backwards-compatible.
3. **Preserve Database Schemas:** Table names, column names, constraints, and data types must not be modified without an approved migration script.
4. **Preserve Deterministic KPI Logic:** The 20 KPI formulas, date bases, eligibility rules, and ratio-of-sums definitions are frozen. Never alter KPI mathematics during code cleanup.
5. **Preserve Historical Checkpoint Compatibility:** For files protected by identity hashes (e.g., `historical_v1.py`, SHA-pinned recovery profiles), explain exact compatibility consequences before suggesting any edit.
6. **No In-Place Modification of Production DBs:** Never run migrations or schema modifications against live databases during review turns.

---

## 5. Standard Review Output Template

Reviewers must present their findings using this exact markdown structure:

```markdown
# Milestone Review Report: [MILESTONE_NAME]

## A. Milestone Reviewed
- **Milestone ID & Name:** [e.g., P0-R1 — 100K Historical Backup/Restore Readiness]
- **Reviewer:** [Codex / Antigravity / Operator Name]
- **Date & Environment:** [e.g., 2026-11-02, Linux Mint 22.3, Python 3.12.3, SQLite 3.45.1]
- **Baseline Git Commit:** [e.g., eb9da9d]

## B. Files and Evidence Inspected
- `path/to/file1.py` (Lines X-Y) — [Brief description of scope]
- `path/to/file2.py` (Lines A-B) — [Brief description of scope]
- Test Evidence: [e.g., pytest summary, cgroup peak memory logs, checksum records]

## C. Critical P0 Findings
*(If none, state: "None identified.")*
- **[P0-01] Title of Issue**
  - **File & Line:** `path/to/file.py:L123-L135`
  - **Exact Problem:** ...
  - **Evidence / Reproduction:** ...
  - **Impact:** ...
  - **Proposed Correction:** ...
  - **Regression Risk:** ...
  - **Required Tests:** ...

## D. Important P1 Findings
*(If none, state: "None identified.")*
- **[P1-01] Title of Issue**
  - **File & Line:** `path/to/file.py:L45-L50`
  - **Exact Problem:** ...
  - **Impact:** ...
  - **Proposed Correction:** ...

## E. Optional P2 Improvements
*(If none, state: "None identified.")*
- **[P2-01] Title of Improvement**
  - **File & Line:** ...
  - **Observation:** ...
  - **Suggested Enhancement:** ...

## F. Security Assessment
- SQL Injection Defense: [PASS / CONCERN / N/A]
- Path Traversal & Filesystem Hardening: [PASS / CONCERN / N/A]
- Secret & Credential Handling: [PASS / CONCERN / N/A]
- Subprocess & Permissions Safety: [PASS / CONCERN / N/A]

## G. Performance Assessment (Workload-Specific Resource Budget)
- **Workload Scale & Type:** [e.g., Standard Incremental (<=5,000 rows) | Supervised 100K Historical Scale | Unit/Integration Test Suite]
- **Approved Resource Budget / Launcher Limits:** [e.g., Supervised 100K launcher cgroup properties: MemoryMax=2 GiB, MemoryHigh=1.5 GiB, MemorySwapMax=256 MiB | Standard incremental run: proposed <=250 MB target (unverified guidance)]
- **Measured Peak Cgroup Memory vs. Process RSS:** [e.g., Cgroup Peak: 929 MB (vs. 2 GiB MemoryMax / 1.5 GiB MemoryHigh); Process RSS: ~412 MB] — PASS / CONCERN
- **Observed Swap Utilization:** [e.g., 0 MB observed (within launcher-configured 256 MiB MemorySwapMax; recorded as an observed result, not an enforced zero limit)] — PASS / CONCERN
- **Cutover Disk Safety (when applicable):** [Confirm the operator-approved 15 GiB cutover admission threshold; verify actual temporary demand before each sequential bounded operation; confirm verified backup and rollback coverage; preserve the recovery supervisor's 4 GiB runtime allocation ceiling and 5 GiB abort floor; confirm no normal application-startup gate was introduced] — PASS / CONCERN / N/A
- **Row-Level & Checkpoint Limit Enforcement:**
  - *ETL Row Streaming Chunks (<=128 data rows per chunk):* [PASS / CONCERN / N/A]
  - *Incremental Ingestion Batch Ceiling (<=5,000 source CSV rows):* [PASS / CONCERN / N/A]
  - *Historical Audit Row Limits (HistoricalAuditPolicy bounds):* [PASS / CONCERN / N/A]
  - *Historical Checkpoint-ID Batching (<=128 checkpoint UUIDs / 64-run sweep):* [PASS / CONCERN / N/A]
- **Performance Targets Status:** [Note whether targets are verified established requirements vs. proposed sizing guidance]
- **SQLite WAL & Connection Health:** [PASS / CONCERN]

## H. Data and Checkpoint Integrity
- 12 Business Tables Integrity: [CONFIRMED / NOT APPLICABLE]
- 20 KPI Invariant Adherence: [CONFIRMED / NOT APPLICABLE]
- Checkpoint Identity & Recovery Preservation: [CONFIRMED / NOT APPLICABLE]
- Quarantine & Lineage Tracking: [CONFIRMED / NOT APPLICABLE]

## I. Test Coverage and Gaps
- Passing Tests Inspected: [e.g., 314 passed, 0 failed, 9 skipped]
- Missing Boundary / Negative Test Scenarios: [None / Identified Gaps]

## J. Recommended Corrections
- Priority 1: ...
- Priority 2: ...

## K. Expected Benefit and Regression Risk
- **Expected Benefit:** ...
- **Regression Risk Assessment:** [Low / Moderate / High] with justification.

## L. Milestone Verdict
**[ PASS | PASS WITH FINDINGS | BLOCKED ]**
*(Detailed one-paragraph summary of verdict rationale and next steps.)*
```

---

## 6. Execution Safeguards & Explicit Approvals

> [!CAUTION]
> **Review Turn Boundary:**  
> The generation of this review report marks the formal end of the review step.  
> The agent **MUST STOP** immediately after emitting the report and wait for human operator evaluation.  
> No code changes may be written, applied, or committed until the operator explicitly authorizes specific fixes.
