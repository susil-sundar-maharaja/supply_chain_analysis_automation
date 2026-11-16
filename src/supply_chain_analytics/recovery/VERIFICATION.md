# P0 historical recovery scale compatibility — 2026-11-02

Status: **READY for review and separately authorized 100K acceptance of one child
batch totaling at most 100,000 actual source records.** No 100K workload was run.
Multiple large runs whose fixed 128-ID batch exceeds that total remain unsupported
and fail closed; this stage does not approve a batching redesign or production use.

## Approved changes and policy

Only these eight files changed in the isolated development copy:

- `src/supply_chain_analytics/recovery/historical_v1.py`
- `tests/sqlite_storage/test_historical_recovery_v1.py`
- `tests/sqlite_storage/test_historical_selected_v1.py`
- `tests/sqlite_storage/test_mixed_backup.py`
- `tests/sqlite_storage/test_mixed_lifecycle_acceptance.py`
- `src/supply_chain_analytics/recovery/README.md`
- `src/supply_chain_analytics/recovery/VERIFICATION.md`
- `README.md`

The sole application change is in `historical_v1.py`: immutable ContextVar state,
`historical_audit_policy`, validated limit resolution, optional per-call child
timeout, row allowance in the existing child request and timeout in
`subprocess.run`. Defaults remain 5,000 actual rows / 180 seconds. Explicit
ceilings are 100,000 rows / 1,800 seconds. Explicit call arguments override the
scope per field; omitted fields inherit the scope, then defaults. Zero, negatives,
booleans, nulls, invalid types, nonfinite timeout values and excesses fail before
dispatch. Nested scopes, exceptions, copied contexts, concurrent asyncio tasks
and threads are tested. No retries, environment settings or adaptive limits were
introduced. Copied/task contexts retain their inherited policy as documented.

Real 15/30-row fixtures prove exact and aggregate boundaries, plus-one refusal,
actual records over false stored counts, approved-policy mixed backup, both
restore audits, failure cleanup and unaffected native-only backup/restore. The
D3-4 lifecycle now independently checks all 20 values and their components from
hand arithmetic before backup, after restore and after Month 3; a captured
before-duplicate bundle and all business/evidence/checkpoint/file/AI rows are
compared with actual post-intake state.

Documentation distinguishes the active wrapper from frozen historical source,
corrects the timeout/constant names, aggregate counting/error descriptions,
nonexistent identity-test filenames, the artifact.directory restore example,
startup import description, and the difference between an existing target path
and an allowed empty private parent directory. Earlier stage reports below are
historical; this section controls current policy status.

## Final focused regression

| Suite | Passed | Failed/errors | Skipped | Time |
| --- | ---: | ---: | ---: | ---: |
| Historical full/selected audits, corruption, scope and boundaries | 127 | 0 | 0 | 375.80s |
| Mixed backup/restore, three-month lifecycle and recovery safeguards | 39 | 0 | 0 | 435.03s |
| Native identity and all twenty KPI contracts | 148 | 0 | 0 | 81.41s |
| Total | 314 | 0 | 0 | — |

The P0-C production-copy/100K opt-in test was explicitly deselected. No protected
sample workload, broad full suite, network/provider dispatch or PostgreSQL
connection ran. These durations are test evidence, not scale benchmarks.

Exact final commands:

```bash
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-historical-policy-20261102/regression-historical-final --junitxml=/home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence/regression-historical.xml tests/sqlite_storage/test_historical_recovery_v1.py tests/sqlite_storage/test_historical_selected_v1.py -k 'not p0_c_restored_copy'
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-historical-policy-20261102/regression-mixed --junitxml=/home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence/regression-mixed.xml tests/sqlite_storage/test_mixed_backup.py tests/sqlite_storage/test_mixed_lifecycle_acceptance.py tests/sqlite_storage/test_recovery_safeguards.py
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-historical-policy-20261102/regression-native-kpi --junitxml=/home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence/regression-native-kpi.xml tests/sqlite_storage/test_native_identity.py tests/sqlite_storage/test_kpi.py
```

Evidence directory: `/home/susil/.codex/visualizations/2026/11/02/01a19b80-d866-7b50-baf9-9ca375a5ffc1/audit-policy-evidence`.
JUnit: `regression-historical.xml`, `regression-mixed.xml`,
`regression-native-kpi.xml`; matching `.imports.json` files record module origins.
`commands.txt` and `command-*.json` retain all exact attempts. `results.json`
summarizes the final run. The test harness enforces private newly created files
(umask 077), SQLite paths strictly beneath
`/home/susil/sca-historical-policy-20261102`, isolated imports, network/driver/paid
provider blocks, and child SQLite audit hooks. `guard-selftest.json` confirms
network, PostgreSQL, provider imports and non-disposable SQLite are denied before
access. No security function or authenticated source was relaxed.

Earlier diagnostic attempts are retained transparently: the first integration
attempt had nine fixture-setup errors because the visualization path's ancestors
were group-writable. A secure-root attempt passed eight tests and found one
native fixture file created with non-private default permissions. Moving storage
to the new private home directory and setting the harness umask to 077 resolved
those harness issues. The first regression also found a missing-interpreter test
intercepted by the harness executable-name assertion (126 historical tests passed).
The harness now permits the real OS missing-file error before any execution; the
entire historical suite was rerun. Its original JUnit is retained as
`regression-historical-initial.xml`. The final suites above have no failures/errors/skips.
The separate policy-unit run passed 34 tests and the corrected native/historical
preflight passed two tests; they are not added again to the final 314 count.

## Identity and safety

Before editing, the recomputed native logic digest was compared with the saved
D3-4 approved baseline, not accepted by regeneration alone:
`cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3`.
All 24 native source inputs are compared byte-for-byte with the pre-edit manifest.
`backup.py` retains SHA-256
`96ad64d8fa2920a5661ab24c6765c6df832912810f8b195844b6dc2e90d0ea5b`;
`native_identity.py`, schema and migrations remain unchanged. Historical profile
SHA-256 remains `3ea0dcbeb56356deddb021f362f29eaf6e55b300d4f00df75bcd592acb998e87`
and logic remains `e8463249e85cfa5a53722d3d18418e5976e9216a69d754fb069da6c13366d5d3`.
`validator-preservation.json` records unchanged original require/profile,
source/runtime authentication, CSV counting, selection and child/per-run audit
function text. Real-child tests still verify all 81 trusted source files and the
preserved runtime. Global source, settings, archive, fingerprints, reconciliation,
128-ID selection and fail-closed validators remain intact.

`before.json` / `after.json` retain hashes for the entire development tree,
24 native inputs, 197 live source/test/docs/config/scripts/migration files,
launchers, live Git status/HEAD, and 19,035 preserved P0-B/P0-C recovery-asset
entries. Existing P0-C images are byte-hashed only, never opened as test databases.
No production storage was connected to. The live checkout was already dirty;
its files and Git status must match the saved before-state. Only the eight
approved development files may differ. No deployment, dependency change, schema
change, PostgreSQL removal, commit or push occurred. MEMORY.md remains unchanged.

## Remaining operational gates

100K authorization and controlled acceptance remain separate. The approved
1,800-second maximum gives no throughput or RAM/disk guarantee, no whole-operation
deadline, and no OS memory cap. Restore repeats historical auditing twice; global
archive checks repeat across fixed batches. A single run cannot be split across
child requests, and a fixed selected-ID batch above 100,000 total records cannot
pass by increasing this policy. Real >128-ID multi-batch execution and Windows
remain unverified. Preserve quiescent disposable inputs, protected historical
runtime, separate immutable archives, new-only restore targets, operator-reviewed
crash-remnant cleanup and existing rollback/unfinished-history restrictions.

Stop after this small-fixture stage. No 100K workload, deployment or PostgreSQL
removal is authorized by these results.

---

# P0-D3-4 completion verification — 2026-11-02

Status: **READY FOR REVIEW** within the isolated D3-4 scope. Production deployment
and PostgreSQL removal remain separately gated. Earlier D3-3, D3-1, and D1 reports
are retained below as historical evidence.

## Scope and changes

D3-4 implements and verifies the complete three-month incremental SQLite lifecycle
across historical and native checkpoints, backup, restore, new ingestion, idempotency,
and executive KPI calculation using small disposable fixtures only.
Application source code and migrations remain completely unchanged.
`sqlite_ops/backup.py` remains unchanged from D3-2 (sha256 `96ad64d8fa2920a5661ab24c6765c6df832912810f8b195844b6dc2e90d0ea5b`).

Changes in this stage:
1. `tests/sqlite_storage/test_mixed_lifecycle_acceptance.py`:
   - New acceptance test suite implementing an end-to-end 3-month incremental lifecycle scenario and 5 negative safety checks.
   - Month 1 (Historical): authentic historical checkpoint from frozen P0-B fixture, verified completed run state (`COMPLETED`), preserved run ID, identity (`m4-v2:e8463249...`), archive, and DQ evidence (313 Pandera events, 1 quarantine).
   - Month 2 (Native): ingested new-key records via `SQLiteIngestionService.process` and `SQLiteWorker.process`, verified loading, verified Month 1 records preserved, added nonempty offline AI-history record (`SUCCEEDED`).
   - Pre-backup Check: verified all 12 business tables populated, verified checkpoint identities and run states, verified archive and DQ fingerprints, calculated all 20 executive KPIs with exact/defensible values (22 date-eligible shipments, OTIF=100%, In-Full=100%, Damage=0%).
   - Backup and Restore: created mixed-history backup with authenticated `HistoricalAudit`, restored into fresh target directory, verified complete row-state preservation across all tables (`all_state(target) == state_pre`), verified historical and native checkpoint hashes, DQ and archive consistency, verified nonempty AI history preserved.
   - Month 3 (After Restore): ingested genuinely new-key month through `SQLiteWorker` against the restored DB, verified run completed, verified Months 1 and 2 unchanged, verified business records appended (total shipments 36, checkpoints 3).
   - Idempotency: attempted duplicate intake of Month 3 archive using `SQLiteIngestionService.process`, verified status `DUPLICATE`, verified inbox copy deleted, verified worker refusal with `ETLRecoveryError("Run state needs manual review")`, verified 0 duplicate business rows across all 12 tables, preserved checkpoint rules.
   - Post-restore KPI Check: recalculated all 20 KPIs, verified 3-month totals (33 date-eligible, 36 in-full, OTIF=100%), verified historical data intact via date-scoped query (Month 1: 11 date-eligible, 12 in-full), verified 0 duplicate-driven inflation.
   - Negative Safety Checks: verified missing historical verifier fails closed (`Historical verifier configuration required`), unknown checkpoint identity rejected (`Native transformation source or runtime differs`), normal native worker rejects historical recovery (`Native transformation source or runtime differs`), corrupt backup checksum refused (`Backup checksum differs`), existing restore target never overwritten (`Restore never replaces an existing database`).
2. `src/supply_chain_analytics/recovery/README.md`:
   - Added D3-4 lifecycle acceptance notes and reaffirmed production-scale limitations.
3. `src/supply_chain_analytics/recovery/VERIFICATION.md`:
   - Recorded D3-4 results, exact commands, JUnit XML evidence, production compatibility review, and preservation checks.

## Completed results

| Check | Passed | Failed/errors | Skipped | Time |
| --- | ---: | ---: | ---: | ---: |
| Focused lifecycle acceptance (`test_mixed_lifecycle_acceptance.py`) | 6 | 0 | 0 | 70.40s |
| Mixed backup regression (`test_mixed_backup.py`) | 26 | 0 | 0 | 241.95s |
| Recovery safeguards regression (`test_recovery_safeguards.py`) | 4 | 0 | 0 | 102.01s |
| Native identity regression (`test_native_identity.py`) | 86 | 0 | 0 | 81.53s |
| KPI regression (`test_kpi.py`) | 62 | 0 | 0 | 10.32s |
| Selected historical regression (`test_historical_selected_v1.py`) | 46 | 0 | 0 | 241.31s |
| Total | 230 | 0 | 0 | 747.53s |

All 230 tests passed with 0 failures, 0 errors, and 0 skips.
No 100K processing, benchmark, or unapproved full suite was run.

## Exact commands and execution boundary

Commands were executed in the isolated development copy using the guarded offline runner
under `/home/susil/sca-d34-lifecycle/runner.py`. The runner enforces:
- `PYTHONPATH` points exclusively to isolated dev tree `src/` and root.
- Network sockets, PostgreSQL drivers (`psycopg`, `psycopg_binary`), and SQLAlchemy engine connections are blocked.
- SQLite connections are restricted strictly to disposable paths under `/home/susil/sca-d34-lifecycle`.
- Module origins are validated against the development copy via `IsolatedImports` meta path hook.

```bash
# Focused D3-4 mixed-history lifecycle acceptance
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d34-lifecycle/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d34-lifecycle/basetemp --junitxml=/home/susil/sca-d34-lifecycle/d3-4-lifecycle.xml tests/sqlite_storage/test_mixed_lifecycle_acceptance.py

# Mixed backup regression
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d34-lifecycle/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d34-lifecycle/basetemp_reg --junitxml=/home/susil/sca-d34-lifecycle/d3-4-reg-backup.xml tests/sqlite_storage/test_mixed_backup.py

# Recovery safeguards regression
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d34-lifecycle/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d34-lifecycle/basetemp_safeguards --junitxml=/home/susil/sca-d34-lifecycle/d3-4-safeguards.xml tests/sqlite_storage/test_recovery_safeguards.py

# Native identity regression
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d34-lifecycle/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d34-lifecycle/basetemp_native --junitxml=/home/susil/sca-d34-lifecycle/d3-4-native.xml tests/sqlite_storage/test_native_identity.py

# Executive KPI regression
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d34-lifecycle/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d34-lifecycle/basetemp_kpi --junitxml=/home/susil/sca-d34-lifecycle/d3-4-kpi.xml tests/sqlite_storage/test_kpi.py

# Selected historical regression
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d34-lifecycle/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d34-lifecycle/basetemp_selected --junitxml=/home/susil/sca-d34-lifecycle/d3-4-selected.xml tests/sqlite_storage/test_historical_selected_v1.py
```

Retained machine-generated evidence:
- `/home/susil/sca-d34-lifecycle/d3-4-lifecycle.xml`
- `/home/susil/sca-d34-lifecycle/d3-4-lifecycle.imports.json`
- `/home/susil/sca-d34-lifecycle/d3-4-reg-backup.xml`
- `/home/susil/sca-d34-lifecycle/d3-4-reg-backup.imports.json`
- `/home/susil/sca-d34-lifecycle/d3-4-safeguards.xml`
- `/home/susil/sca-d34-lifecycle/d3-4-safeguards.imports.json`
- `/home/susil/sca-d34-lifecycle/d3-4-native.xml`
- `/home/susil/sca-d34-lifecycle/d3-4-native.imports.json`
- `/home/susil/sca-d34-lifecycle/d3-4-kpi.xml`
- `/home/susil/sca-d34-lifecycle/d3-4-kpi.imports.json`
- `/home/susil/sca-d34-lifecycle/d3-4-selected.xml`
- `/home/susil/sca-d34-lifecycle/d3-4-selected.imports.json`

## Production compatibility review (Step 5)

1. **Existing historical archive sizes exceed configured default limit**:
   - The historical verifier defaults to `max_source_rows = 5000` (`DEFAULT_MAX_SOURCE_ROWS`).
   - Production historical archives contain ~100,000 source records (~20x the default limit).
   - Therefore, production historical archives cannot be verified or restored using the default configuration.

2. **Expected fail-closed behavior**:
   - In the active `historical_v1.py` wrapper, `_count_archive_records` performs the streaming strict CSV preflight before the original historical reconstruction validators, counting up to the remaining aggregate budget plus one.
   - When the actual CSV record count exceeds the remaining budget, preflight raises `HistoricalRecoveryError: Actual archive exceeds explicit source-row limit`. Quoted newlines do not add source records; stored counts cannot bypass the guard.
   - The operation fails closed safely: no partial reconstruction, no temp staging, and no target database mutation occurs.

3. **Separate approval required for bounded 100K historical verification**:
   - Auditing a full ~100K historical run requires an explicitly approved `max_source_rows = 100000` policy. The budget sums selected runs per child invocation, so two such runs in one fixed ID batch exceed the ceiling.
   - This requires separate milestone approval and dedicated workload authorization; small-fixture acceptance does not constitute authorization or verification for the 100K workload.

4. **Historical subprocess deadline**:
   - At D3-4 closeout the historical wrapper used a fixed 180-second timeout; the scoped-policy stage now retains `DEFAULT_SUBPROCESS_TIMEOUT = 180` and permits an explicit approved `subprocess_timeout` up to 1,800 seconds.
   - Reconstructing and auditing ~100K historical records (including CSV preflight, SHA-256 fingerprinting, Pandera validation, 12 business tables reconciliation, and SQLite mode=ro snapshot replay) carries significant runtime risk under resource constraints. If a child exceeds its resolved deadline it is terminated and fails closed. This deadline does not bound the parent or the entire backup/restore operation.

5. **Repeated full-history audit cost**:
   - Every mixed-history backup (`create_backup`) and restore (`restore_backup`) audits all referenced historical checkpoints.
   - At production scale (~100K rows), each backup and restore incurs an $O(N_{hist})$ full historical audit cost via subprocess execution. This repeated overhead must be considered in operational planning before enabling automated high-frequency backups.

6. **128-ID batching limitation**:
   - The historical verifier batches checkpoint IDs in chunks of at most 128 IDs (`MAX_SELECTED_RUNS = 128`).
   - Multi-batch historical execution (>128 checkpoint IDs) has been verified only via mocked boundary tests (`test_bounded_batch_boundary_above_128`), not through an end-to-end multi-batch subprocess execution with >128 actual checkpoint IDs.

## Safety and preservation checks (Step 7)

- All 24 native logic files accounted for and unchanged (`LOGIC_FILES` in `native_identity.py`).
- Native logic digest verified: `cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3`.
- Historical profile logic SHA verified: `e8463249e85cfa5a53722d3d18418e5976e9216a69d754fb069da6c13366d5d3`.
- Historical verifier `historical_v1.py` and profile `historical_v1_profile.json` unchanged.
- Application source `sqlite_ops/backup.py` unchanged from D3-2 (`96ad64d8fa2920a5661ab24c6765c6df832912810f8b195844b6dc2e90d0ea5b`).
- No D3-4 changes were intended for the live checkout (`/home/susil/Projects/supply_chain_analysis_automation`). The live checkout contains pre-existing uncommitted changes; stage preservation must be measured against a saved before-state, not claimed as a clean Git status.
- Desktop launchers untouched.
- Production databases and production SQLite never accessed.
- PostgreSQL removal remains unstarted and deferred.

# P0-D3-3 completion verification — 2026-11-01

Status: **READY FOR REVIEW** within the isolated D3-3 scope. Production deployment
and D3-4 remain separately gated. Earlier D3-1 and D1 reports are retained below as
historical evidence.

## Scope and changes

D3-3 completes recovery-safeguard documentation and focused interruption/restart
verification without changing application source code. Application source
`sqlite_ops/backup.py` remains unchanged from D3-2.

Changes in this stage:
1. `tests/sqlite_storage/test_recovery_safeguards.py`:
   - Fixed journal-mode mismatch in `test_missing_historical_verifier_fails_closed_without_partial_restore`
     by saving pre-worker baseline state prior to WAL transition and verifying target against both
     baseline state and WAL-aware store.
   - Enforced exclusive imports from the verified isolated development copy root
     (`DEV = Path(__file__).resolve().parents[2]`) in `child()` via explicit `PYTHONPATH`
     and verified child module origin against `dev_root`.
   - Expanded `test_missing_historical_verifier_fails_closed_without_partial_restore` to test
     genuinely mixed history containing both completed historical and native checkpoints.
   - Guarded child process termination and cleanup with timeout handling and SIGKILL targeted
     strictly to test-owned subprocess PIDs.
2. `src/supply_chain_analytics/recovery/README.md`:
   - Added D3-3 operator documentation covering items 1–10: HistoricalAudit configuration,
     fail-closed missing verifier, interrupted backup recovery, interrupted restore recovery,
     inert historical scratch behavior, rollback limitations, subprocess bounds, >128 batching
     mocked boundary caveat, native logic digest, and normal worker recovery rules.
3. `README.md`:
   - Added operator guidance paragraph under SQLite operations for mixed-history stores (D3-3).
4. `src/supply_chain_analytics/recovery/VERIFICATION.md`:
   - Recorded exact commands, outcomes, JUnit XML evidence, and preservation checks.

## Completed results

| Check | Passed | Failed/errors | Skipped | Time |
| --- | ---: | ---: | ---: | ---: |
| Focused recovery safeguards (`test_recovery_safeguards.py`) | 4 | 0 | 0 | 73.79s |
| Bounded regressions (`test_mixed_backup.py`, `test_historical_selected_v1.py`, `test_historical_recovery_v1.py`, `test_native_identity.py`) | 200 | 0 | 1 | 527.91s |
| Total | 204 | 0 | 1 | 601.70s |

The 1 skipped test is the opt-in `test_historical_recovery_v1.py:test_tampered_or_untrusted_p0_c_copy_fails_closed`,
which requires explicit external P0-C environment evidence and was safely skipped.
No 100K processing, benchmark, or unapproved full suite was run.

Test breakdown:
- `tests.sqlite_storage.test_recovery_safeguards`: 4 passed (interrupted backup, interrupted restore, missing historical verifier, leftover scratch safety).
- `tests.sqlite_storage.test_mixed_backup`: 26 passed (roundtrip preservation, corruption refusal and cleanup, historical failures, restore post-copy cleanup, native digest rejection, bounded >128 batch boundary).
- `tests.sqlite_storage.test_historical_selected_v1`: 46 passed.
- `tests.sqlite_storage.test_historical_recovery_v1`: 97 passed, 1 skipped.
- `tests.sqlite_storage.test_native_identity`: 31 passed.

## Exact commands and execution boundary

Commands were executed in the isolated development copy using the guarded offline runner
under `/home/susil/sca-d33-f3aec0ac/runner.py`. The runner enforces:
- `PYTHONPATH` points exclusively to isolated dev tree `src/` and root.
- Network sockets, PostgreSQL drivers (`psycopg`, `psycopg_binary`), and SQLAlchemy engine connections are blocked.
- SQLite connections are restricted strictly to disposable paths under `/home/susil/sca-d33-f3aec0ac`.
- Module origins are validated against the development copy via `IsolatedImports` meta path hook.

```bash
# Focused D3-3 recovery safeguards tests
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d33-f3aec0ac/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d33-f3aec0ac/basetemp --junitxml=/home/susil/sca-d33-f3aec0ac/d3-3-focused.xml tests/sqlite_storage/test_recovery_safeguards.py

# Bounded regression suite
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /home/susil/sca-d33-f3aec0ac/runner.py -q -p no:cacheprovider --basetemp=/home/susil/sca-d33-f3aec0ac/basetemp_reg --junitxml=/home/susil/sca-d33-f3aec0ac/d3-3-regression.xml tests/sqlite_storage/test_mixed_backup.py tests/sqlite_storage/test_historical_selected_v1.py tests/sqlite_storage/test_historical_recovery_v1.py tests/sqlite_storage/test_native_identity.py
```

Retained machine-generated evidence:
- `/home/susil/sca-d33-f3aec0ac/d3-3-focused.xml`
- `/home/susil/sca-d33-f3aec0ac/d3-3-focused.imports.json`
- `/home/susil/sca-d33-f3aec0ac/d3-3-regression.xml`
- `/home/susil/sca-d33-f3aec0ac/d3-3-regression.imports.json`

## Crash and restart verification evidence

1. **Interrupted backup**:
   - Subprocess killed with SIGKILL at `pause()` after snapshot copy and audit, before manifest write.
   - Verified that the resulting orphan backup directory contains `database/snapshot.sqlite` but neither `manifest.json` nor `manifest.pending`.
   - Verified `restore_backup` on the orphan directory fails closed.
   - Verified a fresh `create_backup` succeeds with a distinct UUID directory and can be restored cleanly, while the orphan is preserved for operator forensic review without automatic deletion.

2. **Interrupted restore**:
   - Subprocess killed with SIGKILL at `pause()` after exclusive destination file creation, before snapshot bytes are transferred.
   - Verified destination file is left as an incomplete 0-byte file.
   - Verified subsequent restore attempt is refused (`'Restore never replaces an existing database'`).
   - Verified operator cleanup (removing only the incomplete database files) permits clean retry, and restored database matches pre-backup state.

3. **Missing historical verifier during restore**:
   - Genuinely mixed-history store (1 completed historical checkpoint + 1 native checkpoint).
   - Restore with `historical=None` fails closed with `'Historical verifier configuration required'`.
   - Verified no partial or accepted destination files remain.
   - Verified retry with configured `HistoricalAudit` succeeds and reconciles all 2 checkpoints.

4. **Leftover historical scratch safety**:
   - Simulated leftover `historical-audit-<uuid>` directory in scratch root with foreign sqlite payload.
   - Native ingestion, checkpointing, and backup/restore executed without adopting, scanning, or altering the leftover directory.

## Safety and preservation checks

- Application source `sqlite_ops/backup.py` unchanged from D3-2 (sha256 `96ad64d8fa2920a5661ab24c6765c6df832912810f8b195844b6dc2e90d0ea5b`).
- Native logic digest verified: `cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3`.
- Historical verifier `historical_v1.py` and profile `historical_v1_profile.json` unchanged.
- No D3-4 changes were intended for the live checkout (`/home/susil/Projects/supply_chain_analysis_automation`). The live checkout contains pre-existing uncommitted changes; stage preservation must be measured against a saved before-state, not claimed as a clean Git status.
- Desktop launchers untouched.
- Production databases untouched.

## Remaining limitations

- Multi-batch historical recovery (>128 IDs) is verified at contract/mocked boundaries only; full-scale multi-batch subprocess execution remains unverified.
- Full 100K reconstruction and PostgreSQL removal remain pending future milestones.
- Unfinished historical runs require explicit operator-directed recovery using preserved P0-B tooling; normal workers never recover historical checkpoints automatically.

# P0-D3-1 completion verification — 2026-11-01

Status: **READY FOR REVIEW** within the isolated D3-1 scope. D3-2 and production
deployment remain separately gated. The earlier D1 report is retained below as
historical evidence; its stage-local pending statements are not current status.

## Scope and changes

The existing implementation and corrected fixture were verified without changing
application or test code. This completion stage updates only this report and a
verification reference in recovery/README.md. The complete D3-1 delta consists of
historical_v1.py, recovery/README.md, this report, and the new
tests/sqlite_storage/test_historical_selected_v1.py. All unrelated D2 work remains.

The initial interrupted-stage probe recorded 19 passes and a UUID fixture failure:
master tables use first_seen_run_id/last_seen_run_id rather than ingestion_run_id.
That previously corrected fixture now passes. No additional fix was required.
The earlier corrected-suite/regression interruptions are not counted as passes.
The earlier separate read-only pass is superseded by this complete focused run.

## Completed results

| Check | Passed | Failed/errors | Skipped |
| --- | ---: | ---: | ---: |
| Corrected selected-run suite | 46 | 0 | 0 |
| D1/checkpoint/backup/native regressions | 85 | 0 | 0 |
| Total | 131 | 0 | 0 |

The opt-in P0-C database test was explicitly deselected, not skipped or executed.
No 100K processing, benchmark or full-suite run occurred. Test groups:

- `tests.etl.test_batch_checkpoint`: 8 passed.
- `tests.etl.test_checkpoint`: 10 passed.
- `tests.sqlite_storage.test_historical_recovery_v1`: 42 passed.
- `tests.sqlite_storage.test_historical_selected_v1`: 46 passed.
- `tests.sqlite_storage.test_native_identity`: 14 passed.
- `tests.sqlite_storage.test_reliability`: 11 passed.

## Exact commands and execution boundary

Commands were run from the isolated development copy. The preserved venv is used
without dependency changes. The harness blocks network, PostgreSQL dispatch and
non-disposable parent SQLite connections; application/test imports are checked
against the development copy. Historical subprocesses separately authenticate
their preserved source/runtime and enforce their own offline/read-only boundary.
Pytest plugin autoload and bytecode/cache writes are disabled.

The existing D2 runner's handcrafted seed approach is reused for legacy checkpoint
tests: one row from tests/sqlite_fixture_rows.py is written to private test storage
and the test conftest SAMPLE_PATH is redirected there. The protected sample CSV
is absent from this isolated copy and is neither copied nor read. Application
validators and test assertions are not replaced.

```text
cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /tmp/sca_d3_completion.py -q -p no:cacheprovider --basetemp=/home/susil/sca-p0-d3-1-completion-20261101/selected --junitxml=/home/susil/sca-p0-d3-1-completion-20261101/selected.xml tests/sqlite_storage/test_historical_selected_v1.py

cd /home/susil/.codex/visualizations/2026/10/31/01a190c8-8fb6-7022-95cb-fe3c70eeaf6e/p0-d2-3-development
/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python -I -B /tmp/sca_d3_completion.py -q -p no:cacheprovider --basetemp=/home/susil/sca-p0-d3-1-completion-20261101/regression --junitxml=/home/susil/sca-p0-d3-1-completion-20261101/regression.xml tests/sqlite_storage/test_historical_recovery_v1.py tests/etl/test_checkpoint.py tests/etl/test_batch_checkpoint.py tests/sqlite_storage/test_reliability.py::test_backup_open_wal_database_and_verified_new_target_restore tests/sqlite_storage/test_reliability.py::test_bad_backup_or_recovery_input_refused_without_target_creation tests/sqlite_storage/test_reliability.py::test_backup_pending_m4_recovers_after_restore_without_duplicate_evidence tests/sqlite_storage/test_reliability.py::test_worker_rejects_incompatible_v1_and_v2_without_rewriting tests/sqlite_storage/test_reliability.py::test_backup_timeout_and_restore_directory_safety tests/sqlite_storage/test_native_identity.py::test_native_domain_envelope_and_exact_run_mask_bytes tests/sqlite_storage/test_native_identity.py::test_valid_identity_rejects_wrong_run_or_mask_order tests/sqlite_storage/test_native_identity.py::test_malformed_unknown_and_historical_identities_fail_closed tests/sqlite_storage/test_native_identity.py::test_native_identity_normalizes_windows_checkout_line_endings tests/sqlite_storage/test_native_identity.py::test_native_creation_serialization_restart_loading_and_completed_replay -k 'not p0_c_restored_copy'
```

JUnit: /home/susil/sca-p0-d3-1-completion-20261101/selected.xml and regression.xml.
Exact command argv/cwd records are command-*.json in that same directory. Each
JUnit file has an adjacent .imports.json provenance inventory. The durable harness
copy is completion-runner.py under the chat's d3-1-evidence directory (the exact
executed path was /tmp/sca_d3_completion.py). Private disposable fixtures and the
one-row seed are retained under the completion directory; no old basetemp was reused.

## Validator equivalence and security evidence

Real historical fixtures use only authenticated preserved code. Mixed fixtures
append real native runs with new business keys using the isolated implementation;
stored hashes are never spoofed. One selected historical run and two selected
historical runs match the original full audit on historical-only fixtures, including
identities and actual record totals (15/30). The single-run independent expected
disposition is 12 accepted, one quarantined and two removed duplicates, with 12
shipments. Both completed and pending native checkpoints coexist with the selected
historical run in the same complete database. Native selections are rejected by
the historical verifier, and the old all-historical API still rejects mixed history.

The original audit_recovery per-run sequence remains intact: loaded runs use the
original _TrackedPipeline, _completed_replay and SQLiteBusinessLoader.load with
replay=True required; pending runs use reconstruct without business loading or
state changes. All main business/lineage tables remain visible. Global schema,
integrity, FK, archive and missing-evidence checks remain applicable.

Confirmed rejection cases include wrong UUID/mask, settings, archive bytes,
accepted fingerprint, DQ content/order, quarantine evidence, counts/state, missing
checkpoints and missing business records. Source/profile/runtime tamper tests
reject before historical application imports. Exact child-ID reconciliation rejects
missing, extra, duplicate or wrong results and partial success. Missing interpreter
and subprocess-failure handling pass; timeout handling uses deterministic injected
TimeoutExpired rather than waiting 180 seconds.

The dedicated authorizer test observes mode=ro connections, rejects any attempted
main-table writes, and successfully completes the audit with no such attempts.
Database/archive hashes remain unchanged. Pending historical runs stay TRANSFORMING
with no new business records. Scratch and TEMP staging are the only writable stores.
No normal worker executes historical pending recovery.

Selection tests reject empty/omitted/malformed/duplicate/over-limit IDs. An additional
direct boundary probe accepts 128 distinct canonical IDs and rejects 129; it does
not claim an audit of 128 runs. Actual-row limits, understated stored counts, strict
CSV/header handling and 64-KiB physical/logical-record bounds pass in focused/D1
tests. Authentication verifies 81 source/manifest files and all 68 pinned packages.

## Preservation and limitations

The pre-D3 609-file inventory is rechecked in completion-preservation.json under
the chat's d3-1-evidence directory. All live checkout files, installed launchers,
P0-B/P0-C retained artifacts and preserved historical validators in that inventory
match their original hashes. P0-C artifacts are hashed only as files; none is
opened as a test database. Production storage is excluded and never connected to.
The trusted profile SHA-256 remains
3ea0dcbeb56356deddb021f362f29eaf6e55b300d4f00df75bcd592acb998e87.
All 24 native identity source inputs match pre-D3 bytes, with the exact runtime
inventory unchanged. completion-identity.json records the fixed-run native identity
and boundary-probe evidence. No source/migration/configuration/dependency, launcher,
production data, Git commit/push/reset/cleanup or D3-2 dispatcher work occurred here.

The selected result certifies only its explicit historical IDs; it does not certify
other native checkpoints or constitute mixed backup/restore acceptance. Quiescent,
protected standalone snapshots and an operator-protected interpreter remain caller
preconditions; separate read transactions assume those inputs are unchanged.
Windows execution/portability is unverified: the exact pinned historical Linux
build cannot be substituted with Windows Python. The child timeout remains 180
seconds; this is not a 100K timing guarantee. CSV/row/run bounds and bounded ETL
workspaces are retained, but no separate OS-enforced memory cap exists. Global
archive/integrity checks still scale with the complete snapshot. Failed private
scratch may remain for diagnosis. No blocker remains for scoped D3-1 review.

Stop after D3-1. D3-2 requires separate review and approval.

---

# P0-D1 verification — 2026-10-31

Status: **READY FOR APPROVAL**. Verification is complete within the approved
P0-D1 scope. Operator review/approval remains pending; P0-D2 is not started.

## Changes in this completion stage

Modified existing P0-D1 files only:

- `historical_v1.py`: bound actual CSV records before historical reconstruction;
  compare actual and stored counts; select an explicit preserved Python executable;
  return actual audited rows and runtime prefix as evidence.
- `README.md`: preserved-runtime launch, streaming limits, fixture independence,
  exact trust assumptions and operational limitations.
- `tests/sqlite_storage/test_historical_recovery_v1.py`: generate handcrafted
  historical checkpoints in a fresh authenticated preserved interpreter; remove
  imports of active processor/schema/test helpers; add actual-count, malformed CSV,
  memory-bound and active-ETL-unavailable cases.

Created this verification report. The trusted profile and recovery `__init__.py`
remain byte-for-byte unchanged. No hashed ETL file, dependency manifest, application
configuration, migration or pre-existing unrelated file was modified.

## Fix evidence

Before `audit_recovery` can run, actual logical CSV records are streamed with a
64 KiB logical-record buffer limit and bounded physical reads. Quoted newlines
remain within one record; blank physical records are skipped. Wrong field counts,
malformed quoting, invalid headers/encoding, empty bodies, oversized records,
actual records over the requested aggregate limit, and actual/stored count
mismatches fail closed. Existing archive hashes are verified before and after
counting, and the original historical audit retains all its own checks.

Two tests understate both stored count sets to four while the archive still has
15 records. A limit of five rejects actual record six; a limit of twenty rejects
the actual/stored inconsistency. Both prove scratch was never created and the
main database bytes stayed unchanged. Neither relies on stored totals to bound
historical reconstruction.

The historical fixture now uses only authenticated preserved application modules.
The independence test makes the active processor and checkpoint modules
unavailable and sets the active backend environment to PostgreSQL. Historical
fixture creation and its full 15-row audit still succeed, with the original logic
identity. No transformation check is patched or bypassed. Test-only SQLite
constraint disabling is confined to deliberate corruption of disposable copies.

## Final focused results

| Check | Passed | Failed/errors | Skipped |
| --- | ---: | ---: | ---: |
| Historical recovery suite | 43 | 0 | 0 |
| Existing v1/v2 checkpoint compatibility | 18 | 0 | 0 |
| Selected existing backup/recovery regressions | 11 | 0 | 0 |
| Total | 72 | 0 | 0 |

The regression invocation deselected 16 unrelated reliability cases. No broad
suite, benchmark, production ingestion, or 100K reconstruction was run.

Historical suite command, with the three preserved-input environment variables
specified in README (the Python variable defaults to the preserved executable):

```text
.venv/bin/python -B -m pytest -q -p no:cacheprovider --basetemp=/home/susil/Projects/supply_chain_analysis_automation/.p0_d1_verification/completion/probe tests/sqlite_storage/test_historical_recovery_v1.py -x
```

Regression command:

```text
.venv/bin/python -B -m pytest -q -p no:cacheprovider --basetemp=/home/susil/Projects/supply_chain_analysis_automation/.p0_d1_verification/completion/regression --junitxml=/home/susil/Projects/supply_chain_analysis_automation/.p0_d1_verification/completion/regression.xml tests/etl/test_checkpoint.py tests/etl/test_batch_checkpoint.py tests/sqlite_storage/test_reliability.py -k 'not test_reliability or backup_open_wal or bad_backup_or_recovery or backup_pending_m4 or worker_rejects_incompatible or backup_timeout'
```

Use new basetemp paths for any later approved rerun; preserve existing evidence.
Linux ACL checks required normal host ownership visibility outside the filesystem
sandbox. Their checks were retained, not patched. There were no failing completion
runs. No code or test changes followed the successful runs.

Local retained evidence:

- `.p0_d1_verification/completion/results.json`: exact outcomes transcribed from
  completed tool output, code fingerprints, preserved runtime and safety checks.
- `.p0_d1_verification/completion/regression.xml`: machine-generated JUnit outcomes.
- Private disposable fixtures under `completion/probe` and `completion/regression`.

## Historical identity and preserved runtime

Selected runtime:
`/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python`.
Fixture generation and audits verified its runtime prefix and the exact Python
build, SQLite version and all 68 distribution versions. Source byte checks run
before importing historical modules and again afterwards; imported application
module origins belong to the authenticated preserved tree.

The full historical identity was independently reproduced using source bytes,
canonical JSON, recorded runtime versions, and the run/mask in a disposable copy:

```text
m4-v2:e8463249e85cfa5a53722d3d18418e5976e9216a69d754fb069da6c13366d5d3:7129954665a4b44e157d6c161df2d279302109975b64d6fd14d8a0ac03e15025
```

## P0-C copy-only and preservation checks

The opt-in test copied the P0-C standalone restored database and archives into
private test storage. Metadata-only inspection verified the exact identity,
archive bytes, persisted DQ, counts, integrity and schema. The actual-record guard
refused a full audit before reconstruction. Unknown identity and archive tampering
were rejected on copies. The preserved restored database and archive checksums
were unchanged by the test. This does not claim a new full 100K recovery audit.

Final checks also confirmed all 81 current and preserved pinned source/manifest
files, the P0-B tar checksum, P0-C backup checksum, preserved archive checksums,
and current runtime versions remain unchanged. The start-of-stage file inventory
shows no unrelated file changes. Production SQLite was never accessed. No provider,
PostgreSQL database, package installation/removal, migration, Git commit or push
was performed.

## Remaining limits

No blocker remains for P0-D1 review. Retain the protected frozen runtime and its
compatible system Python/OS libraries before future dependency removal. The
launcher has a 180-second subprocess deadline; a later separately approved full
100K audit is unverified against that deadline. Windows execution and full 100K
reconstruction remain unverified. Metadata-only inspection does not prove accepted
records or business consistency; those checks remain in the full audit. Trusted
inputs must be protected and quiescent during verification.

Stop here. P0-D2, new identity integration, PostgreSQL removal, and operational
production recovery require separate approval.
