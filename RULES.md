# Engineering Rules

## 1. Authority and Precedence

Use the following order when planning work:

1. The canonical PRD defines approved product requirements.
2. `RULES.md` defines engineering policy.
3. `ARCHITECTURE.md` defines integration and component boundaries.
4. `PROJECT_ROADMAP.md` defines authoritative milestone status, active scope, and execution order.
5. The approved current milestone limits implementation scope.
6. Existing code, tests, and migrations describe implemented reality.
7. `MILESTONES.md` provides historical context only.

If these sources conflict, do not guess. Stop after inspection and report the conflict for a decision.

## 2. Milestone Discipline

Follow this standardized workflow for every milestone:

```text
INSPECT -> PLAN -> OPERATOR APPROVAL -> IMPLEMENT -> VERIFY AND SAVE EVIDENCE -> INDEPENDENT CODE IMPROVEMENT ADVISOR -> FINAL SIGN-OFF
```

### Mandatory Milestone Rules

1. **Pre-Implementation Scope Definition:** Define milestone scope, acceptance criteria, and required tests BEFORE coding. Never write code or alter configuration without an approved plan.
2. **Immediate Evidence Capture:** Every test execution must immediately generate and persist a JUnit XML report (`--junitxml=...`), execution console logs, and a structured summary.
3. **Dedicated Evidence Storage:** Store all test evidence and logs under: `/home/susil/sca_workspace/evidence/<milestone>`.
4. **Evidence-Based Test Accounting:** Derive test totals, pass/fail counts, and durations strictly from actual generated evidence files. Never claim `PASS` from narrative, console memory, or unverified claims alone.
5. **Testing Discipline:** Run relevant regression tests once. Rerun only when code changes or test failures justify additional verification. Avoid repeated redundant test cycles.
6. **Milestone Integrity:** Never repeat completed milestones without identifying and documenting a verified, genuine blocker.
7. **Independent Quality Advisor:** Every completed coding milestone requires a SEPARATE Code Improvement Advisor review using `CODE_IMPROVEMENT_ADVISOR.md`.
8. **Dedicated Advisor Reporting:** The advisor must issue a dedicated review report using the standard template in `CODE_IMPROVEMENT_ADVISOR.md`, evaluating all 8 dimensions with concrete findings and a formal verdict (`PASS`, `PASS WITH FINDINGS`, or `BLOCKED`).
9. **Zero-P0/P1 Closure Gate:** Resolve all P0 and P1 findings prior to milestone sign-off.
10. **Four-Pillar Milestone Completion Gate:** No milestone is COMPLETE without:
    - Verified acceptance criteria matching milestone scope
    - Saved test evidence under `/home/susil/sca_workspace/evidence/<milestone>`
    - Independent advisor PASS (or operator-accepted PASS WITH FINDINGS with zero open P0/P1 issues)
    - Final milestone summary report
11. **Resource Budgeting:** Use lightweight testing appropriate for an 8 GB RAM laptop environment.
12. **Cutover Safety Preservation:** Preserve the operator-approved 15 GiB cutover admission safety policy where applicable (does not gate normal application startup).
13. **Workspace Confinement:** Never create temporary test folders directly under `/home/susil`. Use `/home/susil/sca_workspace/temp/<run-id>` with private permissions (`0700`).
14. **Strict Approval Gate:** Obtain explicit operator approval prior to deletion, backup, deployment, database operations, and major changes.
15. **Prudent Backup Policy:** Avoid unnecessary backups. Take backups only when justified by actual modification risk.

## 3. Approved Technology Stack

| Technology | Purpose | Current status |
| --- | --- | --- |
| Python 3.12 | Application language and orchestration | Installed/current |
| pandas | Tabular parsing and vectorized transformation | Installed/current; used by M4 and M5 |
| NumPy | Vectorized numeric operations | Installed/current; used by M4 and M5 |
| Pandera | Schema and business-rule validation | Installed/current; used by M4 |
| SQLAlchemy | Core metadata and database access | Installed/current |
| psycopg | PostgreSQL driver and M5 COPY/bulk loading | Retained legacy PostgreSQL M5 dependency; removal pending P0 |
| SQLite | Default authoritative single-user business/operational store | Python standard library; explicit initialization |
| PostgreSQL | Retained legacy rollback reference | Still present; separate P0 approval required for removal |
| Alembic | Legacy PostgreSQL migrations | Still present; permanent SQLite uses independent versioned migrations |
| watchdog | Monitored-folder events | Installed/current |
| scikit-learn | Optional advisory anomaly scoring only | Approved for later use; not currently installed |
| Streamlit | Dashboard UI | Installed/current: 1.65.0 (allowed range `>=1.65,<1.66`) |
| Plotly | Interactive dashboard charts | Installed/current: 7.1.0 (allowed range `>=7.1,<7.2`) |
| pydantic-settings | Typed configuration | Installed/current |
| python-dotenv | Local environment loading | Installed/current |
| tenacity | Bounded transient retry | Installed/current |
| pytest | Automated verification | Installed development dependency |
| pytest-cov | Coverage support | Installed development dependency |
| Groq API client or interface | Structured optional AI insights | Installed/current: `groq==1.7.0`; used by M8 |
| LangGraph | Runtime agent harness orchestration engine | Approved for AGENT-M1..AGENT-M9 (PRD §16.2/§16.5); new dependency requiring explicit operator approval at implementation |

Do not modify dependency manifests merely because a technology is approved for a later milestone.

## 4. Dependency Rules

- Do not add dependencies casually.
- Prefer the standard library or an already-approved dependency when it adequately solves the problem.
- A new dependency requires a clear need within the active milestone and explicit review.
- Do not add Gmail, Google mail, OAuth mail, email polling, or Pub/Sub packages.
- Avoid overlapping libraries that solve the same task without a demonstrated reason.

## 5. Python Standards

- Preserve Python 3.12 compatibility.
- Use type hints for public interfaces.
- Keep modules and classes focused; avoid giant scripts, services, and orchestration classes.
- Prefer explicit names and `pathlib` for filesystem paths.
- Document public functions and classes when behavior or constraints are not obvious.
- Prefer deterministic pure functions for business rules where practical.
- Keep side effects at clear I/O and orchestration boundaries.

## 6. Configuration Rules

- Use typed settings for environment-driven configuration.
- Never hard-code secrets or environment-specific credentials.
- Never place passwords or API keys in code, documentation, tests, or logs.
- Make paths configurable where operationally appropriate.
- Defaults must be safe, bounded, and suitable for local Windows development.

## 7. Filesystem Safety

- Operate only inside approved configured roots.
- Resolve and validate paths before reading, moving, or deleting files.
- Block traversal, symbolic-link, and reparse-point escapes.
- Use bounded, Windows-safe filenames.
- Use atomic writes or replace operations where partial artifacts would be unsafe.
- Treat the raw archive as immutable.
- Never blindly overwrite an archive object or a path containing different content.
- Use 15 GiB as the operator-approved free-space admission threshold for explicitly approved P0-CUTOVER work. The former 25 GiB requirement is superseded for current cutover planning; neither threshold is a normal application-startup gate.
- Keep cutover backup, staging, verification, and replacement operations sequential and bounded. Calculate actual temporary disk demand before each operation and stop for operator review when the measured demand cannot fit safely; do not automatically raise the fixed threshold or delete files.
- Before cutover replacement, require verified backup and rollback coverage for every live-work file at risk. Preserve the recovery supervisor's 4 GiB runtime allocation ceiling and 5 GiB free-space abort floor.
- Avoid unnecessary backups. Take backups only when justified by actual modification risk.
- Obtain explicit operator approval prior to taking backups, deleting data, deploying, or altering databases.

### Permanent Coding-Agent Workspace and Temporary Storage Instructions

1. Never create temporary test folders directly under `/home/susil`.
2. Use: `/home/susil/sca_workspace/temp/<run-id>`.
3. Store retained reports and manifests in: `/home/susil/sca_workspace/evidence/<milestone>`.
4. Set pytest --basetemp and relevant temporary environment variables to approved private workspace paths.
5. Keep temporary folders private (0700).
6. Never automatically delete test data. Cleanup requires verification and explicit operator approval.
7. Never move or rename existing recovery or historical evidence directories.

## 8. Database Rules

- SQLite is authoritative for the default single-user application (S5-F2 approval, 2026-10-29). PostgreSQL code remains rollback reference; DATABASE_URL alone must never select it.
- Preserve existing SQLAlchemy Core metadata for retained legacy/shared consumers. Permanent SQLite revision DDL, digests, migration history and catalog checks own SQLite schema validation. P0 must review shared imports before dependency removal; SQLAlchemy is not inherently PostgreSQL-only.
- Change SQLite schemas only through reviewed versioned SQLite migrations and explicit operator actions; never initialize, replace or upgrade on startup. Retained PostgreSQL schemas use Alembic.
- Do not create manual schema drift.
- Use transactions for logical production loads and roll back on failure.
- Never leave a partial production load.
- Fully qualify application schemas where appropriate.
- Keep schema definitions, version history and validation synchronized for the selected backend.

## 9. ETL and Pandas Rules

For M4 and later:

- Do not persist an intermediate CSV-to-JSON conversion.
- Prefer vectorized transformations where practical.
- Handle data types and schemas explicitly.
- Avoid hidden in-place mutation; make transformation boundaries reviewable.
- Retain source-row and run traceability.
- Never load raw data directly into authoritative production tables.
- Accepted, quarantined, and removed duplicate counts must reconcile to the source.

## 10. Data Quality Rules

```text
DETECT
  -> VALIDATE
  -> CORRECT ONLY WHEN SAFE
  -> FLAG
  -> QUARANTINE WHEN UNSAFE
  -> LOAD CLEAN DATA
```

- Never blindly call `dropna()`.
- Never invent critical identifiers.
- Never silently delete statistical outliers.
- Never silently resolve conflicting business keys.
- Exact duplicates may be retained once only, with duplicate evidence and logging.
- Corrections must be deterministic, explainable, and auditable.
- Unsafe rows go to quarantine with reason and source traceability.
- Missing dates or numbers must not be fabricated without an explicit approved rule.
- A statistical anomaly is not automatically an invalid record.

## 11. Bulk Loading Rules

- Never load approximately 100,000 rows through naive row-by-row inserts.
- Current SQLite loading uses bounded staging and merges within one atomic twelve-table load; preserve its reviewed implementation. PostgreSQL COPY is retained legacy behavior, not the default loading requirement.
- Validate counts and required relationships before and after loading.
- Keep production loading transactional.
- Reconcile source, accepted, quarantined, and removed duplicate counts.

## 12. Logging and Error Rules

- Use structured logs with `run_id` where available.
- Use stable, safe reason and error codes.
- Never log secrets or complete credential-bearing connection strings.
- Bound retries and retry only transient technical failures.
- Do not repeatedly retry deterministic validation or business-rule failures.
- Keep user-facing errors concise and safe; retain technical detail only in protected local logs.

## 13. Testing Rules

Every milestone change should include the applicable combination of:

- Unit tests for focused deterministic behavior.
- Integration tests across real component boundaries.
- Regression tests for corrected defects.
- Migration upgrade, downgrade, and drift tests for schema changes.
- Failure and recovery tests for operational paths.
- DQ tests using the issue manifest only as a test oracle.
- Hand-calculated KPI formula tests.
- Mocked AI contract, retry, caching, redaction, and failure tests.

Tests must not rely on long arbitrary sleeps. Use controllable clocks, polling bounds, fakes, or deterministic fixtures.

### Testing Execution and Evidence Standards

- **Single Execution:** Run relevant regression tests once. Rerun only when code changes or test failures justify additional verification; avoid repeated redundant runs.
- **Immediate Evidence Generation:** Every test execution must immediately generate and persist a JUnit XML report (`--junitxml=...`), complete console logs, and a structured summary under `/home/susil/sca_workspace/evidence/<milestone>`.
- **Evidence-Based Accounting:** Derive test totals and pass/fail counts strictly from actual saved evidence files. Never claim `PASS` from narrative alone.
- **Resource Consciousness:** Testing must remain lightweight and budgeted for an 8 GB RAM laptop environment.

## 14. Performance Rules

The primary workload is approximately 100,000 rows, with an approximately 8 GB RAM development-machine target.

- Avoid unnecessary DataFrame and file copies.
- Avoid repeated full CSV reads.
- Bound queues, retries, payloads, and logs.
- Vectorize where practical.
- Use chunking when measurements justify it.
- Measure before speculative optimization.
- Avoid premature or excessive database indexes.

## 15. Windows Compatibility

- Preserve Windows support and PowerShell-compatible commands.
- Prefer `pathlib` and account for Windows path, filename, locking, and replacement behavior.
- Use the project `.venv`.
- Do not assume Bash-only tooling or POSIX filesystem semantics.

## 16. AI Rules

- Complete deterministic ingestion/DQ before advisory analysis. A future Groq intent interpreter may precede an analytical query only to propose a typed request; local validation and deterministic query execution must precede any factual answer.
- Do not send the raw 100,000-row dataset to an LLM by default.
- Send only bounded curated aggregates and necessary context.
- AI may explain, summarize, flag investigation areas, and make clearly advisory recommendations.
- AI cannot clean, delete, rewrite, or otherwise modify authoritative records.
- AI cannot replace deterministic KPI calculation.
- AI failure is nonblocking for ETL, SQLite loading, KPI and dashboard availability.
- Manual M8 generation requires an explicit dashboard action. M9 may trigger the same service automatically only when `AUTOMATIC_AI_GENERATION` is enabled; it defaults to disabled.
- Groq selects only approved observation and uncertainty codes with evidence IDs. Python validates code/evidence compatibility, derives suggested checks, and renders advisory wording; M6 remains authoritative for KPI values and units.
- AI generation uses separate `PENDING`, `SUCCEEDED`, and `FAILED` records. M9 owns guarded ingestion-run transitions from `ANALYTICS_READY` through optional `AI_PENDING` to `COMPLETED`. `COMPLETED` does not imply AI success; recorded known failures remain visible and ambiguous provider outcomes require manual review without automatic replay. AI failure does not invalidate loaded analytics.

### Conversational Analytics & Runtime Agent Harness (PRD §16.2–§16.5)

CHATBOT-M1 through CHATBOT-M5 are completed. The runtime agent harness (CHATBOT-M5H) is partitioned into milestones AGENT-M1 through AGENT-M8, followed by AGENT-M9 acceptance (former CHATBOT-M6). The system is governed by canonical PRD §16.2–§16.5:

- **LLM Gateway & Dispatch:** Every LLM call passes through one shared `LLMGateway`; graph nodes never call the Groq SDK directly. Approved model: `openai/gpt-oss-20b`, JSON schema output, `tool_choice=none`, no native function calling. Live Groq remains disabled (`CHATBOT_LIVE_GROQ_ENABLED=False`); the local interpreter is the offline fallback, and the M2 `GroqIntentInterpreter` is replaced by the Planner. Ordinary tests use a fake gateway with zero socket access.
- **Per-Turn Hard Caps & Budgets:** Maximum 6 LLM calls per turn (Planner 1 + 2 retries, Answer 1 + 2 retries; transport retries count against the cap). Plan maximum 5 steps; maximum 8 tool steps per turn. Exceeding any cap aborts the turn and triggers a safe fallback.
- **Sizing & Payload Limits:** User question max 500 characters. Evidence sent to Answer LLM max 16 KB, top 20 groups per tool; truncation is reported as a `DataLimitation` and stated in the answer. `NO_DATA` is a valid result (not an error) answered as "information not available in data". Raw SQL, exceptions, file paths, and stack traces are never exposed to the LLM or user.
- **Tool Contract & Code Execution:** The Planner emits a plan of `{tool, args}` steps and executes nothing. Code PlanValidator checks allowlisted tool names and schemas. The code Executor executes all steps against read-only SQLite with zero LLM calls between steps. LLM-caused faults feed back structured error codes; system faults yield safe retry-later messages.
- **Carrier Recommendation Rules (PRD §16.3):** Customer + route (origin to destination) + carrier. Rates from other customers or routes are never mixed in. Primary metric is cost per kg (`freight_cost` / total shipped kg). Basis is the latest 10 shipments per group (stale warning if latest shipment > 6 months old; carriers with zero shipments are excluded). Top 3 per priority (cost, speed, OTIF) with evidence IDs. Supersedes the earlier 30-shipment, 70% coverage floor, and strata standardization defaults.
- **NLU Inside Planner (PRD §16.4):** NLU is part of the Planner's `interpretation` output (no separate NLU agent). English only; non-ASCII rejected politely. Catalog-matched customer/carrier names are tokenized before the LLM; real names never reach the model. Pieces are converted to kg by code via `unit_weight_kg`. Closed intent list, 9 code validators, max 1 clarification per turn, max 2 consecutive.
- **Diagnosis, Evidence & Action Catalog (PRD §16.5):** Code recipes perform diagnosis and ranking; LLM only selects recipe and explains result. Corrective actions come strictly from `action_catalog`. Code generates unique evidence IDs (`E1`, `E2`, ...). Claims require valid turn-owned evidence IDs. Causes worded as "supported" only when proven by recipe, otherwise "possible".
- **Answer Generation & Detokenization:** Answer LLM returns JSON `{statement_code, evidence_ids}` only—no free prose, numbers, or names. Python renders English from templates. Code detokenizes customer/carrier names only at the final render step after verification. Real names or unknown tokens in LLM output trigger rejection.
- **Final Verification & Retry Loops:** Code FinalVerifier validates evidence IDs, value equality, token leaks, and error masks before rendering. Plan failures feedback to Planner (retry budget 2); Answer failures feedback to Answer (retry budget 2). Safe fallback returned if budgets exhausted. Privacy-safe audit record written per turn.
- **LangGraph Orchestration:** Graph structure (`Planner -> PlanValidator -> Executor -> EvidenceBuilder -> Answer -> FinalVerifier -> Render`) is implemented in LangGraph (new dependency requiring operator approval). Node logic must not depend on LangGraph internals.

## 17. Git Safety

- Do not run `git reset --hard` without explicit approval.
- Do not run broad `git clean` without explicit approval.
- Do not push or create a remote without explicit approval.
- Do not modify the unrelated parent repository at `E:\python\.git`.
- This project is an independent Git repository.
- Inspect Git status before risky changes and preserve unrelated user work.

## 18. Protected Project Assets

Never modify without explicit approval:

- Synthetic generator business logic.
- Generator seed.
- Sample CSV.
- Issue manifest.
- Quotation generator `scripts/generate_carrier_quotations.py` (business logic) and its seed.
- Sample quotation files in `data/quotes/sample/` and `quotation_issue_manifest.csv`.

The issue manifests (shipment and quotation) are testing oracles only. Never ingest them as business data or load them into analytical tables, KPIs, or dashboards.

## 19. Prohibited Approaches

- Gmail or email ingestion, OAuth mail access, email polling, or Pub/Sub.
- Persisted CSV-to-JSON conversion.
- Blind missing-value deletion.
- Automatic statistical-outlier deletion.
- AI-driven authoritative edits or KPI calculation.
- Naive row-by-row production loading.
- Secrets in Git, documentation, tests, or logs.
- Destructive Git cleanup without approval.
- Next-milestone implementation without a separate approval.
- Speculative abstraction or infrastructure without a current demonstrated need.

## 20. Milestone Completion Gate & Checklist

A milestone is complete only when all four mandatory pillars are fulfilled:
1. Verified acceptance criteria matching active milestone scope.
2. Saved test evidence under `/home/susil/sca_workspace/evidence/<milestone>` (JUnit XML, logs, summary).
3. Independent Code Improvement Advisor review completed with PASS verdict (zero open P0/P1 findings).
4. Final milestone summary report provided to operator.

### Completion Checklist

- [ ] Scope remains strictly inside the approved milestone and file boundary.
- [ ] Relevant unit, integration, and regression tests pass once, with evidence saved immediately.
- [ ] JUnit XML, console logs, and summary saved under `/home/susil/sca_workspace/evidence/<milestone>`.
- [ ] Test totals derived strictly from saved evidence, not narrative alone.
- [ ] Independent Code Improvement Advisor review executed with dedicated report; P0/P1 issues resolved.
- [ ] Migration state is correct, or the change requires no migration.
- [ ] Secrets, paths, logs, and external payloads remain safe.
- [ ] Documentation matches implemented behavior without claiming planned work is complete.
- [ ] Performance impact is measured when material, respecting 8 GB RAM budget.
- [ ] Existing behavior and protected assets remain unchanged unless explicitly approved.
- [ ] Git status contains only intended changes.
- [ ] Next milestone has not been started.
