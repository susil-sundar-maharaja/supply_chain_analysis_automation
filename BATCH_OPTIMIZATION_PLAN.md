# Batch Optimization Master Plan


## Approved SQLite migration — current authority (aligned 2026-10-30)

### Present-state summary — documentation alignment only

Permanent SQLite is the implemented default and authoritative local single-user
store, distinct from disposable scratch. S5-A through S5-F2 are complete; F2
baseline is `eb9da9d`. Legacy S6 has 100K output verification but only partial
acceptance: full 100K processor replay and unfinished-boundary crash/recovery remain
open. S6-O1 is closed at `c53344c365ae721e65977dd73ec6b13bbef4a866`; the later
Linux launcher is locally verified and uncommitted. Detailed dated evidence below
is preserved; earlier stage-local pending statements are historical, not current
instructions to repeat work.

Authoritative current status, verified milestone inventory, and execution order are maintained in [PROJECT_ROADMAP.md](PROJECT_ROADMAP.md).
P0-R1 through P0-PG3 have reported milestone verifications in the isolated
candidate. P0-CUTOVER review is blocked; see PROJECT_ROADMAP.md for the
current gates. Full 100K processor replay and unfinished-boundary crash/recovery
remain open S6 gates. The [chatbot plan](AI_ANALYTICS_CHATBOT_PLAN.md) remains
future scope; chatbot is not implemented. Code Improvement Advisor review is
active (`CODE_IMPROVEMENT_ADVISOR.md`).

Monthly CSV files already add permanent valid new-key history; identical existing
facts are no-ops and changed facts/conflicting masters fail closed. This alignment
changes no chunk sizes, ETL rules, checkpoint identities or DQ behavior. The PRD
quarantine denominator subtracts all removed duplicates; implemented batch DQ
subtracts raw exact duplicates only. That discrepancy remains unresolved.

### Approved migration decision and dated evidence

The user approved SQLite as the permanent primary database for the single-user
application on an 8 GB RAM Linux laptop. This decision supersedes the evaluation
and PostgreSQL-authoritative directions retained below as historical context.
Further PostgreSQL comparisons, S3-B restart/concurrency work, PostgreSQL setup
and troubleshooting are stopped. PostgreSQL code, migrations and databases stay
intact as the rollback baseline; no default cutover is authorized by S5-A alone.

- Verified small-data baseline supplied by the user: zero SQLite/PostgreSQL
  mismatches across 12 business tables, 20 KPIs, DQ and lineage; scoped calculated
  KPI precision policy; 116 prior regression tests; commit
  `896254e92d46eba79048ce022c0a8f111e7fcb70`.
- S3-B1 offline results are separate from that baseline. Its attempted live run
  stopped before suite creation; no live reliability acceptance is claimed.
  Preserve its uncommitted files. No additional S3-B work is authorized.
- Preserve immutable CSV archives, business rules, exact stored decimals/counts,
  source ordering, DQ and lineage. Keep derived KPI comparison precision scoped;
  it is not a blanket storage tolerance or a new production rounding rule.
- S5-F2 now aligns existing setup, configuration, architecture, product and
  engineering documents with SQLite-first operation. Earlier PostgreSQL defaults
  below are retained as historical baseline, superseded by the current contracts.
  No additional planning document was created.

### S5-A — Persistent SQLite foundation

**Scope:** secure, explicit permanent storage; 12 business tables, six operational
tables, four analytical views and independent migration metadata. Reuse reviewed
POC codecs and freeze copied business DDL in immutable SQLite revision 1, changing
only prototype run FKs to permanent ingestion runs. Preserve PostgreSQL history.

**Implementation:** `database/sqlite_schema.py` and `database/sqlite_storage.py`.
Explicit initialize/open/upgrade APIs and operator CLI; application-ID and schema
revision gates; atomic migration with SQL digest/history and catalog-drift checks;
exclusive file creation; no implicit missing-file creation or startup upgrade;
private local roots, owner/ACL/link/sidecar checks and disjoint scratch storage.
Every connection installs validation functions, enables FKs, disables extension
loading, bounds busy waits/cache, uses file-backed temporary storage, DELETE
journaling and synchronous FULL. Operational UTC timestamps use canonical UTC
microsecond text; source wall-clock timestamps retain the POC business contract.

Revision 1 is the first permanent schema. Current-version explicit upgrades are
idempotent; a marked, empty revision-0 initialization failure can be resumed.
Foreign/unversioned data, newer versions, drift and unsupported targets fail
closed. Future schema changes require a new reviewed migration; no downgrade or
conversion of PostgreSQL/prototype files is implemented. Failed initialization
retains its owned artifact for diagnosis, never deletes it automatically.

**Status:** IMPLEMENTED AND OFFLINE VERIFIED. Focused permanent-storage tests:
24 passed, zero failed/skipped. Reused SQLite POC schema/loader/KPI regressions:
23 passed, zero failed/skipped (47 distinct tests total). Real Linux security
checks ran outside the sandbox under private disposable state directories; /tmp
was rejected by the unchanged ancestor-permission guard. Upgrade tests include a
simulated future registered revision on a nonempty database and transactional
rollback on migration failure; only revision 1 ships. Syntax and whitespace
checks passed. Windows was not reverified. The application default, repositories,
worker, dashboard and AI remain unchanged.
S5-A closeout was reverified with 47 passing SQLite tests and committed as
`e063b34ebbd77188e32acf51ad77d1d72f6187e6`. Only its four approved files were
committed. No application routing/default change was included.

### S5-B — Durable operational repositories

**Status:** VERIFIED AND COMMITTED. The 225-test acceptance suite was rerun
successfully before commit `763cb3dbe6b0f6c7ce61b255979cc37d143128ec`; only
the approved seven S5-B files were committed.
New opt-in `sqlite_ops/store.py`, `ingestion.py`, `etl.py` and `ai.py` use the
S5-A secure existing-database API. Short read snapshots and immediate write
transactions cover the six operational tables; no schema or default changes.

- Ingestion: file/run registration, checksum/size/path validation, source identity,
  canonical-content duplicate receipts, immutable run/file identity on retries,
  status updates and reopening. Archive-byte verification and filesystem intake
  remain with the existing ingestion/ETL components, not a second CSV processor.
- M4: native v1/v2 handoff validation; atomic checkpoint, quarantine, ordered DQ,
  reconciliation and terminal rejection persistence; exact canonical fingerprints;
  disk-backed quarantine-ID linkage; snapshot recovery and idempotent retries.
  Canonical evidence sorting is SQLite-backed with file-backed temporary storage.
  The legacy v1 handoff remains full-frame; S5-C bounded production ETL is not
  activated or claimed. Repository tests exercise the existing evaluators only.
- AI: existing typed records and policy helpers; readiness and identity checks,
  unique pending claims, success reuse, manual retry/expiry, filtered-variant
  limit, safe failure classification, token usage and automatic ambiguous-outcome
  protection. No provider calls or KPI/evidence assembly integration is included.
- Verification: 29 SQLite repository integration/regression cases passed. With
  S5-A foundation, reused SQLite POC and offline AI contracts, final run returned
  **225 passed, 0 failed, 0 skipped**. Real private-path guards remained active;
  new repository tests blocked PostgreSQL and network connections. Syntax and
  whitespace checks passed. No PostgreSQL test or 100K run was performed.

S5-C is closed below; S5-D adds opt-in reliability APIs. Application worker routing
and dashboard/AI evidence integration remain pending. Windows and production-scale
memory/performance were not reverified. Nothing was pushed.

### S5-C — Bounded ETL and loading

**Status:** VERIFIED AND COMMITTED as
`182660ce385a5b1710773573c81d9cc5bb5374df`. Only the six approved S5-C
files were included after rerunning acceptance (320 passed, 9 Windows-only skips)
and reviewing the staged diff and whitespace checks.
Implementation: new `sqlite_ops/processing.py` and
`tests/sqlite_storage/test_processing.py`; bounded scratch configuration/reader
changes in `etl/spool.py` and `tests/etl/test_spool.py`; explicit completed-run
verification support in `sqlite_ops/etl.py`; this existing plan.

- `SQLiteBatchProcessor(store, settings).process(run_id)` is an explicit API for
  a registered immutable archive. It reuses `BatchETLPipeline` and S5-B operational
  repositories. Application defaults, the watcher and the PostgreSQL worker are
  unchanged. No PostgreSQL pipeline execution or business-rule rewrite is added.
- Source-row configuration defaults to a 5,000-row ceiling. Actual internal reads
  retain the existing maximum of 128 rows (or a smaller configured batch), with a
  separate 64-KiB logical-record preflight before pandas. This is not a claim that
  the implementation currently materializes 5,000-row frames.
- Whole-run duplicates, conflicts, master mappings, order rollups and IQR remain
  in the existing indexed scratch evaluator. Native event generation/order and
  canonical accepted/DQ bytes are unchanged. Per-chunk sets/dictionaries stay
  chunk-scoped; there is no whole-run accepted-frame concatenation, complete
  source-row set or Python quarantine-ID map on this processing path.
- Scratch now requires `temp_store=FILE`, retaining DELETE journals, the 2-MiB
  cache and disabled mmap. The temporary-storage guard rejects switching to
  unbounded memory mode; existing ownership/ACL/link/sidecar guards remain.
  Canonical checkpoint reads yield one payload at a time rather than potentially
  buffering 256 records of up to 4 MiB each. SQL handles global sorting/indexing.
- M4 commits checkpoint, DQ, quarantine, reconciliation and status through the
  S5-B repository BEFORE M5 starts. M5 checks the durable evidence again inside
  its own immediate transaction, then reuses the POC staging, scalar mapping,
  validation, classification, merge and reconciliation helpers. Its
  prototype-specific `load()` and `prototype_runs` table are not used.
- Permanent M5 temporary staging remains file-backed, with a 2-MiB temp cache
  in addition to S5-A's 4-MiB main-cache setting. All 12 business merges and the
  final ANALYTICS_READY status commit together. Batching bounds materialization,
  not transaction atomicity: there is still one M5 business transaction per run.
- Replay rebuilds bounded M4 evidence from the archive and validates the actual
  completed status explicitly; it never falsifies the persisted state to bypass
  native TRANSFORMING-only recovery. Replay compares staged business values and
  returns without merging or altering completed metadata. Missing/changed facts
  and incompatible inputs fail closed. M5 failure rolls back business rows and
  status while leaving the committed M4 checkpoint/evidence available for retry.
- Cleanup removes only the current invocation's verified owned scratch. Native
  reconstruction errors that already closed a scratch file retain it for later
  verified review rather than performing unsafe cleanup. No stale-directory
  sweep, worker coordination or backup implementation is included.

**Checkpoint compatibility:** editing `spool.py` changes the existing v2 source
fingerprint. Previously persisted incompatible v2 identities must be refused,
not rewritten or automatically reinterpreted. The permanent schema remains at
revision 1, and M5 preserves the native checkpoint rows/IDs/timestamps exactly.
The new bounded processor refuses legacy v1 recovery rather than falling back to
full-frame ETL. A separately reviewed compatibility decision is required for any
older in-flight runs; their existing implementations and archives remain intact.

**Verification:** 22 new processing cases passed, including a 143-row
multi-batch fixture, cross-boundary raw/canonical duplicates, quarantine,
legacy-oracle DQ/hash equivalence across batch sizes, a 61-peer global IQR case,
all 12 tables, cross-run enrichment, missing-fact rejection, strict checkpoint
compatibility, M4-before-M5 visibility, partial-merge/final-status rollback,
same-run no-op replay, byte-bound rejection before M4 and single-payload checkpoint
streaming. Final combined SQLite/storage/POC/offline AI and shared batch/DQ/
checkpoint/Linux-security regression run: **320 passed, 0 failed, 9 skipped**.
All nine skips are Windows ACL integration tests on Linux. PostgreSQL connection
APIs and network access were blocked; no database comparisons or 100K run occurred.
Real private filesystem guards remained enabled for the processing tests.
Syntax, whitespace and final file-scope checks passed. S5-C is committed; its
checkpoint and business rules remain unchanged by S5-D.

**Limits:** configured cache sizes do not bound total Python/SQLite process RSS.
The actual 8-GB-laptop and 100K memory/time/disk targets remain unmeasured. SQLite
can still use bounded sorter buffers before spilling; temp disk capacity and
Windows behavior need their approved later verification. No 100K run, default
cutover or performance acceptance is included in S5-C.

### S5-D — Recovery, writer coordination and backups

**Status:** VERIFIED AND COMMITTED as
`6270c2e2ca8d7d75c547f23e3a57cc9cf689292b`. Closeout acceptance was rerun:
**347 passed, 0 failed, 9 Windows-only skips**. Only the six approved files were
staged, reviewed and committed; no unrelated line-ending changes were included.
Explicit APIs only: `sqlite_ops/reliability.py`, `sqlite_ops/backup.py`, journal and
wait parameters in `sqlite_ops/store.py`/`database/sqlite_storage.py`, and
`tests/sqlite_storage/test_reliability.py`. No schema revision, default routing,
watcher, KPI formula, PostgreSQL or AI-provider behavior changes.

- `SQLiteWorker(store, settings)` validates existing storage/schema and acquires a
  nonblocking OS lock before activating WAL. A private sibling ownership directory
  keeps database directories restricted to native SQLite files. Persistent lock
  metadata binds the database device/inode, process and random ownership token;
  the kernel lock grants ownership, not a PID or lease-clock assumption. Lock files
  are never unlinked. Every leased transaction verifies ownership before opening
  and before commit. Process death releases the OS lock; replaced or tampered
  metadata fails closed. All application writers must use this API when routed in
  a later stage; it cannot prevent arbitrary clients from bypassing the lease.
- Worker connections explicitly require WAL, synchronous FULL, 250-ms busy waits,
  a 1,000-page autocheckpoint, bounded caches, disabled mmap and file-backed temp.
  Ordinary foundation connections still default to DELETE and refuse an unexpected
  WAL file. Scratch remains DELETE. Only SQLITE_BUSY/SQLITE_LOCKED cause retry of
  the complete idempotent operation, at most three attempts with 20-ms pauses.
  There is no unbounded retry or automatic database initialization/upgrade.
- Linux permanent-file security checks now use stat/xattr and directory descriptors
  instead of separately opening SQLite-managed database/WAL/SHM files. Closing an
  unrelated descriptor for a SQLite-locked inode releases the process's POSIX
  record locks; cross-process reader tests exposed this defect. Private ownership,
  mode, ACL, hard-link, path, file-identity and directory-entry checks remain.
- Recovery uses short immediate transactional claims and keyset pages of at most
  64 runs, with an explicit per-sweep limit. It verifies immutable archive bytes,
  native v2 source/settings/mask identities, persisted ordered DQ and checkpoints.
  Incompatible v1/v2 or altered inputs are refused without rewriting evidence.
  M4 durability and atomic all-table M5 loading are reused from S5-C; completed
  replay is read/verify-only and rejects missing facts. Interrupted VALIDATING,
  committed M4 and interrupted/uncommitted M5 can recover without duplicate DQ or
  data. Known incompatible/ambiguous states are reported for manual review.
  AI_PENDING remains unresolved for operator review; no provider call is issued.
  File hashing and external work hold no database write transaction. This API does
  not add an AI orchestration path or run a provider inside a transaction.
- `create_backup(worker, root)` uses SQLite's backup API on an open WAL database,
  copying 128 pages per step with a deadline (30 seconds by default; maximum 120).
  Private UUID bundles contain `database/snapshot.sqlite` in standalone DELETE
  mode and an atomically published, fsynced small checksum manifest. Schema,
  migration history, catalog, integrity and FKs are verified. Every archive and v2
  checkpoint is audited; completed business loads are verified through bounded
  replay and TEMP staging against an actual mode=ro database URI. No live database
  is backed up by ordinary file copying. Caught exceptions remove the owned
  incomplete bundle; hard kills can leave incomplete bundles for operator review.
- `restore_backup(bundle, new_store, settings)` verifies checksum, current schema,
  archive/checkpoint evidence and business consistency BEFORE creating a target.
  It exclusively creates a new file under a worker lock in an empty private root,
  performs backup-API restore and repeats integrity/recovery verification. Existing
  databases are never overwritten; restoration cannot share an active database
  directory. Restored storage is standalone DELETE until explicitly opened by the
  worker. Raw archived CSVs are external immutable inputs: retain/back up that
  archive root separately; the bundle verifies but does not embed those files.
- Owned scratch is discarded only through S5-C's verified cleanup. Stale or already
  closed artifacts from killed/failed processes remain for verified review, not an
  unsafe sweep. Caught restore exceptions remove the owned partial target and
  sidecars; hard kills can retain them. Existing targets are never replaced or
  accepted automatically. Persistent worker lock files are not deleted.

**Verification:** combined SQLite/storage/POC/offline AI and shared batch/DQ/
checkpoint/Linux-security regressions returned **345 passed, 0 failed, 9 skipped**
(all skips are Windows ACL integration on Linux). After final backup/ownership
guard additions, the complete SQLite storage suite returned **102 passed,
0 failed, 0 skipped**, including **27 reliability cases**. Syntax, whitespace and
file-scope checks passed; the Git index is empty. Tests use disposable SQLite
files only, real Linux private-path guards, no PostgreSQL connections or external
requests. Fresh
subprocesses synchronize at M4/M5 boundaries; process termination tests check
recovery and preservation of checkpoint/DQ IDs and timestamps. Other cases cover
WAL/FULL settings, writer contention, ownership fencing, reader snapshot isolation,
completed replay, AI ambiguity, backup while open, verified restore and rejection
of damaged schema/data/checkpoints/archives, missing checkpoints even with empty
DQ evidence, inherited-lock release and unsafe paths. A successfully committed M5
is replayed from a fresh process with no state changes, and a live child worker
blocks a competing parent worker. All 19 unrelated line-ending-only changes, the
pre-existing S3-B files and requirements.txt remain intact; nothing was pushed.

**Limits:** Windows lock/ACL behavior and actual power-loss durability are not
verified on this Linux host. FULL/WAL durability still depends on OS/storage fsync
and locking guarantees; network/shared storage is not supported by this design.
WAL autocheckpoint is a trigger, not a hard size cap: long readers can pin WAL
frames. Backup copying is bounded by a deadline; full archive/recovery auditing is
streamed and memory-bounded but scales with retained history. No total-RSS, 100K,
long-history or laptop performance claim is made. Application default cutover and
worker wiring remain for later approval. S5-E1 follows below; S5-E2/E3, S5-F
and S6 remain pending.

### S5-E1 — Persistent SQLite KPI integration

**Status:** VERIFIED AND COMMITTED as
`7588b2254645615b9d93e38fbf455084401b2f8b`. Implementation: `sqlite_ops/kpi.py`,
`tests/sqlite_storage/test_kpi.py`, test-package marker
`tests/sqlite_storage/__init__.py`, and this existing plan.

- `SQLiteKPIService(store)` explicitly receives a permanent S5-A/S5-D store and
  its journal policy; it does not open a prototype or read an environment URL.
  Every call uses the validated permanent-storage API in read-only mode. Missing,
  foreign, drifted and incompatible storage is refused, never initialized here.
  Application defaults and existing PostgreSQL KPI code remain unchanged.
- Reuse S2's validated measures, scaled-integer Decimal codecs, aggregates,
  metadata, filter/dimension allowlists, null/eligibility rules, previous-period
  arithmetic and result builders. All 20 M6 KPIResult contracts, domain bundles,
  breakdowns and weekly/monthly trend points remain compatible with existing
  consumers. No KPI formula, rounding/quantization or business-rule change is
  introduced; the existing test-only scoped precision policy remains separate.
- Each complete bundle, including the executive bundle's four views and both
  current/previous periods, uses ONE SQLite read transaction. Each business-
  filtered view is traversed once, accumulating all relevant measures and both
  periods in the same pass. Query rows arrive in bounded 512-row cursor pages;
  no full DataFrame or source-row cache is built. Tests interleave a real committed
  WAL writer between view reads and verify a coherent old bundle, then new values
  on the next call. Reopen and idempotent replay preserve KPI and DQ evidence.
- Breakdowns stream sorted SQLite rows with one active aggregate; sorting uses
  file-backed temp storage and a 2-MiB temp cache alongside the storage API's
  4-MiB main cache. Result tuples are limited to 1,000 groups by default, with an
  explicitly configurable maximum of 5,000. Exceedance raises KPIContractError;
  it never silently truncates analytics. Null dimension groups and deterministic
  ordering are preserved. Narrow filters or choose an explicit higher bound.
- Focused cases independently check all 20 hand-calculated values, exact
  numerators/denominators and counts; filters, dimensions, split carriers and
  shipment/line grains; inclusive dates and equal-length preceding periods;
  weekly/year and monthly boundaries; missing dates/values, zero denominators,
  large exact decimals, safe empty data, streaming, output caps, late-query
  failure cleanup, schema checks, persistence, and real processor replay. A pure
  evidence-assembly compatibility test does not wire an AI provider or factory.
- Completion investigation reproduced **61 setup errors** from the user's plain
  pytest command. All shared one cause: default pytest temporary ancestry under
  world-writable /tmp correctly failed the existing storage guard. The local KPI
  fixture now uses verified private 0700 temporary directories below the same
  configurable trusted parent as the existing Linux security tests (home by
  default). The guard is preserved, unsafe parents are rejected, and only owned
  fixture directories are cleaned up. A regression verifies that rejection and
  cleanup. No production storage/security code was changed to make tests pass.
- Broader collection then exposed a second common cause: the new test_kpi.py
  collided with the POC test_kpi.py under pytest's default import mode. A package
  marker namespaces permanent-storage tests without renaming the user's test
  file, changing global pytest configuration or altering other test modules.

**Verification:** focused plain-command run after the fixture correction:
**62 passed, 0 failed, 0 skipped**. Full errors/results are retained in owner-only
local diagnostic logs. Final broader SQLite/storage/KPI/precision/offline consumer
and batch/security regressions: **467 passed, 0 failed, 9 skipped** (Windows-only
ACL integration on Linux). PostgreSQL/network APIs were blocked. An intermediate
security-test failure was caused by the diagnostic runner's umask 077 masking a
deliberately unsafe 0755 fixture to 0700; the final complete run used a controlled
child-only umask 022. No legacy security test or production guard was changed.
Syntax/whitespace checks passed; unrelated file identities and the empty Git index
were verified. Closeout recheck: **62 passed, 0 failed, 0 skipped** using the
project venv outside the filesystem sandbox for the private-home fixture. The
sandbox run could not access that fixture; no security guard was relaxed.

**Limits:** this is opt-in KPI integration, not dashboard/AI wiring or a default
cutover. Separate API calls still create separate snapshots; shared AI evidence
capture across calls belongs to S5-E3. Headline scans retain the existing complete
business-filtered history traversal to preserve date-unscoped counts; no 100K,
long-history latency, memory peak or 8-GB-laptop performance claim is made.
Existing Decimal calculation behavior and explicit analytical-view integer-
overflow rejection remain; no blanket comparison tolerance is added.

### S5-E2 — Dashboard SQLite wiring

**Status:** VERIFIED AND COMMITTED as
`cbef10e910929942010ebc3f5278cfde8f19984f` on 2026-10-29. The user explicitly
authorized the scoped six-file closeout commit after inspection; no push.
Files: `dashboard/sqlite_backend.py`, `dashboard/queries.py`,
`dashboard/app.py`, `dashboard/pages/ai_insights.py`,
`tests/sqlite_storage/test_dashboard.py`, and this existing plan.

- Explicit opt-in: set `SCA_DASHBOARD_BACKEND=sqlite` and supply absolute
  `SCA_DASHBOARD_SQLITE_PATH`, `SCA_DASHBOARD_SQLITE_ROOT`, and
  `SCA_DASHBOARD_SQLITE_SCRATCH_ROOT`. Optional
  `SCA_DASHBOARD_SQLITE_JOURNAL_MODE` defaults to `DELETE`; select `WAL` for a
  database already managed by the S5-D worker. The supplied journal policy must
  match existing storage. Existing security, ownership, schema-version, catalog
  and identity checks apply. Missing/incompatible storage fails closed with safe
  UI errors; the dashboard never initializes, upgrades or changes journal mode.
  Unset backend still selects PostgreSQL; invalid selection fails closed.
- One secure read transaction covers the complete Streamlit render, including
  sidebar freshness/options and page KPIs, comparisons, trends, breakdowns, DQ and
  history. KPI calls borrow that connection through the reviewed permanent KPI
  service without modifying any formula. Context variables isolate sessions;
  stop/rerun/error always closes the snapshot. Individual query calls outside a
  render own a short snapshot. A committed WAL writer cannot mix generations
  within a rendered page; the next rerun sees the newly committed state.
- SQLite queries bypass PostgreSQL TTL caches before cache lookup. SQLite query
  results are not retained between renders, so every interaction/Refresh reopens
  and validates storage and reads newly committed data, including operational-only
  changes. No mtime/status heuristic, shared connection cache, cross-backend cache
  entry or full-dataset Python cache is used. This conservative policy trades
  repeat reads for correctness; no latency or 100K/RAM performance claim is made.
- All eight navigation entries and existing business charts, domain-safe filters,
  20 KPI/result contracts, weekly/monthly trends and previous-period comparisons
  remain. SQLite operational queries use bound parameters, explicit safe field
  allowlists, SQL aggregates and bounded outputs: 1,000 dimension options, 100
  history/rule/reason rows and at most 500 recent DQ events. UUID and UTC timestamp
  results retain the presentation contract; raw payloads, paths and free-text
  failure details are omitted. KPI fact scans retain bounded cursor pages and
  existing breakdown limits. PostgreSQL implementation is preserved.
- At S5-E2 closeout, AI Insights stayed in navigation with an explicit SQLite
  placeholder. S5-E3 below replaces that placeholder with persistent generation
  and history; this was outside the committed S5-E2 implementation.
- Focused verification: **89 passed, 0 failed, 0 skipped**. Includes real
  Streamlit navigation through all eight pages, filter Apply/Reset, empty and
  missing-storage UI, a real processor followed by a rerun of the same session,
  persistence/reopen, safe DQ/history contracts, output caps, injection-safe
  filtering, all 20 KPIs, comparisons, both trend intervals and WAL interleaving.
  Two initial new-test mistakes were corrected (custom cards use subheaders;
  registration while a WAL worker is active must use its WAL-configured store).
  No product/security behavior was changed to satisfy those tests.
- One executed broader regression: **411 passed, 0 failed, 9 skipped** in
  273.93 seconds. Selection: permanent SQLite storage/repositories/processing/
  reliability/KPI/dashboard, POC loader/KPI/precision, offline dashboard and KPI
  contracts, batch checkpoint/pipeline/DQ, scratch and Linux security. The nine
  skips are Windows ACL integration on Linux. PostgreSQL and socket connection
  APIs were explicitly blocked throughout. A temporary external runner initially
  stopped at collection with eight import errors because its script directory
  replaced the project import path; correcting only that runner's import path
  allowed the complete regression above. No repository import/security policy
  was changed. Private disposable home directories and child-only umask 022
  preserve the existing real filesystem-security checks.
- Syntax and scoped whitespace checks passed. The closeout staged and verified
  exactly the six approved S5-E2 files before committing; the Git index is empty.
  Unrelated edits, unfinished S3-B files and requirements.txt
  remain outside this stage. No PostgreSQL tests/connections, provider requests,
  100K run, default cutover or push occurred. S5-E3 was subsequently authorized
  in the 2026-10-29 task; S5-E2 has no remaining implementation blocker.
  Windows execution and long-history/RAM/latency measurements remain unverified.

### S5-E3 — AI SQLite wiring

**Status:** VERIFIED / COMMITTED as `7fc5726` on 2026-10-29.
Closeout authorized on 2026-10-29.
Reviewed the eight approved files and reran focused SQLite AI/dashboard and offline
generation tests: **177 passed, 0 failed, 0 skipped**. The initial sandbox-only
attempt had 35 fixture setup errors (read-only home mount) and 142 passes; the
private-fixture offline runner passed outside that mount restriction. No guards
were weakened. Prior broader verification remains 576 passed / 9 Windows skips.
Only the eight approved files are included in the closeout commit; no push.

**Files:** `sqlite_ops/ai_service.py`, `ai/service.py`,
`dashboard/ai_adapter.py`, `dashboard/app.py`, `dashboard/pages/ai_insights.py`,
`tests/sqlite_storage/test_ai.py`, `tests/sqlite_storage/test_dashboard.py`,
and this existing plan. No schema, dependency, prompt, provider or KPI formula
changes. The existing `sqlite_ops/ai.py` lifecycle repository is reused intact.

- `SQLiteAIInsightService` uses the existing M8 generation flow through two
  storage hooks. Provider configuration/retries, Groq model, prompt/schema
  versions, strict response revalidation, safe diagnostics, token usage and
  result contracts remain unchanged. SQLite is still explicitly selected through
  the existing dashboard backend/path/journal configuration; application defaults
  and automatic generation defaults remain unchanged.
- `build_sqlite_evidence` reads latest-ready-run eligibility, bounded run-scoped
  DQ counts, all 20 KPI facts, compatible filter scopes, trends and breakdowns
  under one secure SQLite read transaction. KPI services borrow the same read
  connection. The shared M8 assembler preserves evidence shape, bounds and hashes.
  A WAL interleaving test verifies that a committed writer cannot mix old DQ
  evidence with newer KPI facts; the next capture sees the new state.
- Short immediate repository transactions persist claims and outcomes. Identity,
  unique pending request index, successful reuse, five filtered variants, leases,
  manual retry numbering and automatic ambiguous-outcome protection retain their
  existing contracts. Expired attempts retain safe failure/audit evidence; late
  results cannot overwrite a replacement. Concurrent claims create one attempt.
- Evidence reads and claim writes close before provider inference. The AI page
  deliberately uses short reads instead of a render-wide dashboard read lock,
  allowing DELETE-mode claims/outcomes to commit. Other pages keep the S5-E2
  render snapshot. The existing AI page now displays SQLite generation results,
  persisted evidence and recent successful/failed/pending history. Saved history
  reads do not require a Groq key.
- Focused verification: **187 passed, 0 failed, 0 skipped** (new SQLite AI tests,
  dashboard AI adapter/page tests and existing offline provider/generation tests).
  Mocked SDK calls exercise success, authentication/rate-limit/invalid-output/
  adapter failures, duplicate reuse, pending and filter-limit outcomes, lease
  replacement and stale results, persistence/reopen, failure retry, rollback
  after claim insert and before outcome commit, and actual Streamlit generation
  and saved-history rendering. Another writer succeeds inside the mocked Groq
  request even with DELETE journaling, demonstrating released write/read locks.
- Initial new tests used an invented DQ reason rejected by the existing evidence
  allowlist, attempted a trigger rejected by schema-drift checks, and expected a
  history dataframe where the page renders text. Only tests were corrected: use
  an approved DQ reason, inject failure at the transaction boundary and assert
  actual text history. No production guard or provider contract was relaxed.
- One broader SQLite regression completed: **576 passed, 0 failed, 9 skipped**
  in 346.51 seconds. Selection: all permanent SQLite storage/repository/processing/
  reliability/KPI/dashboard/AI tests; POC loader/KPI/precision; offline dashboard
  and KPI contracts; batch checkpoint/pipeline/DQ, scratch and Linux security;
  existing offline AI foundation and provider/generation contracts. All nine
  skips are Windows ACL integration on Linux. No broader repeat was needed.
  Syntax compilation and scoped whitespace checks passed. The Git index remains
  empty; unrelated line-ending edits, S3-B files and requirements.txt are preserved.
- No remaining S5-E3 implementation blocker was found. Ready for separately
  authorized S5-F small-data acceptance and default-cutover work; S5-F has not
  started. Windows execution, live provider operation and production-scale
  resource measurements are unverified; the existing quarantine-denominator
  business-policy gate remains outside this implementation.
- PostgreSQL and socket connections are blocked by an external test runner.
  Fixtures use private disposable home directories and child-only umask 022 to
  exercise existing ownership/ancestor-permission checks without weakening them.
  At the original E3 verification, no real Groq request, API credit use,
  PostgreSQL test, 100K processing, S5-F implementation, default cutover, commit
  or push occurred. The subsequent scoped E3 commit is recorded above.

### S5-F1 — SQLite application integration

**Status:** CLOSED / VERIFIED; commit authorized on 2026-10-29.
Closeout reran the complete application acceptance: **12 passed, 0 failed,
0 skipped** (38.69 s), with PostgreSQL/network access blocked and mocked AI.
The commit contains exactly the eleven F1 files below; unrelated work is preserved.
Defaults are unchanged in this F1 commit; F2 is separately authorized.
**Commit:** `3964db0740b0ee0cc41df02939ed10ac6d33294c` (exactly eleven files).

**Files:** `config/settings.py`, `dashboard/sqlite_backend.py`,
`ingestion/folder_watcher.py`, `ingestion/service.py`,
`sqlite_ops/configuration.py`, `sqlite_ops/intake.py`,
`sqlite_ops/orchestration.py`, `sqlite_ops/processing.py`,
`sqlite_ops/reliability.py`, `tests/sqlite_storage/test_application.py`, and this
existing plan. Unrelated line-ending edits, S3-B files and requirements.txt stay
preserved. No schema, dependency, production KPI formula or provider changes.

- One explicit `SCA_BACKEND=sqlite` setting routes both the normal watcher CLI
  and all eight Streamlit pages to the same permanent SQLite configuration.
  PostgreSQL remains the application default; there is no fallback or dual write.
  Existing explicit `SCA_DASHBOARD_*` configuration remains compatible when the
  application backend is not explicitly selected. Settings read environment or
  the existing `.env` file. No PostgreSQL engine is constructed on SQLite startup.
- Intake uses the existing M3 stabilization, checksum, archive and duplicate
  registration flow. A SQLite-only adapter creates new private archive folders
  and files using existing security guards; unsafe existing ACLs fail closed.
  The application loader now resolves the real intake `archive/` prefix through
  the same M4 resolver as recovery, preserving stored lineage and source hashes.
- The real folder watcher uses its existing bounded notification queues and
  startup scans. The SQLite automation adapter reuses M9 sweeps and AI completion
  policy, with the S5-D kernel lease replacing PostgreSQL advisory locking. Intake
  and processing transactions share that lease. Shared descriptor ownership
  checks are serialized so simultaneous intake/automation reads cannot disturb
  each other's file offsets. WAL/FULL durability and bounded busy policy remain.
- The unchanged bounded M4 processor and atomic twelve-table M5 loader retain
  the 5,000-row source ceiling and 128-row internal maximum, global DQ, quarantine,
  duplicate checks, checkpoint fingerprints, lineage and idempotent replay.
  KPI readiness calls the existing SQLite M6 service; optional automatic AI uses
  the existing M8 service and persisted lifecycle. Ambiguous AI outcomes retain
  analytics and require review without automatic provider replay.
- New small-fixture acceptance covers real polling arrival/startup scan, CSV to
  all twelve business and six operational tables, all twenty KPI result entries,
  every actual Streamlit page, mocked manual insight generation/history, content
  duplicates, rejected files/batches, quarantines, fresh database reopen, recovery
  at registration/validation/M4/M5 boundaries, exact replay without new evidence,
  competing worker refusal, online backup and restore/replay into new storage.
  Initial acceptance: **11 passed, 0 failed, 0 skipped**. Final focused
  integration/component run: **129 passed, 0 failed, 0 skipped** (155.70 s);
  separate shared dotenv/path validation: **1 passed, 0 failed, 0 skipped**.
  One broader offline regression: **626 passed, 0 failed, 9 skipped** in
  387.40 s. Selection: all permanent SQLite tests, POC loader/KPI/precision,
  dashboard/KPI contracts, bounded ETL/checkpoint/DQ/scratch/Linux security,
  offline AI foundation/generation and mocked shared M9 orchestration contracts.
  All nine skips are Windows ACL integration on Linux. Existing formula/filter/
  chart/DQ/security tests provide complementary regression coverage; no 100K
  processing is included. PostgreSQL and socket connections were forbidden by
  the external runner; Groq inference was mocked. Real private-root/ACL guards
  ran outside the sandbox's read-only home mount, without weakening them.

- Initial integration failures exposed the real intake-prefix mismatch and a
  concurrent shared-descriptor ownership-check race. Both were corrected within
  F1; recovery and complete application tests passed afterward. Test-only errors
  (selecting Run History before pressing the AI button and a missing pre-replay
  snapshot variable) were corrected without relaxing application contracts.

**Historical F1 local startup (opt-in at F1; superseded by F2 below):** Use an absolute private
local state parent outside the repository. Configure these variables identically
for the watcher and dashboard (environment or `.env`):

```text
SCA_BACKEND=sqlite
SCA_SQLITE_PATH=<private-state>/database/application.sqlite
SCA_SQLITE_ROOT=<private-state>/database
SCA_SQLITE_SCRATCH_ROOT=<private-state>/scratch
ETL_SCRATCH_FOLDER=<private-state>/scratch
SCA_SQLITE_JOURNAL_MODE=WAL
AUTOMATIC_AI_GENERATION=false
```

Choose private, separate inbox/archive/rejected directories using the existing
`INPUT_FOLDER`, `ARCHIVE_FOLDER`, and `REJECTED_FOLDER` settings. Existing insecure
roots are rejected, never silently repaired. Initialize once with the project
venv Python and the existing operator CLI:

```text
python -m supply_chain_analytics.database.sqlite_storage initialize <absolute-db-path> --root <absolute-database-root> --scratch-root <absolute-scratch-root>
python -m supply_chain_analytics.ingestion.folder_watcher
python -m streamlit run src/supply_chain_analytics/dashboard/app.py
```

Initialization exclusively creates storage. Start the watcher before opening the
WAL dashboard; the worker validates schema and activates WAL under its lease.
Ordinary application startup never initializes or replaces a missing/foreign/
drifted database. The dashboard can reopen a validated WAL database after worker
shutdown. The unchanged S5-D backup/restore APIs preserve separate private backup
storage, raw-archive/checkpoint audit and restore exclusively into new storage.
A Groq key is optional for analytics and saved history; acceptance tests mock the
provider and forbid PostgreSQL and network connections.

- At original F1 implementation closeout, syntax and whitespace checks passed;
  the index was empty and defaults remained PostgreSQL. The subsequent authorized
  closeout reran acceptance and committed exactly the eleven files as `3964db0`.
  No push was made. F2 below subsequently changes the default.
- F1 has no remaining implementation blocker. Windows execution, live-provider
  operation, 100K resource acceptance and the separate quarantine-denominator
  business-policy decision remain open.

### S5-F2 — SQLite default cutover

**Status:** COMPLETED / OFFLINE VERIFIED; CLOSEOUT COMMIT AUTHORIZED on 2026-10-29.
The subsequent autonomous closeout authorizes committing only these 18 files; do not push.
Focused closeout rerun: **8 passed, 0 failed, 0 skipped** in **4.60 s**,
with PostgreSQL/network connections blocked and private disposable storage.
See Git history for the S5-F2 closeout commit.

**Files (18):** `.env.example`, `AGENTS.md`, `ARCHITECTURE.md`,
`B2B_Manufacturing_Supply_Chain_Automation_PRD.md`, `README.md`, `RULES.md`,
`BATCH_OPTIMIZATION_PLAN.md`, `config/settings.py`, `dashboard/components.py`,
`dashboard/sqlite_backend.py`, `database/sqlite_storage.py`,
`ingestion/folder_watcher.py`, `sqlite_ops/configuration.py`,
`sqlite_ops/reliability.py`, `tests/dashboard/conftest.py`,
`tests/sqlite_storage/test_application.py`, `tests/sqlite_storage/test_dashboard.py`,
and `tests/sqlite_storage/test_default_cutover.py`. Source paths are relative to
`src/supply_chain_analytics/`; test paths and repository documents are explicit.
Pre-existing Linux line-ending edits, S3-B files and requirements.txt are preserved.

- `Settings` selects SQLite by default, with a stable home-directory database and
  separate scratch root. No URL, server, port, database account/password or service
  startup is needed. Both watcher and dashboard use SQLite without opt-in.
  A stale `DATABASE_URL` in environment or dotenv cannot select PostgreSQL; an old
  `SCA_DASHBOARD_BACKEND=postgresql` cannot override the application selection.
  Explicit `SCA_BACKEND=postgresql` retains legacy code for a reviewed rollback.
  Old explicit SQLite dashboard path overrides remain supported for compatibility.
- `python -m supply_chain_analytics.sqlite_ops.configuration initialize` uses the
  shared settings, creates only new private storage, installs the existing schema
  exclusively, binds its worker lease and activates WAL. Repeating initialization
  refuses the existing destination without changing its bytes. `check` validates
  the configured existing database. Neither normal application startup nor check
  initializes, replaces or upgrades storage. The lower-level explicit schema CLI
  remains available for reviewed maintenance.
- Watcher CLI and dashboard report safe actionable guidance for missing, damaged,
  foreign and incompatible databases. Guidance contains no driver detail or
  credentials. Missing data is never silently replaced; restore requires new
  storage. Existing ACL/path, worker ownership, WAL/FULL, backup and restore guards
  remain active. Initialization enables dashboard startup before a watcher runs.
- Full small-data acceptance repeats CSV arrival/startup scan → bounded ETL/DQ →
  twelve business tables → twenty KPIs → all eight Streamlit pages → mocked Groq
  generation/history, with no backend opt-in and stale PostgreSQL settings present.
  Existing acceptance additionally covers restart/recovery, duplicate processing,
  dashboard filters/refresh, exact replay, competing workers and backup/restore.
  Source batch maximum 5,000 and internal maximum 128 remain unchanged, as do all
  DQ/quarantine rules, KPI formulas and response contracts. PostgreSQL code and
  dependencies remain intact; no production data or protected fixture was changed.
- Focused verification: **109 passed, 0 failed, 0 skipped** in **62.35 s**.
  Command: project `.venv` Python with the external offline runner selecting
  `tests/sqlite_storage/test_default_cutover.py`, `test_application.py`,
  `test_dashboard.py` and `tests/dashboard`. The runner blocks socket and psycopg
  connections and uses disposable storage under a verified private local parent.
  Real security checks were not weakened. All AI inference was mocked.
- One attempted broader collection stopped before test execution because the
  untouched legacy `tests/test_folder_watcher.py` unconditionally imports
  `WindowsApiObserver` on Linux (`ctypes.WinDLL` unavailable). That Windows-only
  module is excluded from the Linux regression; actual polling watcher acceptance
  remains included. The corrected broader regression selection adds permanent
  SQLite, POC loader/KPI/precision, dashboard/KPI, bounded ETL/checkpoint/DQ/scratch/
  Linux security, offline AI foundation/generation, mocked orchestration, settings
  and ingestion-service contracts. No PostgreSQL integration suite is selected.
- Final broader offline regression: **668 passed, 0 failed, 9 skipped** in
  **385.86 s**. All nine skips are Windows ACL integration on Linux. Selection:
  `tests/sqlite_storage`, POC `test_kpi.py`, `test_loader.py`,
  `test_kpi_precision.py`, `tests/dashboard`, `tests/kpi`, ETL
  `test_batch_checkpoint.py`, `test_batch_pipeline.py`, `test_batch_quality.py`,
  `test_spool.py`, `test_spool_linux_security.py`, and top-level
  `test_ai_foundation.py`, `test_ai_generation.py`, `test_orchestration.py`,
  `test_settings.py`, `test_ingestion_service.py`. The project `.venv` executed
  `/tmp/sca_e3_tests.py` with this selection; its autouse guards forbid socket/
  psycopg connections and its disposable private-home root retains real security
  checks. The excluded Windows-only legacy watcher module is a platform coverage
  limit, not a failure of the actual application/polling watcher acceptance.
- Dependency check: **no broken requirements found**. No dependencies were changed.
  AST parsing passed for all eleven changed/new Python files; whitespace checks
  passed with CRLF accounted for. Unrelated files were checked byte-for-byte
  against the initial snapshot. At the original F2 verification, F1 contained exactly eleven files, the Git
  index was empty, F2 remained uncommitted, and nothing was pushed.
  Subsequent F2 closeout review and focused verification authorized its commit.
- S6 100K verification is structurally ready for separate authorization after this
  cutover; it was not run. There is no remaining S5-F2 implementation blocker. Windows execution, live Groq, production-scale resource
  measurements, cloud hosting and the separate quarantine-denominator policy
  decision remain open. No current small-data cutover blocker has been found.

### S6 — Performance verification and optimization (100K OUTPUT VERIFIED; CLOSEOUT PARTIAL)

2026-10-29: the user authorized S6 execution, corrected-oracle closeout and a
small disposable performance profile. S5-F2 baseline: `eb9da9d`. No push,
PostgreSQL, paid API calls or production optimization is authorized here.

- The original 100K run completed application processing: **100,000 source,
  98,000 accepted, 2,000 exact duplicates, zero quarantined; 443,644 relational
  rows across all 12 business tables**. Independent source-derived key sets,
  lineage, checkpoint reconciliation, 9,341 DQ events, persisted DQ fingerprint,
  SQLite integrity/FKs and all 20 saved KPI outputs passed retained-state checks.
  KPI output consistency uses the previously verified formula contracts; it is
  not an independent recalculation of every formula on 100K.
- Initial harness failure was an oracle defect, not a production DQ failure.
  Shuffling placed 973 manifest-marked duplicate copies first and 1,027 later.
  The corrected oracle compares complete raw CSV values in source order and
  requires removal evidence exactly once for every later occurrence. All 2,000
  manifest duplicate groups and 2,000 missing-value rows have evidence; 1,367 of
  2,000 planted outliers were flagged, preserving the existing coverage policy.
- Verification already completed: **685 passed, 9 Windows-only skips** in
  341.39 seconds; 17 adversarial oracle cases passed again at closeout (0.40 s).
  No repeat full suite or 100K processing was needed. The 15-row harness smoke
  passed load, all pages, separate-process replay and duplicate intake (6.90 s).
- Production elapsed **643.93 s** (10 min 43.93 s): start-to-durable-M4-checkpoint
  **479.98 s (74.5%)**; checkpoint-to-completion **163.95 s (25.5%)**. These
  boundaries include persistence and readiness overhead, not isolated pure ETL
  and SQL-loading timings. Sampled CPU reached 612.05 s over 647.84 s (~94.5%
  of one core), RSS **183.5 MiB**, private memory **129.3 MiB**, process swap zero,
  combined test disk **728.3 MiB**. Category peaks: scratch 290.8 MiB, temporary
  263.4 MiB, WAL/SHM 112.3 MiB (not necessarily simultaneous).
- Sampling interval was 250 ms; short peaks can be missed and supervisor costs
  are excluded. Sampled private memory meets the provisional 0.75-GiB target;
  the failed harness did not save the original kernel RSS high-water or final
  worker phase report. Do not relabel its original failed summary as PASS.
- Retained original artifacts: `/home/susil/sca-s6-9rrovxbc`; corrected read-only
  verification: `/tmp/sca-s6-retained-check-kbtuw2md/report.json`; regression log:
  `/tmp/sca_s6_offline_regression.log`; correction analysis:
  `/tmp/sca_s6_oracle_fix_report.md`. Original files were unchanged by checks.
  Completed-state restart/dispatch and duplicate intake passed on a private copy:
  `/home/susil/sca-s6-resume-copy-amjh7gvl/summary.json`.
- **Outstanding:** full 100K processor replay reconstructs the whole archive and
  remains unverified; unfinished-boundary 100K crash/recovery is also unverified.
  Small replay/recovery and completed-state reopen do not close those gates.
  Windows execution, cloud/multi-user persistence and the quarantine-denominator
  policy remain separate open gates. S6 as a whole is **not fully accepted**.
- Harness: `tests/sqlite_storage/run_s6_100k.py`, default read-only preflight;
  explicit execution creates private isolated storage and blocks sockets,
  PostgreSQL and Groq. Internal chunks remain <=128, source ceiling <=5,000;
  global DQ and sorting use bounded disk-backed SQLite. Original sample and
  manifest hashes remain respectively
  `d8193fa7d133358e5e2d55bac591961bdf64f5e5521760607a1bed5c49a2fc1d` and
  `78ac7f7cb9fd6cf8f56993547c6c5e045962520b96e754f610c11c5967829f4d`.
  **Do not rerun 100K under this closeout authorization.**

#### S6 small-workload performance investigation — 2026-10-29

One disposable profile was executed, with production algorithms unchanged and
network/PostgreSQL/Groq blocked. Input was the first 2,000 frozen-source records
plus 40 exact copies: **2,040 source, 1,999 accepted, 41 duplicates, zero
quarantined**, exercising all six observed DQ rule categories and all M4/M5
stages. There were 16 internal chunks. Database integrity passed; both original
fixture hashes remained unchanged. No 100K rerun or full-suite rerun occurred.

Evidence: `/home/susil/sca-s6-profile-ravti2vn/report.json`, `cpu.prof`,
`cpu-summary.txt`, `samples.jsonl`, `sampled-peaks.json`; disposable driver:
`/tmp/sca_s6_profile.py`. The driver uses the project .venv, real private-path
security, cProfile, wall/process clocks, /proc I/O and 250-ms resource sampling.
Setup/intake are outside the profiled processing region; profiling adds overhead.

- Processing **24.346 s wall / 23.677 s CPU** (~97.3% of one core); M4 prepare
  including checkpoint persistence **18.225 s**, M5 **6.055 s**. Kernel lifetime
  RSS high-water **181.1 MiB**; sampled RSS 178.5 MiB, private 165.1 MiB, disk
  11.36 MiB, swap zero. Memory includes imported runtime and profiler state.
- Scratch reconstruction: `iter_chunks` **6.258 s**, `work_chunk` **3.462 s**
  (128 calls), together **9.720 s / 39.9%**. Repeated conversion reconstructs
  raw and typed 69-column frames and invalid masks, then reconstructs working
  values again. DQ passes and all accepted-row traversals pay these costs.
- Accepted fingerprints execute **three times**, at build, M4 persistence and
  M5 input verification: **5.881 s / 24.2%**, including scratch traversal and
  serialization. Hashlib update itself is only **0.008 s** across the profile;
  repeated reconstruction/scalar conversion is the cost, not cryptographic SHA.
- Global DQ **9.849 s** includes local rules 2.949 s, peer staging 1.944 s,
  canonical duplicates 1.893 s, raw duplicates 1.470 s and IQR flagging 1.317 s.
  Quantiles themselves total **0.003 s** (48 calls); business conflicts and
  master mapping total 0.211 s. These stage totals include scratch reads.
- Coercion **1.625 s**, schema validation **0.574 s**, CSV reading **0.141 s**,
  byte/record safety scan **0.194 s**, scratch append **1.444 s**.
- M5 staging **3.840 s** includes **2.441 s** in per-table row conversion
  (24,180 generator advances, twelve traversals per accepted chunk). M5 SQL
  dedup/validation 0.028 s, classification 0.006 s and merges 0.103 s.
- Security tree verification **2.975 s**, including mount verification 1.803 s;
  these overlap scratch stages. Preserve all guard boundaries and fail-closed
  behavior. Commit calls **0.567 s** (119 calls); SQLite execute self time
  **0.302 s**. `executemany` cumulative time includes lazy Python conversion;
  its 4.239 s must not be interpreted as pure SQLite execution time.
- Profiled /proc I/O deltas: logical read 64.22 MiB, logical write 44.74 MiB,
  physical read zero (warm cache), write_bytes 35.86 MiB, cancelled writes
  5.55 MiB. CPU is close to wall time; neither blocked disk I/O nor transaction
  synchronization dominates this sample. This does not prove cold-disk behavior.

Ranked recommendations, **not implemented**:

1. **Best first change / largest observed opportunity (subsequently implemented
   in S6-O1 below):** add purpose-specific,
   bounded scratch iterators so working/accepted passes do not rebuild unused
   raw/typed/mask frames. Keep <=128 rows, exact dtypes/order/nulls and all current
   ownership/ACL/mount/identity checks. The 39.9% reconstruction share is an
   overlapping opportunity ceiling, not a predicted achievable speedup. Risk:
   moderate; verify dtype, event-order, source-row and fingerprint equivalence.
2. **Next, substantial CPU opportunity:** optimize accepted canonical serialization
   and M5 mapping with bounded column/tuple access, precomputed destination
   positions and codecs, avoiding repeated full-frame iteration. Fingerprint
   traversals occupy 24.2% and M5 row conversion 10.0%, overlapping item 1.
   Preserve all three independent verification boundaries, exact canonical bytes,
   Decimal/date/null contracts and first-source-row precedence. Risk: moderate to
   high because byte compatibility and persisted transformation identity matter.
3. **Later, smaller current evidence:** batch peer/duplicate scratch operations
   after eliminating reconstruction overhead, preserving collision comparisons,
   source precedence and transaction safety. Peer staging 1.944 s and duplicate
   stages 3.363 s include reconstruction; net SQL-only savings are unproven.
   Risk: moderate to high for global DQ and evidence ordering.

Do not prioritize quantile arithmetic, CSV-parser replacement or weaker durability
from these results. Do not cache away security verification or omit independent
checkpoint checks. The small frozen-source prefix has fewer IQR peers and smaller
indexes than 100K, uses warm caches, and was profiled once; percentages locate
real costs in this workload but are not a 100K speedup prediction. Full 100K replay
and crash recovery remain open. Any production optimization needs separate approval.

#### S6-O1 — Bounded scratch reconstruction optimization (2026-10-29)

**Authorization:** The user explicitly approved autonomous inspection,
implementation, focused offline verification and one fresh 2,040-row benchmark.
This supersedes the earlier optimization prohibition only for S6-O1. No 100K
rerun, PostgreSQL/provider calls or next optimization is authorized. The user
authorized the five-file S6-O1 closeout commit on 2026-10-29; no push.
Only this existing plan is updated; MEMORY.md and unrelated work are preserved.

**Historical-run safety:** Independently verified the retained driver explicitly
selects disposable test paths and disables network/PostgreSQL/Groq. Its archived
CSV exactly equals the first 2,000 frozen synthetic source records plus their
first 40 copies. Its only run is `2b2d5543-5252-4033-8735-0b78f7648a99`, still
`ANALYTICS_READY`. Configured/default production storage is absent; other retained
S6 databases contain only completed/duplicate runs or no runs. Same-user process,
open-handle and OS-lock inspection found no active worker or external dependency.
The inspection's own read-only SQLite handle was identified and closed. All ten
historical files were SHA-256 checked before/after: unchanged. No historical run
was recovered, deleted, reset, rewritten or replayed.

**Implementation:** `etl/spool.py` shares the original bounded source-identity and
mask-layout traversal between the full reconstruction API and a new working-row
iterator. Working passes avoid unused raw/typed/mask frames. Validated canonical
column selection limits peer staging and utilization reads to their needed fields.
`etl/batch_quality.py` uses these readers for canonical duplicate, peer,
utilization and accepted-row passes. Original dtype conversion, source ordering,
duplicate precedence, DQ rules, file/ownership/ACL/mount/sidecar/identity guards,
transactions and all three accepted-fingerprint verification boundaries remain.
Application internal chunks remain at most 128 rows; source ceiling stays 5,000.

**Compatibility:** The existing source-hash manifest automatically creates a new
v2 transformation identity (logic hash `e8463249e85cfa5a53722d3d18418e5976e9216a69d754fb069da6c13366d5d3`).
Old logic hash `48af27af5d98df911b31dbb7e5187cb788448b6f25406a673c3c89b3371cfb86`
continues to fail closed with `TRANSFORMATION_CHANGED` before archive rebuilding.
Historical evidence is intentionally retained despite incompatibility; no automatic
compatibility exception or checkpoint migration was added.

**Verification:** New tests in `test_batch_quality.py` and `test_batch_pipeline.py`
cover exact dtype/value/null/index equivalence, output/DQ differential behavior,
128-row materialization bounds over multiple pages, release of prior frames,
selective SQL reads, per-page security rechecks, missing work/source/layout
rejection, new identity and pre-rebuild old-checkpoint rejection. Focused offline
ETL/checkpoint/scratch/Linux-security regressions: **79 passed, 9 Windows-only
skips**. The initial SQLite-processing test setup correctly rejected default
`/tmp` ancestry; those tests were rerun using a fresh private home pytest root.
**22 SQLite-processing tests passed** in 39.71 s on the private root. Combined
focused result: **101 passed, 9 Windows-only skips**, with network/PostgreSQL/
Groq blocked. Logs: `/tmp/s6o1-offline-regression.log` and
`/tmp/s6o1-sqlite-regression.log`. The initial setup error was environmental and
required no source or security-policy change.

**Fresh benchmark:** Same frozen 2,000+40 input and retained-driver instrumentation,
real security, cProfile, processing-only wall/CPU clocks and 250-ms sampling;
setup/intake remain outside timing. New disposable storage:
`/home/susil/sca-s6-o1-profile-dg4w890b`. Driver: `/tmp/sca_s6_o1_profile.py`.
An initial `/tmp` location failed the existing ancestor-permission security check
before intake/database initialization; the successful run used private home storage
without weakening checks. There was exactly one completed benchmark.

| Measure | Before | After | Difference |
| --- | ---: | ---: | ---: |
| Processing wall time | 24.346 s | 21.522 s | -2.824 s / -11.6% |
| Processing CPU time | 23.677 s | 20.886 s | -2.791 s / -11.8% |
| M4 prepare + persistence | 18.225 s | 16.157 s | -2.068 s |
| M5 load | 6.055 s | 5.286 s | -0.769 s |
| Sampled RSS | 178.5 MiB | 181.5 MiB | +3.0 MiB / +1.7% |
| Sampled private memory | 165.1 MiB | 167.8 MiB | +2.6 MiB / +1.6% |
| Kernel lifetime RSS high-water | 181.1 MiB | 179.9 MiB | -1.2 MiB |
| Process swap | 0 | 0 | unchanged |

Both runs have 2,040 source / 1,999 accepted / 41 removed duplicates / zero
quarantines and identical six-rule DQ totals. Accepted and DQ checkpoint hashes
are exactly equal. All twelve business tables match in every stored value and
source lineage, normalizing only the distinct run UUID. Integrity passes and the
protected sample/manifest hashes are unchanged. Comparison evidence:
`/tmp/s6o1-equivalence.json`; benchmark reports/profiles/samples remain in the new
root. A single profiled warm-cache comparison is not a statistical performance
claim or 100K prediction. Sampled RAM did **not** improve; brief peaks can be missed.

**Closeout:** Reviewed the five-file diff and retained acceptance logs, equivalence
report and profiled benchmark report on 2026-10-29. Confirmed the current logic
identity matches the recorded optimized hash. Existing evidence totals 101 passing
tests and nine Windows-only skips after the documented private-root rerun. No
benchmark or historical-database replay was repeated. S6-O1 is CLOSED; see Git
history for the scoped closeout commit.

**Remaining gates:** No S6-O1 implementation blocker found. Full 100K replay and
unfinished-boundary crash recovery, Windows execution, cloud/multi-user operation
and the separate quarantine-denominator policy remain open. S6 overall remains
partially accepted; no new 100K execution or broader closeout is implied.

#### Linux desktop launcher — 2026-10-29 (uncommitted)

The user authorized autonomous implementation and focused verification after the
five-file S6-O1 closeout commit `c53344c365ae721e65977dd73ec6b13bbef4a866`.
Launcher changes are deliberately uncommitted; nothing was pushed. S6 100K replay
and crash-recovery acceptance is still open; no new benchmark was run.

- Added `dashboard/desktop.py`, `scripts/launch_dashboard.py` and focused
  `tests/dashboard/test_desktop.py`; extended the existing dashboard sidebar and
  README. No dependency, schema, KPI formula or ETL business-rule change.
- Installed and validated per-user XFCE menu/Desktop entries using the project
  venv; Desktop trusted metadata is set. No boot/login service or autostart entry.
  One inherited kernel lock serializes concurrent clicks. A private Unix socket
  controls a loopback-only Streamlit process and independent existing watcher.
  A separately started SQLite worker is reused, never stopped by this launcher.
- Readiness depends on Streamlit health, not CSV completion. Recorded statuses
  and available row counts refresh every five seconds; no estimated percentage.
  Closing a tab preserves processing. Stop/Restart signal managed processes and
  allow current processing to finish without timed force-kills. The repository
  `.gitkeep` marker is excluded by the desktop intake wrapper and preserved.
- SQLite/WAL is forced; automatic AI is disabled in launcher sessions. Existing
  secure open/schema/lease guards remain. Normal startup never initializes,
  repairs or replaces storage. A missing database prompts for an explicit new
  first-time initialization with Cancel as default; existing files are refused.
- The configured default database remains absent and was never initialized or
  opened during smoke verification. First-time operator confirmation in the
  native dialog remains necessary. Restore/correct the path instead if prior
  data is expected. No terminal commands are required for normal daily use.
- One-time local permissions setup secured existing inbox/archive/rejected
  directories to 0700 and `.env` to 0600, and removed group/other write permission
  from `/home/susil/Projects`, the project root and its `data` directory. This was
  necessary for unchanged ancestor-security guards; contents were preserved.
  Prior modes were recorded locally in `/tmp/sca-launcher-original-permissions.json`.
  Application startup does not perform permission repairs.
- Private lifecycle logging is limited to three 256-KiB files; worker logs retain
  existing redaction and four 5-MB files. Child console streams are discarded.
  Stopped managed sessions leave no watcher, Streamlit or supervisor running.

**Verification:** final project-venv command selected
`tests/dashboard/test_desktop.py tests/dashboard/test_app.py
 tests/sqlite_storage/test_dashboard.py`: **54 passed, 0 failed, 0 skipped** in
17.69 seconds. Tests cover secure locks, simultaneous/repeated clicks, missing and
incompatible storage preservation, explicit first-time choice, startup failure,
real independent watcher/Streamlit startup, actual empty-database page rendering,
status/count display and Stop control, marker preservation, graceful stop/restart,
external lease reuse, private logs, all existing eight-page dashboard/filter/refresh
regressions, and desktop-file validation. Real processes/storage use a new private
disposable home fixture and loopback only; no existing application data, PostgreSQL
connection, paid AI call or 100K input was used. Fixtures were removed after the
processes stopped. Syntax checks passed. Original unrelated tracked/untracked file
contents were hash-checked and preserved; the Git index remains empty.

### Rollback and stage gates

**2026-10-30 scope clarification:** the following closeout authorizations describe
their recorded stages, not current permission to commit, profile, run 100K, resume
PostgreSQL work or implement features. Current authorization is documentation only.
PostgreSQL retention remains in force until separately approved P0 disposition
supersedes it; no removal or data-transfer operation has occurred. The current
sequence and legacy S6 open gates are summarized above.

Preserve the recorded commit, PostgreSQL assets, unrelated line-ending changes,
`requirements.txt` and uncommitted S3-B files. Use a separate permanent SQLite file
and no dual writes. After SQLite accepts new data, rollback needs an explicit
archive/replay or transfer plan; changing a backend setting alone loses visibility
of those new records. The unresolved quarantine-denominator policy remains open;
do not change production validation rules as part of foundation work.

Advance one approved stage at a time. S5-A through S5-F1 are closed and
committed. The subsequent 2026-10-29 closeout authorizes the verified S5-F2 commit.
The current closeout authorizes committing only verified S6 harness/oracle tests
and this plan, then profiling one small disposable sample. No PostgreSQL, real
Groq, further 100K execution, production optimization, next milestone or push is
authorized. Unrelated files and unfinished S3-B work remain preserved.

## Historical plans below — superseded where they conflict with the decision above

Historical O/S pending labels below record their original planning dates. They do not override the completed permanent migration or the partial S6 status above, and they authorize no renewed comparisons, cutover or benchmarks.

## Scope and decision boundary

- Project: `E:\python\supply_chain_analysis_automation`
- Reviewed design baseline: `e87888a2d865f93bfdcc78b48282508f72f751af`
- O1 architecture inspection: **DESIGN REVIEWED AND APPROVED**. The planning-document commit is explicitly authorized. This approval does not authorize batch implementation, database work, or a 100K run.
- Objective: reduce peak Python RAM through genuine 5,000-source-row batch processing while preserving exact ETL/Data Quality (DQ) results, PostgreSQL business data, all M6 KPI outputs, and safe restart behavior. Correctness, bounded RAM, and recovery take priority over speed.
- This is a trial/portfolio prototype, not a universal multi-customer product. Before continuing PostgreSQL batch optimization, evaluate whether SQLite can serve as the sole permanent database. PostgreSQL remains in the existing production architecture and as the comparison baseline; this documentation decision does not authorize its removal or a new production pipeline.

## Measured baseline and provisional target

| Measure | Existing 100K run |
| --- | ---: |
| Source rows | 100,000 |
| Accepted rows | 98,000 |
| Relational rows loaded | 443,644 |
| End-to-end processing time | 46.50 seconds |
| Peak Python private memory | 1.350 GiB |

The provisional batch target is **at most 0.75 GiB peak Python private memory** on a comparable 100K run. It is **unverified**, not a forecast or service guarantee. Measure PostgreSQL memory, system available RAM, processing time, and scratch disk usage alongside it. The historical baseline does not prove that every row-level assertion has been rerun at this HEAD.

## Previously approved PostgreSQL batch architecture and invariants (implementation paused)

The design below remains the recorded PostgreSQL-authoritative batch plan and comparison baseline. Completed O1 through O3-A work is preserved. Its remaining O3-B and O4 implementation steps are not authorized while the SQLite-only decision is pending.

1. Read the immutable archived CSV with pandas `chunksize=5000`, retaining the existing 69-column header, parsing options, dtypes, and logical `source_row_number` contract. Make the source-row chunk size configurable with a default of 5,000; use separately measured byte/row limits for DQ inserts and PostgreSQL COPY.
2. Put raw and typed source values, row dispositions, global-rule working data, and bounded evidence into a **disposable, run-owned, disk-backed SQLite workspace** with explicit typed columns. Do not persist an intermediate CSV-to-JSON conversion. The SQLite file is scratch, never authoritative business storage; the immutable archive remains the recovery source.
3. Compute raw and canonical duplicates, business-key conflicts, master-data mappings, order-level rollups, and grouped IQR against the **whole run** using disk-backed indexes/sorts or bounded cursor passes. Preserve current rule order, null handling, correction values, first-occurrence semantics, and event classifications. Do not substitute per-chunk approximations for global rules.
4. Pass accepted rows from M4 to M5 through a bounded, replayable iterator plus reconciliation and checkpoint metadata. Do not accumulate accepted chunks, DQ events, quarantines, source-row sets, or twelve mapped tables in Python RAM. Any caller that reconstructs the full dataset violates this plan.
5. Stream accepted-data and DQ-evidence checkpoint verification using the legacy canonical ordering and **exact byte representation**. Verify archive path, size, and SHA-256, transformation/settings identity, counts, persisted DQ evidence, and reconstructed fingerprints before restart loading.
6. Map accepted rows incrementally and use bounded psycopg COPY into PostgreSQL transaction-scoped temporary tables. Apply global mapping consistency, deterministic first-source-row deduplication, conflict and FK checks, twelve-table merges, and reconciliation within **one atomic M5 transaction**. Preserve successful-run idempotency and keep partial analytics invisible.
7. PostgreSQL remains authoritative for cleaned relational data. Keep all existing M6 KPI formulas, analytical views, query/filter contracts, and AI behavior unchanged.

SQLite work files require restricted ownership and permissions, run-ID-specific paths, size monitoring, and identity-checked cleanup after success/rejection. After an interrupted M4 attempt without a completed checkpoint, discard only its verified scratch file and rebuild from the immutable archive. A missing scratch file after a completed checkpoint requires bounded reconstruction, never an unverified shortcut.

## Critical compatibility gates

- **Schema and dtype:** Prove chunked parsing, nullable dtypes, date/timestamp treatment, string normalization, and logical source-row numbering match the current full-read path, including malformed or empty input.
- **Global DQ:** Resolve raw exact duplicates and canonically identical rows across chunk boundaries; quarantine all surviving conflicting business-key/master rows; retain current missing-value, derived-value, order-rollup, and first-reason behavior. IQR must use complete eligible peer groups, the same interpolation and 50-row minimum, and advisory-only flags.
- **Checkpoint bytes:** The legacy accepted digest orders canonical columns and sorts accepted rows by `source_row_number`; the legacy DQ digest sorts canonical serialized event/quarantine records. **Do not assume that ordinary source-order streaming produces the legacy hash.** Test ordering, serialization of null/numeric/date/boolean values, duplicate evidence records, and byte-for-byte golden digests before changing checkpoint code.
- **Old checkpoints:** Existing `transformation_version` includes hashes of M4 logic files and dependency versions. Editing those files changes identity even if output hashes match. Before cutover, define a reviewed v1/v2 policy: finish in-flight v1 `TRANSFORMING` runs with the old implementation, or supply a verified legacy replay path. Do not rewrite old hashes or silently accept a mismatch. New checkpoints must support exact bounded restart reconstruction.
- **M5:** Verify global source-grain uniqueness, first occurrence for repeated relational keys, master null-to-value enrichment, immutable-fact conflict behavior, FK checks, twelve-table reconciliation, one-transaction visibility, and no duplicate rows on retry.
- **Scratch safety:** A SQLite file is recoverable scratch rather than a second source of truth. Require path containment, ownership checks, restricted Windows ACLs, cleanup after verified completion, and a clear policy for stale files and insufficient disk space.

## Required workflow and approvals

`INSPECT → REVIEW → IMPLEMENT → VERIFY → COMMIT`

Advance **one stage at a time**. Inspect the exact stage scope and report findings; obtain explicit stage implementation approval after review. Implementation approval does not automatically authorize verification: present the implemented change for review and obtain separate verification approval before running the required tests, including destructive or 100K verification. Verification results do not automatically authorize a commit or the next stage. Review the exact changed-file list and results, then obtain explicit commit approval; do not push unless separately authorized. O1, O2-A, O2-B, and O3-A are complete. O3-B is **PAUSED** without implementation; O4 is **ON HOLD** without implementation pending the architecture decision. Each SQLite implementation milestone also requires separate approval.

## Architecture evaluation decision and documentation policy

- Evaluate SQLite as the sole permanent operational and manufacturing analytics database, including local and cloud-hosted SQLite-compatible deployment as separate cases. Keep the existing run-owned SQLite scratch workspace concept separate from any permanent authoritative database.
- Retain PostgreSQL temporarily for the working production path and isolated, like-for-like comparison. Do not remove PostgreSQL, activate the inactive 5,000-row pipeline, implement O3-B, or begin O4 until the evaluation is reviewed and the next exact milestone is approved.
- Reuse and update the existing PRD, `ARCHITECTURE.md`, an existing TRD if one is present, existing design rules (`RULES.md` and `DESIGN.md` where relevant), and this plan when changes are approved. Do not create replacement PRD, architecture, TRD, or rules documents. Existing architecture documents remain unchanged until a SQLite migration is explicitly approved. This documentation-only update changes this plan alone.
- Preserve the open PRD-versus-production quarantine-denominator discrepancy, legacy checkpoint compatibility policy, unapplied O3-A migration on the primary database, unmeasured end-to-end 100K RAM target, and cloud persistence/free-tier limitations as decision gates. No outcome or resource improvement is assumed before verification.

## Milestones

### O1 — Batch architecture design

- **Objective:** Inspect existing M3/M4/M5/M9 contracts and agree on a bounded, globally accurate architecture.
- **Expected files:** `BATCH_OPTIMIZATION_PLAN.md` only for this planning action; no source, test, migration, or database changes.
- **Prerequisites:** Expected HEAD and clean working tree; O1 inspection reviewed.
- **Acceptance criteria:** Baseline, proposed architecture, compatibility gates, staged work, and verification criteria are reviewable. No batch implementation is claimed.
- **Required tests:** Read-only file scope, `git diff --check`, and Git status; no pipeline or database tests.
- **Risks:** Design assumptions about pandas/SQLite equivalence remain unproven until focused tests.
- **Status:** **COMPLETED — DESIGN REVIEWED AND APPROVED**; planning-document commit authorized.
- **Commit hash:** See Git history after the authorized documentation commit.

### O2-A — Reader and SQLite scratch workspace

- **Objective:** Add a configurable 5,000-row reader and bounded run-owned SQLite scratch layer without switching production routing.
- **Implemented files:** New `src/supply_chain_analytics/etl/spool.py`, `src/supply_chain_analytics/config/settings.py`, `tests/etl/test_schemas.py`, and new `tests/etl/test_spool.py`. No migration was needed. The approved design deviation places the reader in `spool.py` instead of `schemas.py` to preserve the legacy checkpoint transformation identity.
- **Prerequisites:** O1 plan reviewed; exact parsing/dtype and scratch ownership contracts approved.
- **Acceptance criteria:** Logical source rows and typed/raw values match the legacy reader; chunk and buffer limits hold; no complete DataFrame or event collection accumulates; scratch cleanup is ownership-checked.
- **Required tests:** Header/empty/malformed late row, cross-chunk source numbering, dtype/null/date equivalence, file permissions, crash/stale-file handling, and bounded-memory fixture tests.
- **Implemented and verified:** Configurable `ETL_SOURCE_CHUNK_ROWS` defaults to 5,000. The inactive chunk reader preserves legacy CSV parsing and logical source-row numbering. The disposable SQLite workspace uses explicit raw/typed columns, schema v2 mask metadata for exact dtype/nullability, bounded chunk writes and reads, run identity checks, and guarded cleanup. Windows ACL set-and-read verification passed for a normal user; directory, database, and active journal access was limited to the application user, SYSTEM, and Administrators. A v1 scratch workspace was rejected without deletion or modification; the immutable archive remains the recovery source.
- **Verification:** Focused reader/workspace suite: **37 passed, 1 skipped**. Settings regression suite: **9 passed**. Exact raw, typed, and invalid-mask data fidelity passed, including cross-chunk and reopened-workspace checks. The real-symlink test was skipped because this Windows environment could not create a symlink; deterministic reparse-point rejection passed. Production ETL routing remains unchanged. The end-to-end 100K RAM target has not been measured.
- **Remaining risks:** Scratch disk growth and full-pipeline resource use remain unmeasured. Global DQ, checkpoint handoff, M5 loading, and production cutover belong to later milestones.
- **Status:** **VERIFIED / COMPLETED**.
- **Commit:** See Git history for the O2-A closeout commit.

### O2-B — Global batch Data Quality

- **Objective:** Reproduce every M4 DQ decision and correction with disk-backed global passes and bounded Python batches.
- **Implemented files:** New `src/supply_chain_analytics/etl/batch_quality.py` and `tests/etl/test_batch_quality.py`; extended `src/supply_chain_analytics/etl/spool.py` and `tests/etl/test_spool.py`. Legacy quality, pipeline, schemas, models, checkpoint, and PostgreSQL loading remain unchanged. No migration was needed.
- **Prerequisites:** O2-A accepted; a legacy small-fixture oracle exists for row, event, quarantine, and correction comparison.
- **Acceptance criteria:** Exact cross-batch duplicate, key/master, missing-value, derived-value, order-rollup, quarantine-ratio, and full-group IQR results; accepted and rejected identities match; no later full-data materialization.
- **Implemented and verified:** An inactive batch-specific interface reads accepted rows, dispositions, quarantine records, and ordered DQ events in bounded pages. Scratch schema v3 adds disk-backed indexed DQ state, working values, representatives, events, and IQR peers; incompatible v2 workspaces are rejected safely. Global passes preserve cross-batch raw/canonical duplicates, first occurrence, conflicting business keys, all 13 master mappings, order-level rollups, four grouped IQR rules, correction values, and first quarantine reasons. The production denominator remains `quarantined_rows / (source_rows - raw_exact_duplicates)` with strict-greater-than rejection. Production ETL routing remains unchanged.
- **Verification:** Focused ETL/DQ suite: **83 passed, 0 failed, 1 skipped**. Same-process differential checks matched accepted business values and source rows, duplicate/quarantine identities, original raw quarantine payloads, first reasons, and complete ordered event contents. Additional bounded probes passed recovery and conflict cases for all 13 mappings, plus grouped IQR, zero/non-finite spread, and indexed query-plan checks. Two separate hash-seed comparisons passed within their respective processes. Windows ACL, sidecar ownership, rollback, cleanup, and schema-version checks passed. The native Windows symlink test was skipped because this environment could not create a symlink; reparse-point rejection was checked separately.
- **Remaining risks:** Cross-process checkpoint/event compatibility requires an O3-A decision. The PRD-versus-production quarantine-denominator discrepancy requires a separate business-rule decision before customer deployment. End-to-end RAM reduction remains unmeasured and requires O4 verification; no 100K benchmark was run.
- **Status:** **VERIFIED / COMPLETED**.
- **Commit:** See Git history for the O2-B closeout commit.

### O3-A — Checkpoint and restart reconstruction

- **Objective:** Preserve deterministic accepted/DQ fingerprints, atomic M4 evidence persistence, archive verification, and exact bounded restart reconstruction.
- **Implemented files:** `src/supply_chain_analytics/database/tables.py`, `src/supply_chain_analytics/etl/batch_checkpoint.py`, `src/supply_chain_analytics/etl/batch_pipeline.py`, `src/supply_chain_analytics/etl/batch_quality.py`, `src/supply_chain_analytics/etl/repository.py`, `src/supply_chain_analytics/etl/spool.py`, `migrations/versions/6b4e0f9d2a31_streaming_checkpoint_mask_order.py`, `tests/etl/test_batch_checkpoint.py`, `tests/etl/test_batch_pipeline.py`, `tests/etl/test_spool.py`, `tests/integration/test_batch_checkpoint_recovery.py`, and `tests/integration/test_etl_repository.py`. Legacy v1 transformation-hashed files, production ETL routing, M5 loading, and M6 KPI logic remain unchanged.
- **Prerequisites:** O2-B accepted; golden legacy hash vectors and explicit v1/v2 checkpoint deployment policy approved.
- **Acceptance criteria:** Legacy canonical ordering and bytes are demonstrated; new checkpoints reconstruct from the archive within bounded RAM; count/evidence/identity mismatches fail closed; completed M4 evidence is inserted atomically once.
- **Required tests:** Golden byte/hash comparisons, reordered accepted rows and DQ records, archive mutation, changed settings/logic, missing checkpoint, interrupted M4, post-commit restart, and duplicate-evidence prevention in isolated PostgreSQL.
- **Implemented and verified:** A batch-specific v2 checkpoint streams accepted and DQ fingerprints, persists M4 evidence atomically, and reconstructs from the immutable archive with bounded scratch processing. Scratch schema v4 retains mask-order identity and guarded Windows ACL, ownership, sidecar, reparse-point, and file-identity checks. Legacy v1 checkpoint persistence and recovery remain compatible. Migration `6b4e0f9d2a31` and v2 persistence, rollback, tamper detection, and cross-process recovery were verified only in isolated PostgreSQL; the primary database was not contacted or migrated.
- **Verification:** Focused Windows ACL tests: **14 passed, 1 skipped**; the separate opt-in real-ACL cross-process reopen test passed. Hash seeds 11 and 79 produced identical accepted and DQ checkpoint hashes, accepted rows, and ordered events; recovery added no duplicate PostgreSQL evidence. The tiny two-row probe reduced PowerShell launches from **110 to 1** and processing time from **32.96 seconds to 1.025 seconds** with real ACL checks enabled. The native symlink test was skipped because Windows symlink creation was unavailable; deterministic reparse-point rejection passed.
- **Remaining limitations:** The full 5,001-row test-file run was interrupted before completion; its required focused security subset passed separately. End-to-end 100K RAM reduction remains unmeasured and requires O4 verification. The O3-A migration has not been applied to the primary database. The separate PRD-versus-production quarantine-denominator business-rule decision remains open before customer deployment. O3-B and O4 had **NOT STARTED** at O3-A closeout.
- **Status:** **VERIFIED / COMPLETED**.
- **Commit:** See Git history for the O3-A closeout commit.

### O3-B — PostgreSQL batch loading

- **Objective:** COPY bounded mappings while preserving one atomic twelve-table load and all M5 business contracts.
- **Expected files:** `src/supply_chain_analytics/loading/mapper.py`, `src/supply_chain_analytics/loading/loader.py`, `src/supply_chain_analytics/loading/repository.py`, `tests/loading/test_mapper.py`, `tests/loading/test_loader.py`, and `tests/integration/test_loading_repository.py`. No permanent staging table or migration expected.
- **Prerequisites:** O3-A accepted; replayable accepted-row iterator and checkpoint-verified handoff available.
- **Acceptance criteria:** Global mapping consistency and first-source-row selection match legacy; all 12 tables, FK checks, conflicts, counts, and lineage match; M5 commits all or nothing; same-run retry adds zero rows.
- **Required tests:** Keys repeated across COPY buffers, source-grain collapse, null-to-value master enrichment, changed immutable facts, FK failures, mid-COPY/merge crash rollback, post-commit restart, and idempotency in isolated PostgreSQL.
- **Risks:** PostgreSQL temporary storage and sort memory, COPY round trips, transaction duration, and worker-lock loss during a long load.
- **Status:** **PAUSED / NOT IMPLEMENTED** pending review of the SQLite-only evaluation and a separate decision on whether to resume PostgreSQL batch loading.
- **Commit hash:** `PENDING`.

### O4 — End-to-end cutover, verification, benchmark, and closeout

- **Objective:** Route the real watcher/worker through the bounded path only after all earlier gates pass; compare exact output and measure resources on the 100K workload.
- **Expected files under the previously approved PostgreSQL-authoritative batch design:** `src/supply_chain_analytics/orchestration/worker.py`, `src/supply_chain_analytics/config/settings.py`, `tests/integration/test_orchestration.py`, `tests/integration/test_kpi_service.py`, `tests/integration/test_m7_dashboard.py`, `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`, `ARCHITECTURE.md`, and `README.md`; adjust this whitelist by review before implementation. M6 KPI formula files and AI files are excluded. No migration was expected under that prior design. This list does not authorize a SQLite cutover.
- **Prerequisites:** O2-A through O3-B accepted; v1 checkpoint deployment gate cleared; isolated PostgreSQL databases and a controlled benchmark environment prepared; separate authorization obtained for 100K/destructive verification.
- **Acceptance criteria:** Exact comparison criteria below pass; no full-dataset Python accumulation; measured Python peak meets or explicitly misses the unverified 0.75 GiB target; no partial analytics or duplicate evidence after crash/restart; documentation reports actual measured limits.
- **Required tests:** End-to-end watcher and worker, fault injection at M4/M5 boundaries, all 12 tables, all 20 KPIs, dashboard filtering, same-run replay, isolated 100K differential run, and Python/PostgreSQL/system/disk/time measurements.
- **Risks:** Performance regression, scratch/database disk pressure, environment-dependent RAM readings, and incomplete coverage of old checkpoints.
- **Status:** **ON HOLD / NOT IMPLEMENTED** pending the architecture decision; no production batch cutover is authorized.
- **Commit hash:** `PENDING`.

## SQLite-only evaluation roadmap

S1 design inspection was completed and reviewed with an **S2 DESIGN READY** verdict. S2-A, S2-B, and S2-C were subsequently implemented, separately verified, and committed as an isolated prototype. This closeout does not authorize S3 comparison, a 100K benchmark, production migration, or changes to the PostgreSQL application. Apply `INSPECT → REVIEW → IMPLEMENT → VERIFY → COMMIT` separately to each remaining milestone; do not advance automatically.

### S1 — SQLite proof-of-concept design

- Specify the permanent SQLite schema, storage types, constraints, transaction/locking model, migration and rollback approach, local persistence/backup, and separate cloud-hosted compatibility criteria. Map every PostgreSQL-specific dependency and preserve the 12-table, 20-KPI, DQ, checkpoint, idempotency, and restart contracts.
- **Reviewed design:** Build one isolated, disposable SQLite proof of concept. The existing PostgreSQL application path and primary database remain untouched; later comparisons use a separate isolated PostgreSQL database. Keep the immutable source archive and protected sample assets unchanged.
- **Storage boundary:** Use two separate SQLite files: the existing run-owned, disposable DQ scratch workspace and a separate prototype business database. The latter holds all seven master and five transactional business tables plus one minimal prototype-run metadata table for lineage and replay identity. It is durable only within the isolated prototype; it does not become the production authority. Any load staging is transient and removed before a successful commit.
- **Bounded processing:** Reuse the existing pandas/NumPy coercion, at-most-5,000-source-row CSV reader, verified global batch DQ, and bounded accepted-row iterator where their contracts apply. Preserve cross-batch exact/canonical duplicates, first-occurrence behavior, business-key and master conflicts, corrections, grouped IQR, quarantine evidence, source-row reconciliation, all relationships, and one atomic twelve-table load. Check archive identity, accepted/DQ fingerprints, rollback, replay, and same-run idempotency without changing production routing.
- **Schema and analytics:** Reproduce source keys, FK/UNIQUE/NOT NULL/CHECK behavior and all 20 M6 KPI result contracts, including numerator, denominator, eligible/excluded/date-unscoped counts, KPI-specific date basis, supported filters, and null results. Use scale-checked integers for PostgreSQL `NUMERIC(p,s)` values and Python `Decimal` for exact aggregate/ratio calculations; validate ISO date and timezone-naive timestamp round trips. SQLite floating-point `AVG`/`SUM` alone is not an exact numeric substitute.
- **S2 proposed implementation files at S1 closeout:** `src/supply_chain_analytics/sqlite_poc_schema.py`, `src/supply_chain_analytics/sqlite_poc_loader.py`, `src/supply_chain_analytics/sqlite_poc_kpi.py`, `tests/sqlite_poc/test_loader.py`, and `tests/sqlite_poc/test_kpi.py`. These were a proposal at S1 closeout; their subsequent implementation and verification are recorded under S2 below.
- **Proposed S3 performance decision thresholds, not approved or measured results:** On a separately authorized 100,000-row run, peak Python private memory at most 0.75 GiB and at least 25% below a fresh isolated PostgreSQL comparison; median end-to-end time at most 1.25 times that comparison; combined process CPU time at most 1.5 times; peak scratch-plus-business disk at most twice the comparable isolated PostgreSQL data footprint. Measure before deciding; the historical 46.50-second/1.350-GiB PostgreSQL result is context, not a like-for-like S3 run.
- **Open risks:** The PRD quarantine denominator differs from implemented batch DQ; SQLite single-writer contention and WAL growth need measurement; scaled-decimal and date/timestamp parity need proof; PostgreSQL v1/v2 checkpoint compatibility and restart policy remain open; cloud-hosted SQLite persistence, backup, and free-tier limits remain unverified. These are decision gates before full migration, not evidence of failure or success in S1.
- **Status:** **COMPLETED — DESIGN REVIEWED / S2 DESIGN READY AT S1 CLOSEOUT**. No prototype, database work, tests, or 100K benchmark were performed in S1.

### S2 — Isolated SQLite prototype

- With separate approval, build and verify a disposable SQLite prototype without changing the existing production path, primary database, or archived source. Reuse the completed bounded reader, global DQ, and checkpoint work where their contracts remain valid; keep scratch and permanent storage distinct.
- **S2-A — schema:** Seven master and five transactional SQLite business tables, one minimal `prototype_runs` metadata table, and four analytical views preserve business keys, constraints, foreign keys, lineage, and split-shipment row grain. Canonical text/date/timestamp/boolean codecs and scale-checked integer decimal storage were verified. Six focused S2-A tests passed.
- **S2-A status:** **VERIFIED / COMMITTED**. Commit `7a93fc3177322579efb459567a67cc4e5afc78e3` (`feat: add isolated SQLite prototype schema`).
- **S2-B — loader:** At most 5,000 CSV source rows per batch; separate protected disposable DQ scratch and prototype business database; global DQ and source-row precedence across chunks; bounded accepted-row mapping; master enrichment, immutable-fact rejection, all twelve table merges, foreign-key integrity, checkpoint/archive identity, repeat-load idempotency, and one atomic transaction with rollback. The 5,001-row boundary was exercised. The combined S2-A/S2-B focused suite passed 14 tests.
- **S2-B status:** **VERIFIED / COMMITTED**. Commit `ba9f846cccf6af56aae9003715c87bb69d36b7c3` (`feat: add bounded SQLite prototype loader`).
- **S2-C — KPIs:** All 20 M6 KPI calculations use the four SQLite views, existing result/filter contracts, KPI-specific date bases, equal-length previous periods, trends, breakdowns, and split-shipment-safe service aggregation. Scaled integers are decoded for Python `Decimal` aggregation; cursor reads use bounded pages. The complete SQLite POC suite passed **23 tests, 0 failed, 0 skipped**; two relevant scratch ACL regression tests also passed.
- **S2-C status:** **VERIFIED / COMMITTED**. Commit `9611f388f4c0d346a5736ec1578f3ff940660ec4` (`feat: add SQLite prototype KPI engine`).
- **Not proven by S2:** PostgreSQL-versus-SQLite row, DQ, and KPI parity; a full 100,000-row benchmark; end-to-end RAM improvement; or cloud deployment compatibility. Focused tests and bounded cursor design are not resource measurements or a cross-database comparison.
- **Open risks and gates:** Existing M4 `Float64` conversion can lose raw decimal precision before SQLite storage; PostgreSQL `NUMERIC` division scale may differ from Python `Decimal` results; the PRD-versus-production quarantine-denominator discrepancy remains unresolved. SQLite single-writer concurrency, journal/WAL and scratch/business disk use remain unmeasured. The O3-A migration has not been applied to the primary PostgreSQL database. Cloud persistence, backup, quotas, and hosted SQLite compatibility remain unverified.
- **Status:** **PROTOTYPE COMPLETED**. The PostgreSQL application remains the working baseline; O3-B stays **PAUSED** and O4 stays **ON HOLD**. S3 requires its own approval.

### S3 — SQLite versus PostgreSQL comparison

- Use identical archived source fixtures, settings, and equivalent run identity in fresh, isolated SQLite and PostgreSQL databases; the primary database is not a comparison target, even though it is currently reported to have no loaded business data. Compare all seven master and five transactional tables by key, count, every business column, run lineage, PK/UNIQUE/FK behavior, and Decimal/date/timestamp values. Treat generated surrogate IDs as identities to validate by their business keys.
- Compare global ETL/DQ source-row dispositions, correction and quarantine evidence, ordered events, accepted/DQ fingerprints, all 20 KPI values and their numerator, denominator, eligible/excluded/date-unscoped counts, filters, date bases, nulls, and previous periods. Exercise atomic rollback, cross-run master enrichment, immutable-fact conflicts, archive replay, restart, and same-run idempotency.
- Measure peak Python private memory, isolated database-process memory, available system RAM, Python/database CPU and I/O, stage and end-to-end runtime, and scratch/permanent/temporary disk peaks with a documented repeated-run method. Compare both end-to-end and load/KPI stages so existing full-frame PostgreSQL ETL is not mistaken for a database-engine-only difference. Include the 100K workload only after its separate verification approval. Report exact mismatches and measured trade-offs rather than assuming a SQLite benefit.
- **Status:** **NOT STARTED**. S2 closeout prepares this comparison scope; it does not authorize or perform S3.

### S4 — Architecture review and decision

- Review correctness, resource measurements, local operation, cloud persistence and free-tier limits, migration risk, and the unresolved compatibility gates. Decide whether a SQLite-only migration is justified or the PostgreSQL-authoritative design should resume.
- **Status:** **PENDING**.

### S5 — Full SQLite migration, only if approved

- Require explicit migration approval after S4. Only then plan the production schema, repositories, loading, orchestration, KPI, dashboard, AI persistence, data migration, and updates to existing architecture documents. Do not treat S1-S4 approval as S5 approval.
- **Status:** **PENDING**; implementation remains conditional on an explicit S4 decision and separate migration approval.

### S6 — End-to-end verification and closeout

- After a successful approved migration, separately verify the full pipeline, all 12 tables and 20 KPIs, DQ and recovery, 100K resources, restart/idempotency, and local operation; evaluate cloud deployment and persistence independently. Update existing project documents for the verified architecture and limits after review.
- **Status:** **PENDING**; verification remains conditional on an approved migration.

## Previously planned PostgreSQL batch exact-output and resource comparison

This remains the O4 comparison protocol if the PostgreSQL-authoritative path resumes. S3 separately compares the isolated SQLite prototype with the PostgreSQL baseline.

Use the legacy pipeline as an oracle on small adversarial fixtures first. For the authorized 100K comparison, use **separate isolated PostgreSQL databases** with the same source fixture and equivalent run metadata. Never modify the primary application database. Compare:

1. Accepted, quarantined, removed-duplicate, and rejected source-row identities and reconciliation totals.
2. Every canonical DQ event (including rule, action, severity, field, before/after values, message, and source row) and every quarantine record/raw payload. Ignore only generated database IDs/timestamps when comparing business evidence.
3. Accepted-data and DQ-evidence checkpoint hashes where the legacy byte algorithm is retained; otherwise require an explicitly approved equivalence proof and version policy. Compare archive, transformation/settings, and count checks separately.
4. All seven master and five transactional tables by business keys, values, relationships, and run lineage; all 20 M6 KPI results under the same filters/date ranges; dashboard filter behavior.
5. Crash/restart at chunk ingestion, before/after M4 evidence commit, during COPY/merge, and before/after M5 commit; verify rollback, recovery, and idempotency.
6. Peak Python private memory, PostgreSQL backend memory, minimum system available RAM, stage/end-to-end time, and peak SQLite/PostgreSQL temporary disk usage under a documented sampling method. Report measured results and any misses without promising improvement.

The sample issue manifest remains a **test oracle only**, never business input. Do not change KPI formulas, AI behavior, the sample CSV, or generator business logic as part of this optimization.
