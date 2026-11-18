# P0-D1 historical recovery v1

This opt-in tool authenticates and executes the preserved historical application
in a fresh, offline project-venv interpreter. Normal startup does not dispatch
historical verification. The current backup module imports this wrapper for
explicit mixed-history auditing; current ETL identity inputs, checkpoint formats
and migrations remain unchanged.
It never accepts an identity merely because its logic segment is allowlisted.

The SHA-256-pinned JSON profile records 81 original source/dependency-manifest
fingerprints from the verified P0-B source manifest, plus the eleven identity
inputs' raw-byte and LF-normalized fingerprints. It retains the original
identity file order through the unchanged historical implementation. Canonical
JSON, typed scalars, accepted/DQ ordering, run/mask hashing, settings hashing,
archive, reconciliation and business checks remain the original implementations.

Trusted logic SHA-256:
`e8463249e85cfa5a53722d3d18418e5976e9216a69d754fb069da6c13366d5d3`.
Identity-critical versions are Python 3.12.3, SQLite 3.45.1, pandas 3.1.0,
NumPy 2.5.4, Pandera 0.33.1, SQLAlchemy 2.1.6 and psycopg 3.3.6.
The entire preserved distribution/version inventory and exact Python build string
must also match. Missing or changed dependencies fail closed. This is a frozen
recovery environment, not a dependency-free replacement for the historical ETL.

Source provenance is checked before importing application code and again after
validation. Additional source files, native extensions, legacy bytecode, linked,
missing or altered source files are rejected. Existing `__pycache__` directories
are ignored; bytecode reads are redirected to a new absent scratch location.
Loaded application module origins must belong to the authenticated source tree.
The interpreter is isolated (`-I -B`), application environment variables are not
forwarded, `.env` is disabled, and outbound sockets/PostgreSQL dispatch are blocked.
The trust anchor is this reviewed component/profile and the operator-protected
Python environment; this does not attest against a compromised OS/interpreter or
concurrent malicious replacement of trusted files. Quiesce/protect recovery inputs.

Use the preserved P0-B `verified-tree` as `source_root`, and independently created
**disposable copies** of P0-C's standalone restored database and archive tree.
Never repoint the running application or pass its production storage. Supply a
new scratch path separate from the database and archives. No package install,
configuration change, or recovery-artifact overwrite is part of this tool.

```python
from pathlib import Path
from supply_chain_analytics.recovery.historical_v1 import inspect_copy

result = inspect_copy(
    source_root=Path('/path/to/preserved/verified-tree'),
    database=Path('/private/disposable/database/copy.sqlite'),
    archive_root=Path('/private/disposable/archives'),
    scratch_root=Path('/private/disposable/new-scratch'),
    quarantine_ratio=0.1,
    audit=False,
    python_executable=Path('/path/to/preserved/verified-tree/.venv/bin/python'),
)
```

`audit=False` checks source/runtime provenance, native SQLite schema/integrity/FKs,
exact recomputed run/mask identity, settings, registered archive bytes, persisted
DQ fingerprint/links/counts, reconciliation and checkpoint/run state consistency.
It does **not** reconstruct accepted records or prove business-record consistency.
Its result explicitly reports `full_recovery_audit=False`.

`audit=True` invokes the original `audit_recovery`, including reconstruction,
accepted/DQ fingerprints, ordered evidence and business consistency. Main storage
uses the original mode=ro snapshot adapter; only disposable scratch and TEMP
staging may be written. Before reconstruction, a streaming strict CSV preflight
counts actual records across checkpoint runs, stopping at the aggregate limit
plus one. Both physical reads and logical records are bounded; quoted newlines
are handled without accumulating rows. Stored counts are untrusted and must
match the actual count. Malformed CSV, wrong row widths, empty bodies and records
over 64 KiB fail closed. Existing archive verification runs before and after this
preflight, and the original full audit retains all its own checks. The default
limit is 5,000 actual source records. A later separately approved historical full audit may explicitly
supply `max_source_rows=100000`; this stage neither authorizes nor executes it.
The component does not load unfinished business records or mutate checkpoint/run
state; any later operational recovery/transition requires its own approval.

Focused verification (use a new private basetemp with safe ancestor ownership and
permissions; the Linux security checks intentionally reject shared/group-writable
ancestors):

```text
.venv/bin/python -B -m pytest -q -p no:cacheprovider --basetemp=/private/new/test-dir tests/sqlite_storage/test_historical_recovery_v1.py
```

Set `SCA_HISTORICAL_SOURCE_ROOT` to the authenticated P0-B `verified-tree` for
historical fixture tests. They copy its authenticated source and generate tiny
checkpoints in a fresh preserved interpreter; they do not import the active ETL,
processor, schema or test helpers. `SCA_HISTORICAL_PYTHON` optionally selects the
preserved executable; by default it is `<source>/.venv/bin/python` on Linux or
`<source>/.venv/Scripts/python.exe` on Windows. The explicit P0-C copy test also
requires `SCA_P0_C_EVIDENCE`. Missing opt-in inputs cause explicit skips, not passes.

Example Linux environment for this verified recovery baseline:

```text
SCA_HISTORICAL_SOURCE_ROOT=/home/susil/sca-p0-b-recovery-20261031/verified-tree
SCA_HISTORICAL_PYTHON=/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python
SCA_P0_C_EVIDENCE=/home/susil/sca-p0-c-20261031-8rgyxc44
```

Set these variables in your shell, then run the focused command above with a new
private basetemp and `--junitxml=/private/results.xml` to preserve exact outcomes.
On PowerShell, use `$env:NAME = 'value'` and the project's Windows Python path.
A later refactor of active ETL does not require changing the historical profile
or rewriting test checkpoints. A focused test makes active processor/checkpoint
modules unavailable and still generates and fully audits the historical fixture.

The API's `python_executable` selects the child runtime independently of the
calling application's runtime. Always pass the preserved executable when the
active environment has changed. The child verifies the exact Python build,
SQLite and all 68 package versions before importing the authenticated source;
its returned `runtime_prefix` records the selected environment. The profile is
adjacent to this compatibility module, so run it from this source checkout.
No dependency installation or environment mutation is required. The preserved
venv still relies on compatible system Python/OS libraries; keep it protected.

The P0-C test copies the standalone restored database and archives into private
test storage, checks the exact historical identity/archive/DQ, verifies that the
actual-record guard refuses full 100K reconstruction, and tampers only with
copies. Metadata-only results still do not prove accepted rows or business
consistency. Full 100K reconstruction remains a separately approved activity.
The subprocess deadline defaults to 180 seconds (explicit policy ceiling 1,800); no claim is made that a later full 100K
audit fits it. Windows execution is unverified; the pinned historical Linux build
cannot be replaced by a Windows interpreter without failing provenance checks.

Keep the preserved source and its environment independently available through
P0-D2 and dependency removal. This component neither defines nor integrates the
next identity scheme. Removal of psycopg/SQLAlchemy from the future application
environment does not authorize removing them from this frozen recovery runtime.

## P0-D3-1 — selected historical runs (isolated development only)

`audit_selected_runs` verifies a caller-selected historical subset in the same
complete, quiescent, standalone SQLite snapshot. This stage adds no backup
routing, worker dispatch, deployment or operational recovery. The trusted profile
and preserved implementation remain unchanged.

```python
from supply_chain_analytics.recovery.historical_v1 import audit_selected_runs

result = audit_selected_runs(
    source_root=preserved_source,
    database=disposable_snapshot,
    archive_root=disposable_archives,
    scratch_root=new_private_scratch,
    selected_run_ids=[historical_run_id],  # Canonical UUID strings; required.
    python_executable=preserved_python,
    max_source_rows=5000,
)
assert result['verified_run_ids'] == sorted([historical_run_id])
```

The selection must contain 1–128 distinct canonical UUID strings. Omitted,
empty, null, duplicate, malformed and noncanonical selections fail; unknown runs,
missing checkpoints, native runs and historical run/mask/settings mismatches
fail closed. The API does not infer a selection from stored hashes. It sorts a
copy of the supplied IDs and checks that the child returns exactly those IDs.
Callers must supply their complete intended historical inventory; this operation
cannot infer an ID a caller intended but never supplied. The backup/restore
dispatcher separately partitions and reconciles the entire snapshot inventory.

Authentication runs before historical application imports: the SHA-256-pinned
profile, complete preserved source inventory/bytes and exact Python/SQLite/package
runtime must match. The child uses `-I -B`, isolated environment settings and blocked
network/PostgreSQL dispatch, with a default 180-second deadline (explicit policy ceiling 1,800). Missing interpreters,
timeouts, subprocess errors, malformed results and audited-ID mismatches fail
closed. No fallback to active/native code or metadata-only validation occurs.
The existing operator-protected-runtime and quiescent-input trust assumptions apply.

Each selected identity is recomputed using the original transformation source,
run UUID and mask order; the original settings digest is checked independently.
The existing actual-record preflight bounds aggregate selected CSV records (5,000
by default, at most 100,000 only with separate workload approval), with a 64-KiB
logical-record limit. Unselected archive bytes are still streamed and verified;
the row/reconstruction limit applies to the selected runs. The deadline bounds
the whole child operation, including global checks.

The wrapper reuses the original `audit_recovery` per-run validator sequence:

| Original audit check | Selected operation |
| --- | --- |
| Loaded states | `_TrackedPipeline`, `_completed_replay`, then `SQLiteBusinessLoader.load`; require `replay=True` |
| Pending/rejected M4 | `_TrackedPipeline.reconstruct`; no loader or worker execution |
| Reconstruction/evidence | Original accepted/DQ canonical fingerprints, ordered evidence, all reconciliation counts, archive and settings checks |
| Completed business data | Original TEMP staging, conflict/missing-record classification and twelve-table reconciliation against the complete database |
| Global checks | Existing schema/migration validation, integrity, foreign keys, all registered archive bytes, partial DQ and missing-checkpoint checks |
| Scratch ownership | Original owned-workspace close/discard logic; failed artifacts may remain for inspection |

No preserved validator, SQL result, checkpoint or business table is patched,
filtered or rewritten. The original `mode=ro` snapshot adapter protects the main
database; only private scratch and TEMP staging may be written. The loader is
used solely in its original completed-load replay validation branch. Pending
historical evidence can be audited without changing its state or loading rows;
a successful audit never authorizes operational recovery.

A selected result reports `selected_run_audit=True`,
`full_recovery_audit=False`, sorted `verified_run_ids`, corresponding historical
`identities`, selected source/actual row totals and the global archive count.
Native checkpoints elsewhere are not reconstructed or certified by this result.
Global corruption can still reject a selected audit. Existing
`inspect_copy(..., audit=True)` without a selection retains the original
all-historical `audit_recovery` call and `full_recovery_audit=True` behavior;
it intentionally rejects a mixed identity inventory.

Focused D3-1 cases are in `tests/sqlite_storage/test_historical_selected_v1.py`.
Historical fixtures are generated by authenticated preserved code; mixed fixtures
append real new-key native runs using the isolated development implementation.
No identity is substituted to make a fixture pass. Run these alongside the D1
suite in new private test storage. Exclude the opt-in P0-C copy test for small-only
verification (`-k 'not p0_c_restored_copy'`). D3-1 completion passed 46 focused
cases plus the scoped D1/checkpoint/backup/native regressions on 2026-11-01.
Verification evidence (commands, counts, JUnit) is kept outside the repository, with the separate
production/Windows/100K and memory-limit limitations.

## D3-3 operator guidance: mixed-history backup and recovery safeguards

### 1. Configuring HistoricalAudit for mixed-history backup and restore

Mixed-history stores carry both native M4-v2 checkpoints (`M4_V2`) and
historical P0-B checkpoints (`HISTORICAL_V1`). Back up or restore such a store
only through a `HistoricalAudit` configured with a historical verifier; the
unauthenticated `None` verifier exists for native-only stores and is refused
whenever a historical checkpoint is referenced (see item 2).

The verifier configuration is `sqlite_ops.backup.HistoricalAudit`, a frozen
value of two paths: the preserved P0-B `source_root` and the `python_executable`
of its authenticated virtual environment. The source tree, virtual environment,
and `historical_v1` wrapper must already pass the documented preserved-source
and runtime verification checks (`recovery.historical_v1` verifies them before
every audit). Never point it at the editable development tree, and never
disable `audit_recovery`.

```python
from pathlib import Path
from supply_chain_analytics.sqlite_ops.backup import HistoricalAudit, create_backup, restore_backup

origin = Path('/path/to/preserved-p0b-tree')          # authenticated source root
historical = HistoricalAudit(
    source_root=origin,
    python_executable=origin / '.venv' / 'bin' / 'python',
)

artifact = create_backup(worker, backup_root, historical=historical)
restored = restore_backup(artifact.directory, target_store, target_settings, historical=historical)
```

Use the identical `historical` value for `create_backup`, `restore_backup`, and
`audit_recovery` so both checkpoint generations verify with the same preserved
implementation; omit it (`historical=None`) only for stores known to be
native-only.

Pass the same `historical` to `audit_recovery` when validating or restoring so
that both checkpoint generations verify; omit it only for stores known to be
native-only.

### 2. Why a missing historical verifier fails closed

`audit_recovery` raises `'Historical verifier configuration required'` when a
checkpoint's stored `transformation_version` carries the historical logic
digest (`m4-v2:<historical LOGIC_SHA256>:<mask digest>`) but no historical
verifier is supplied, and every artifact-reading path calls `audit_recovery`
before any byte is used (`create_backup` verifies the live store's referenced
checkpoints; `restore_backup` audits before copying). Failing closed guarantees
that a mixed-history backup or restore can never silently validate historical
evidence with the native algorithm, or vice versa, and can never accept a
historical checkpoint that the operator cannot independently verify. Native-only
callers may keep `historical=None`; the guard fires only when the historical
logic digest is actually referenced.

### 3. Recovery after an interrupted backup

If the backup process is killed or crashes mid-run, the backup root may contain
an orphan UUID directory holding a partial `database/snapshot.sqlite` and
possibly SQLite sidecars, but no
`manifest.json`:

- Such a directory is **not a valid backup**. `create_backup` writes the
  manifest only after the snapshot, integrity check, and checksums complete, so
  `_verified_artifact` rejects any artifact whose `manifest.json` is missing,
  malformed, or whose sizes/checksums do not match. `restore_backup` refuses it
  before target creation — a partial snapshot without the required manifest
  cannot be accepted for restore.
- Interrupted failures that raise inside the creating process clean up their
  own directory only. A killed process leaves the orphan in place; nothing
  deletes operator backup directories automatically.
- **Safe manual cleanup:** stop all backup/restore activity, confirm the
  directory is inside your dedicated backup root (not the database, archive, or
  scratch directories), verify it has no `manifest.json`, then delete that
  single directory yourself.
- **Safe retry:** create a **new** backup with `create_backup` — it allocates a
  fresh UUID directory and a new destination file; never resume, rename, or
  reuse the orphan.

### 4. Recovery after an interrupted restore

If the restore process is killed or crashes mid-copy, the target database path
may exist as an incomplete file. Persistent worker-ownership lock metadata may
also remain; process death releases the kernel lock, not the lock file.

- **Automatic retry is refused.** `restore_backup` never replaces an existing
  target database path (`'Restore never replaces an existing database'`),
  including a directory at that database filename. An existing empty private
  parent database directory is allowed; lease acquisition requires it to be
  completely empty (`'Restore requires an empty database directory'`). This is
  deliberate: silently overwriting or merging into a half-copied file could
  destroy the surviving original evidence.
- **Safe operator-controlled cleanup:** stop the watcher and every worker,
  preserve the incomplete file outside the database directory if any forensic
  value is suspected (it is not a usable database), then remove only the
  incomplete database file and any sidecar journal/`-wal`/`-shm` files from the
  target directory, leaving the directory itself in place and empty.
- **Retry** with `restore_backup` and the same verified artifact, which now
  finds the required empty destination and exclusively creates the new
  database.

### 5. Historical-audit scratch behavior

`audit_recovery` creates `historical-audit-<uuid>` scratch roots for historical
verification against the complete standalone snapshot. Normal completion discards
the owned inner ETL workspace; the outer scratch root can remain empty. A crash
or failed audit can leave additional partial workspace files. It is inert: subsequent ingestion and checkpoints always create
their own fresh scratch directories (`<run_id>-<uuid4>`) and verify private
ACLs on every open without scanning, adopting, or reusing pre-existing scratch
directories, so a leftover historical-audit directory cannot alter later
ingestion, checkpoint, backup, or restore behavior. If no other audit is in
flight, you may delete stale `historical-audit-*` directories yourself after
verifying they are inside the intended scratch root; automatic deletion is not
performed.

### 6. Native checkpoint rollback limitations

Native `M4_V2` checkpoints are not rolled back automatically. Restoring a
database backup restores the checkpoint state captured in that snapshot
(including its mask order and digest) but does not recreate or replay the
business data that arrived after the snapshot was taken. Raw CSV archives are
the immutable audit input: to move past a restored checkpoint you must re-run
ETL from the archived raw files, and re-verified checkpoints may legitimately
differ if inputs or order changed. Restoring older evidence over newer
operational data is an operator decision; the toolkit never performs it
automatically and never mutates checkpoint rows in place.

### 7. Historical subprocess limits (defaults)

The active recovery wrapper invokes authenticated historical ETL with bounded
limits. The policy lives in the wrapper, not the preserved P0-B implementation:

| Limit | Value |
| --- | --- |
| Checkpoint IDs per subprocess batch | 128 |
| Actual rows per child batch | 5,000 default; explicit ceiling 100,000 |
| Maximum serialized logical record | 64 KiB |
| Subprocess wall-clock timeout | 180 seconds default; explicit ceiling 1,800 |
| Separate OS memory cap | none (relies on the row, record-size, and timeout bounds) |

Only the actual-row allowance and child timeout are explicitly configurable
through the scoped policy described below; all other boundaries remain intact.

### 8. Multi-batch (>128 IDs) caveat

Splitting a checkpoint inventory into more than one 128-ID subprocess batch is currently covered
only by **mocked-boundary verification** — tests that force batch boundaries and
assert the split/merge contract. There is no real multi-batch subprocess proof
with an actual inventory exceeding 128 checkpoint IDs executed end-to-end through
the subprocess harness. Treat >128-ID historical inventories as supported by contract but
not yet demonstrated at full scale.

### 9. Current native logic digest

`cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3`

Verify after every D3 change with `tests/sqlite_storage/test_native_identity.py`
and compare the recomputed logic digest and every input-file hash against the
saved approved baseline above. Regenerating a digest alone does not establish
preservation. Any mismatch requires stopping for review.

### 10. No automatic unfinished historical-run recovery

Normal workers never automatically recover an unfinished historical run.
`SQLiteWorker.recover` and the native ETL pipeline operate only on native
checkpoints and never touch historical-logic evidence; the
`recovery.historical_v1` wrapper itself is deliberately audit-only —
`inspect_copy` and `audit_selected_runs` document that a successful audit is
"not ... authorization to recover unfinished runs". Recovering an unfinished
historical run therefore requires an explicit, operator-initiated action
against a quiescent disposable copy using the preserved P0-B implementation
under its own authenticated runtime — never through a background task, watcher
path, or startup hook of the native application. Unfinished historical runs
wait for that verifier-backed operator decision.

## D3-4 — final mixed-history lifecycle acceptance (isolated development only)

D3-4 acceptance verification proves the complete incremental SQLite lifecycle:
1. Authentic historical run (Month 1) preserved alongside native runs (Month 2).
2. Pre-backup consistency across all 12 business tables and 20 executive KPIs.
3. Mixed-history backup and restore via `HistoricalAudit` preserving row state,
   identities, DQ fingerprints, archive registrations, and AI history.
4. Month 3 native append-only intake against the restored database.
5. Idempotent duplicate rejection on supported intake path (`SQLiteIngestionService.process`)
   without business-record duplicate inflation.
6. Post-restore recalculation of all 20 KPIs confirming data integrity.

Operator reminders and production-scale limitations:
- **Default row limit**: The historical wrapper resolves `max_source_rows=5000` by default; `HistoricalAudit` holds no limit fields.
  Production historical archives (~100K rows) will fail closed during preflight.
  Verification at 100K scale requires separate approval and explicit `max_source_rows=100000`.
- **Subprocess timeout**: The child timeout defaults to 180 seconds; explicit policy allows at most 1,800 seconds.
- **Multi-batch caveat**: Inventories exceeding 128 checkpoint IDs remain verified at mocked boundaries only.
- **Production deployment**: Gated; no production deployment or PostgreSQL removal without separate review and approval.

## Scoped historical audit policy — 2026-11-02

`historical_v1.historical_audit_policy` supplies explicit limits to synchronous
`create_backup`, `restore_backup`, `audit_recovery`, `audit_selected_runs` and
`inspect_copy` calls made inside the scope. `HistoricalAudit` still holds only
the authenticated source root and interpreter; it has no limit fields.
`backup.py`, native identity inputs, the trusted historical profile and original
historical validators are unchanged by this policy.

| Policy field | No scope / omitted argument | Explicit approved ceiling |
| --- | ---: | ---: |
| `max_source_rows` | 5,000 actual CSV records | 100,000 records |
| `subprocess_timeout` | 180 seconds | 1,800 seconds |

Rows must be an integer, and timeout must be a finite integer or float. Zero,
negative values, booleans, nulls, other types, and values above the ceilings fail
before dispatch. No operation automatically raises a limit or retries a failure.
Direct `inspect_copy` / `audit_selected_runs` keyword arguments take precedence
per field over the active scope; omitted fields inherit the scope, then defaults.
An explicit default value overrides a scope just like any other explicit value.
Nested scopes inherit omitted fields and restore prior settings on exit or an
exception. The immutable policy is held in a `ContextVar`: independent threads
and tasks do not leak changes. A task/copied context inherits its creation
context and retains that copy; entering a scope in one thread does not configure
another thread. Surround the synchronous calls in the context doing the work.
No environment variable, CLI switch, persisted configuration or global mutable
setting selects this policy.

Operator example, after obtaining workload authorization and preparing separate
private backup, archive, database and scratch roots:

```python
from supply_chain_analytics.recovery.historical_v1 import historical_audit_policy
from supply_chain_analytics.sqlite_ops.backup import create_backup, restore_backup

# Illustrative small-fixture limits; choose limits only for an approved workload.
with historical_audit_policy(max_source_rows=30, subprocess_timeout=300):
    # worker must already hold its worker lease; stop writers before restore.
    artifact = create_backup(worker, backup_root, historical=historical)
    restored = restore_backup(
        artifact.directory, new_target_store, target_settings, historical=historical,
    )
```

The scope reaches the backup audit, restore's pre-copy audit, and restore's
post-copy target audit without changing the identity-sensitive backup module.
Native-only audits do not dispatch a historical child and are unaffected.
The backup/restore `timeout=` parameter remains the separate SQLite snapshot-copy
limit (default 30 seconds); it does not set the historical child deadline.

The row budget is the **sum of actual CSV records for selected runs per child
invocation**, including accepted, quarantined and duplicate source records. It is
not a per-file allowance, a stored-count allowance, a batch-processing chunk size,
or an operation-wide cap. Exact boundaries succeed only if every validator
passes; boundary-plus-one fails closed before reconstruction. The 64-KiB logical
record bound, archive hashing, identity/settings checks, accepted/DQ fingerprints
and full business reconciliation remain mandatory. Unselected archive bytes and
global consistency are still checked.

The dispatcher still groups at most `MAX_SELECTED_RUNS = 128` IDs per child. A
single run cannot be split to evade a row limit; the sum for each fixed ID batch
must fit. Two 100K runs in the same batch exceed the 100K ceiling and fail closed.
The wrapper does not adapt batches by row count or automatically retry smaller
batches. More than 128 real historical IDs remain unverified end to end; existing
mocked-boundary tests establish only the ID split/reconciliation contract.
Multiple child batches each receive the policy, so total operation work may
exceed one child's budget/deadline. Restore audits history twice in addition to
the earlier backup audit. Global archive checks can repeat across batches.

**Explicit 100K workload authorization remains required.** Dispatch-only ceiling
tests and tiny 15/30-row boundaries provide no 100K throughput, memory, disk,
crash-recovery, or timeout guarantee. The default 180-second deadline and approved
maximum 1,800 seconds bound each child, not the whole operation, parent native
audits, snapshot copying, or process startup/cleanup. There is no separate OS
memory cap or automatic resource tuning. A larger row allowance does not relax
CSV, provenance or recovery validators. Windows execution remains unverified here.

Keep historical recovery offline and restricted to quiescent disposable copies
with the protected P0-B source/runtime. Unknown identities and ordinary native
worker attempts to recover historical checkpoints still fail closed. Restore
only into new private storage; preserve immutable archives and do not replace
existing targets. Backup validity requires its complete verified manifest. Crash
remnants require the existing ownership-checked, operator-controlled cleanup
procedure; native checkpoint rollback, unfinished historical recovery and any
post-load replay/transfer plan still require separate review. This change does
not authorize production deployment, PostgreSQL removal, commits or pushes.

