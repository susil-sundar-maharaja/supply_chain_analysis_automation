# Engineering Rules

## 1. Authority and Precedence

Use the following order when planning work:

1. The canonical PRD defines approved product requirements.
2. `RULES.md` defines engineering policy.
3. `ARCHITECTURE.md` defines integration and component boundaries.
4. The approved current milestone limits implementation scope.
5. Existing code, tests, and migrations describe implemented reality.
6. `MILESTONES.md` provides historical context only.

If these sources conflict, do not guess. Stop after inspection and report the conflict for a decision.

## 2. Milestone Discipline

- Follow `INSPECT -> REVIEW -> PROCEED -> VERIFY`.
- Do not combine inspection and implementation unless explicitly authorized.
- Implement only the approved current milestone.
- Verify after implementation and report the actual result.
- Never start the next milestone automatically.
- Never commit milestone changes without explicit review and approval.

## 3. Approved Technology Stack

| Technology | Purpose | Current status |
| --- | --- | --- |
| Python 3.12 | Application language and orchestration | Installed/current |
| pandas | Tabular parsing and vectorized transformation | Installed/current; used by M4 and M5 |
| NumPy | Vectorized numeric operations | Installed/current; used by M4 and M5 |
| Pandera | Schema and business-rule validation | Installed/current; used by M4 |
| SQLAlchemy | Core metadata and database access | Installed/current |
| psycopg | PostgreSQL driver and M5 COPY/bulk loading | Installed/current; used by M5 |
| SQLite | Default authoritative single-user business/operational store | Python standard library; explicit initialization |
| PostgreSQL | Retained rollback reference | Explicit backend selection only |
| Alembic | Reviewed schema migrations | Installed/current |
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

## 8. Database Rules

- SQLite is authoritative for the default single-user application (S5-F2 approval, 2026-10-29). PostgreSQL code remains rollback reference; DATABASE_URL alone must never select it.
- Use SQLAlchemy Core metadata for application schema definitions.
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
- Prefer PostgreSQL `COPY` or an equivalent measured batch or bulk approach.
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

- Complete deterministic processing before AI interpretation.
- Do not send the raw 100,000-row dataset to an LLM by default.
- Send only bounded curated aggregates and necessary context.
- AI may explain, summarize, flag investigation areas, and make clearly advisory recommendations.
- AI cannot clean, delete, rewrite, or otherwise modify authoritative records.
- AI cannot replace deterministic KPI calculation.
- AI failure is nonblocking for ETL, PostgreSQL, KPI, and dashboard availability.
- Manual M8 generation requires an explicit dashboard action. M9 may trigger the same service automatically only when `AUTOMATIC_AI_GENERATION` is enabled; it defaults to disabled.
- Groq selects only approved observation and uncertainty codes with evidence IDs. Python validates code/evidence compatibility, derives suggested checks, and renders advisory wording; M6 remains authoritative for KPI values and units.
- AI generation uses separate `PENDING`, `SUCCEEDED`, and `FAILED` records. M9 owns guarded ingestion-run transitions from `ANALYTICS_READY` through optional `AI_PENDING` to `COMPLETED`. `COMPLETED` does not imply AI success; recorded known failures remain visible and ambiguous provider outcomes require manual review without automatic replay. AI failure does not invalidate loaded analytics.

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

The issue manifest is a testing oracle only. Never ingest it as business data or load it into analytical tables, KPIs, or dashboards.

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

## 20. Change Completion Checklist

- [ ] Change remains inside the approved milestone and file scope.
- [ ] Relevant unit, integration, regression, and failure tests pass.
- [ ] Migration state is correct, or the change requires no migration.
- [ ] Secrets, paths, logs, and external payloads remain safe.
- [ ] Documentation matches implemented behavior without claiming planned work is complete.
- [ ] Performance impact is measured when material.
- [ ] Existing behavior and protected assets remain unchanged unless approved.
- [ ] Git status contains only intended changes.
- [ ] The next milestone has not been started.
