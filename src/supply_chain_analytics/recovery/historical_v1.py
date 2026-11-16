"""Offline, opt-in recovery using authenticated P0-B source and exact runtime.

This component never substitutes a stored identity for a computed identity.
It runs the unchanged historical validators in an isolated interpreter. The
profile is a reviewed trust anchor, not data supplied by a checkpoint/operator.
"""
from __future__ import annotations

import hashlib
import csv
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import math
from importlib import metadata
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any, Iterator
from uuid import UUID

PROFILE_SHA256 = '3ea0dcbeb56356deddb021f362f29eaf6e55b300d4f00df75bcd592acb998e87'
LOGIC_SHA256 = 'e8463249e85cfa5a53722d3d18418e5976e9216a69d754fb069da6c13366d5d3'


class HistoricalRecoveryError(ValueError):
    """Historical provenance or recovery validation failed closed."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise HistoricalRecoveryError(message)


DEFAULT_MAX_SOURCE_ROWS = 5000
MAX_SOURCE_ROWS = 100000
DEFAULT_SUBPROCESS_TIMEOUT = 180
MAX_SUBPROCESS_TIMEOUT = 1800


class _Omitted:
    """Distinguish an omitted argument from invalid explicit values like None."""


_OMITTED = _Omitted()


@dataclass(frozen=True)
class _AuditPolicy:
    max_source_rows: int = DEFAULT_MAX_SOURCE_ROWS
    subprocess_timeout: float = DEFAULT_SUBPROCESS_TIMEOUT


_AUDIT_POLICY: ContextVar[_AuditPolicy] = ContextVar('historical_audit_policy', default=_AuditPolicy())


def _resolve_policy(max_source_rows: int | _Omitted,
                    subprocess_timeout: float | _Omitted) -> _AuditPolicy:
    current = _AUDIT_POLICY.get()
    rows = current.max_source_rows if max_source_rows is _OMITTED else max_source_rows
    timeout = current.subprocess_timeout if subprocess_timeout is _OMITTED else subprocess_timeout
    require(type(rows) is int and 0 < rows <= MAX_SOURCE_ROWS,
            'Invalid audit source-row limit')
    # Check the ceiling before isfinite, so even an enormous int fails safely.
    require(type(timeout) in (int, float) and 0 < timeout <= MAX_SUBPROCESS_TIMEOUT
            and math.isfinite(timeout), 'Invalid audit subprocess timeout')
    return _AuditPolicy(rows, timeout)


@contextmanager
def historical_audit_policy(*, max_source_rows: int | _Omitted = _OMITTED,
                            subprocess_timeout: float | _Omitted = _OMITTED) -> Iterator[None]:
    """Apply explicit bounded limits to synchronous historical backup/restore audits.

    Explicit API arguments win per field; omitted arguments inherit the current
    scope, then the defaults (5,000 actual rows and 180 seconds). Nested scopes
    inherit omitted fields. Limits apply per child invocation, aggregating all
    selected archives, never per archive. The ceilings are 100,000 rows and 1,800
    seconds. This scope grants no workload authorization and performs no retries.
    ContextVar isolates threads/tasks; reset restores the prior immutable policy
    even on exceptions. Copied/new task contexts inherit their creation context;
    scopes must surround synchronous calls in the execution context doing work.
    """
    policy = _resolve_policy(max_source_rows, subprocess_timeout)
    token = _AUDIT_POLICY.set(policy)
    try:
        yield
    finally:
        _AUDIT_POLICY.reset(token)


def profile() -> dict[str, Any]:
    raw = Path(__file__).with_name('historical_v1_profile.json').read_bytes()
    require(hashlib.sha256(raw).hexdigest() == PROFILE_SHA256, 'Recovery profile altered')
    return json.loads(raw)


def verify_source(source_root: Path) -> dict[str, Any]:
    """Authenticate original raw bytes independently of the stored logic hash."""
    trusted = profile()
    root = Path(source_root).absolute()
    require(root.is_dir() and root.resolve() == root, 'Unsafe historical source root')
    expected = trusted['source_files']
    # Reject extra importable modules as well as altered or missing originals.
    actual = {p.relative_to(root).as_posix() for p in (root/'src').rglob('*')
              if p.is_file() and '__pycache__' not in p.parts and
              not any(part.endswith('.egg-info') for part in p.parts)}
    require(actual == {n for n in expected if n.endswith('.py')}, 'Historical source inventory differs')
    for name, digest in expected.items():
        path = root/name
        require(path.resolve() == path and path.is_file(), 'Historical source missing or linked')
        require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, 'Historical source bytes differ')
    return trusted


def verify_runtime(trusted: dict[str, Any]) -> None:
    """Pin the independently preserved environment, including identity packages."""
    runtime = trusted['runtime']
    require(sys.version == runtime['python'], 'Historical Python runtime differs')
    require(sqlite3.sqlite_version == runtime['sqlite'], 'Historical SQLite runtime differs')
    installed = sorted([d.metadata['Name'], d.version] for d in metadata.distributions())
    require(installed == sorted(runtime['packages']), 'Historical dependencies missing or changed')


def _count_archive_records(path: Path, columns: tuple[str, ...], limit: int) -> int:
    """Count actual CSV records with bounded physical and logical record buffers.

    Stop at limit+1, before ETL, even when all persisted counts agree on a lie.
    Blank physical records are skipped like the historical reader. Quoted
    newlines remain part of a single record. No source rows are accumulated.
    """
    record_bytes = 0
    try:
        with path.open('r', encoding='utf-8-sig', newline='') as stream:
            def lines():
                nonlocal record_bytes
                while line := stream.readline(65537):
                    record_bytes += len(line.encode('utf-8'))
                    require(record_bytes <= 65536, 'CSV record exceeds historical byte limit')
                    yield line
            reader = csv.reader(lines(), strict=True)
            header = next(reader, None)
            require(header is not None and len(header) == len(columns) and
                    set(header) == set(columns), 'Invalid archive header')
            record_bytes = 0
            count = 0
            for row in reader:
                record_bytes = 0
                if not row:
                    continue
                require(len(row) == len(columns), 'Malformed archive record')
                count += 1
                require(count <= limit, 'Actual archive exceeds explicit source-row limit')
            require(count > 0, 'Archive has no business records')
            return count
    except (OSError, UnicodeError, csv.Error) as exc:
        raise HistoricalRecoveryError('Archive records could not be safely counted') from exc


MAX_SELECTED_RUNS = 128


def _selected_ids(value: Any) -> list[str]:
    """Require a bounded, nonempty list of unique canonical UUID strings."""
    require(type(value) is list and 0 < len(value) <= MAX_SELECTED_RUNS,
            'Explicit historical run selection required (1..128 IDs)')
    for item in value:
        require(type(item) is str and len(item) == 36, 'Malformed selected run ID')
        try:
            canonical = str(UUID(item))
        except ValueError:
            raise HistoricalRecoveryError('Malformed selected run ID') from None
        require(item == canonical, 'Noncanonical selected run ID')
    require(len(set(value)) == len(value), 'Duplicated selected run ID')
    return sorted(value)


def audit_selected_runs(source_root: Path, database: Path, archive_root: Path,
                        scratch_root: Path, *, selected_run_ids: list[str],
                        quarantine_ratio: float = .1, max_source_rows: int | _Omitted = _OMITTED,
                        subprocess_timeout: float | _Omitted = _OMITTED,
                        python_executable: Path | None = None) -> dict[str, Any]:
    """Fully audit exactly the requested historical runs in one complete copy.

    Other identity domains are not audited. Global schema, integrity, archive and
    missing-evidence checks still apply. A success is not a whole-database audit
    or authorization to recover unfinished runs. Inputs must be quiescent copies.
    Omitted limits inherit historical_audit_policy; explicit limits override it.
    """
    selected = _selected_ids(selected_run_ids)
    return inspect_copy(source_root, database, archive_root, scratch_root,
                        quarantine_ratio=quarantine_ratio, audit=True,
                        max_source_rows=max_source_rows, subprocess_timeout=subprocess_timeout,
                        python_executable=python_executable,
                        selected_run_ids=selected)


def inspect_copy(source_root: Path, database: Path, archive_root: Path,
                 scratch_root: Path, *, quarantine_ratio: float = .1,
                 audit: bool = False, max_source_rows: int | _Omitted = _OMITTED,
                 subprocess_timeout: float | _Omitted = _OMITTED,
                 python_executable: Path | None = None,
                 selected_run_ids: list[str] | None = None) -> dict[str, Any]:
    """Validate a disposable standalone copy; full audits default to <=5,000 rows.

    Caller supplies an existing disposable database/archive copy and a new scratch
    directory. Main DB connections are read-only even during business audit.
    Metadata inspection is NOT proof of accepted rows or business consistency;
    only audit=True invokes the unchanged full recovery/business validators.
    Explicit limits override historical_audit_policy per field. Without a scope,
    omitted limits resolve to 5,000 actual rows and a 180-second child timeout.
    """
    policy = _resolve_policy(max_source_rows, subprocess_timeout)
    selected = None if selected_run_ids is None else _selected_ids(selected_run_ids)
    require(selected is None or audit is True, 'Selected runs require full evidence audit')
    verify_source(source_root)
    require(type(audit) is bool, 'Invalid audit setting')
    require(type(quarantine_ratio) in (int, float) and 0 <= quarantine_ratio <= 1,
            'Invalid quarantine ratio')
    request = dict(source_root=str(Path(source_root).absolute()), database=str(Path(database).absolute()),
                   archive_root=str(Path(archive_root).absolute()), scratch_root=str(Path(scratch_root).absolute()),
                   quarantine_ratio=quarantine_ratio, audit=audit, max_source_rows=policy.max_source_rows,
                   selected_run_ids=selected)
    executable = str(python_executable) if python_executable is not None else sys.executable
    try:
        result = subprocess.run([executable, '-I', '-B', str(Path(__file__).resolve())],
                                input=json.dumps(request), text=True, capture_output=True,
                                timeout=policy.subprocess_timeout,
                                env={k: v for k, v in os.environ.items() if k.upper() in
                                     {'SYSTEMROOT','WINDIR','TEMP','TMP','HOME','USERPROFILE',
                                      'APPDATA','LOCALAPPDATA','PATH','LANG','LC_ALL'}})
    except subprocess.TimeoutExpired:
        raise HistoricalRecoveryError('Historical verifier timed out') from None
    except OSError:
        raise HistoricalRecoveryError('Historical verifier unavailable') from None
    # Do not expose arbitrary dependency/record/credential-bearing exception text.
    require(result.returncode == 0, 'Historical recovery rejected: '+result.stdout.strip()[:160])
    try:
        response = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise HistoricalRecoveryError('Invalid historical verifier response') from None
    require(type(response) is dict, 'Invalid historical verifier response')
    if selected is not None:
        require(response.get('verified_run_ids') == selected and
                response.get('selected_run_audit') is True and
                response.get('full_recovery_audit') is False and
                response.get('profile') == profile()['format'],
                'Historical audited-ID reconciliation failed')
    return response



def _child(request: dict[str, Any]) -> dict[str, Any]:
    root = Path(request['source_root'])
    trusted = verify_source(root)
    verify_runtime(trusted)
    selected = request.get('selected_run_ids')
    if selected is not None:
        selected = _selected_ids(selected)
        require(request['audit'] is True, 'Selected runs require full evidence audit')
    scratch = Path(request['scratch_root'])
    require(not scratch.exists(), 'Scratch must be a new disposable directory')
    # -B prevents writes but still permits reading existing pyc files. Redirect
    # reads to an absent private location so authenticated .py bytes are compiled.
    sys.pycache_prefix = str(scratch/'unused-bytecode')
    sys.path.insert(0, str(root/'src'))
    import socket
    def forbidden(*args, **kwargs):
        raise HistoricalRecoveryError('Network prohibited during historical recovery')
    socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
    import psycopg
    psycopg.connect = psycopg.Connection.connect = forbidden

    from uuid import UUID
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.etl.batch_checkpoint import transformation_version_v2, validate_mask_order
    from supply_chain_analytics.etl.checkpoint import settings_digest
    from supply_chain_analytics.etl.pipeline import ETLPipeline
    from supply_chain_analytics.etl import spool
    from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
    from supply_chain_analytics.sqlite_ops.backup import _ReadOnlySnapshot, audit_recovery
    from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository

    database, archives, scratch = (Path(request[k]) for k in ('database','archive_root','scratch_root'))
    boundaries = (database.parent, archives, scratch)
    require(all(p.resolve() == p for p in (*boundaries, database)), 'Linked recovery path')
    require(all(not a.is_relative_to(b) and not b.is_relative_to(a)
                for i, a in enumerate(boundaries) for b in boundaries[i+1:]), 'Overlapping recovery paths')
    require(not scratch.exists(), 'Scratch must be a new disposable directory')
    # No environment/.env application configuration is consulted or changed.
    settings = Settings(_env_file=None, DATABASE_URL=None, application_backend='sqlite',
                        archive_folder=archives, etl_scratch_folder=scratch,
                        sqlite_scratch_root=scratch, sqlite_root=database.parent,
                        sqlite_path=database, etl_source_chunk_rows=5000,
                        etl_max_quarantine_ratio=request['quarantine_ratio'], automatic_ai_generation=False)
    require(settings.application_backend == 'sqlite' and not settings.automatic_ai_generation,
            'Invalid historical recovery settings')
    snapshot = _ReadOnlySnapshot(database, database.parent, scratch, 'DELETE', 250)
    repository = SQLiteETLRepository(snapshot)
    checker = ETLPipeline(settings, repository)
    identities = []
    verified_run_ids = []
    total_rows = 0
    actual_rows = 0
    with snapshot.transaction() as db:
        require(db.execute('PRAGMA integrity_check').fetchall()[0][0] == 'ok', 'Database integrity failed')
        require(not db.execute('PRAGMA foreign_key_check').fetchall(), 'Foreign keys failed')
        runs = ((item,) for item in selected) if selected is not None else db.execute(
            'SELECT ingestion_run_id FROM etl_checkpoints ORDER BY ingestion_run_id')
        for row in runs:
            run_id = UUID(row[0])
            source, checkpoint, run = repository._header(db, run_id)
            require(checkpoint is not None, 'Checkpoint missing')
            order = validate_mask_order(checkpoint['invalid_mask_order'])
            identity = transformation_version_v2(run_id, order)
            require(identity.split(':')[1] == LOGIC_SHA256, 'Untrusted runtime logic identity')
            require(checkpoint['transformation_version'] == identity, 'Unknown or mismatched run/mask identity')
            require(checkpoint['settings_sha256'] == settings_digest(settings.etl_max_quarantine_ratio),
                    'Checkpoint settings differ')
            require(checkpoint['source_row_count'] == checkpoint['accepted_row_count'] +
                    checkpoint['quarantined_row_count'] + checkpoint['duplicate_row_count'], 'Unbalanced checkpoint')
            for key in ('source_row_count','accepted_row_count','quarantined_row_count','duplicate_row_count'):
                require(run[key] == checkpoint[key], 'Run counts differ')
            require((run['status'] in ('COMPLETED','AI_PENDING','ANALYTICS_READY','TRANSFORMING') and
                     checkpoint['batch_status'] == 'READY_FOR_LOADING') or
                    (run['status'] == 'REJECTED' and checkpoint['batch_status'] == 'REJECTED'), 'Run state differs')
            require(repository._evidence_hash(db, run_id) == checkpoint['dq_sha256'], 'DQ fingerprint differs')
            require(sum(1 for _ in repository._records(db, run_id, 'event')) == checkpoint['dq_event_count'],
                    'DQ event count differs')
            require(sum(1 for _ in repository._records(db, run_id, 'quarantine')) == checkpoint['quarantined_row_count'],
                    'Quarantine count differs')
            total_rows += checkpoint['source_row_count']
            identities.append(identity)
            verified_run_ids.append(str(run_id))
            if request['audit']:
                archive = checker._resolve_archive_path(source.archived_path)
                spool._safe_component(archive)
                spool._acl(archives)
                spool._acl(archive)
                checker._verify_archive(archive, source)
                count = _count_archive_records(archive, CANONICAL_COLUMNS,
                                               request['max_source_rows'] - actual_rows)
                require(count == checkpoint['source_row_count'], 'Actual archive count differs from checkpoint')
                actual_rows += count
                checker._verify_archive(archive, source)
        require(bool(identities), 'No historical checkpoint')
        for table in ('data_quality_events', 'quarantined_records'):
            require(db.execute(f'SELECT 1 FROM {table} e LEFT JOIN etl_checkpoints c ON c.ingestion_run_id=e.ingestion_run_id WHERE c.ingestion_run_id IS NULL LIMIT 1').fetchone() is None,
                    'Partial evidence without checkpoint')
        require(db.execute("SELECT 1 FROM ingestion_runs r LEFT JOIN etl_checkpoints c ON c.ingestion_run_id=r.ingestion_run_id WHERE r.status IN ('TRANSFORMING','ANALYTICS_READY','AI_PENDING','COMPLETED') AND c.ingestion_run_id IS NULL LIMIT 1").fetchone() is None,
                'Run missing checkpoint')
        archive_count = 0
        for row in db.execute('SELECT archived_path,checksum_sha256,file_size_bytes FROM ingestion_files'):
            path = checker._resolve_archive_path(row['archived_path'])
            spool._safe_component(path)
            spool._acl(archives)
            spool._acl(path)
            from types import SimpleNamespace
            checker._verify_archive(path, SimpleNamespace(**dict(row)))
            archive_count += 1
    audited = False
    if request['audit']:
        require(actual_rows == total_rows, 'Actual archive count differs from stored total')
        scratch.mkdir(mode=0o700)
        if selected is None:
            require(audit_recovery(snapshot, settings) == (archive_count, len(identities)), 'Audit inventory differs')
        else:
            require(_audit_selected(snapshot, settings, selected) == verified_run_ids,
                    'Historical audited-ID reconciliation failed')
        audited = True
    # Check all loaded application modules came from the authenticated tree.
    for name, module in tuple(sys.modules.items()):
        if name.startswith('supply_chain_analytics') and getattr(module, '__file__', None):
            origin = Path(module.__file__).resolve()
            require(origin.is_relative_to(root/'src') and
                    origin.relative_to(root).as_posix() in trusted['source_files'], 'Imported source provenance differs')
    verify_source(root)
    return dict(profile=trusted['format'], identities=identities, archives_verified=archive_count,
                source_rows=total_rows, actual_audit_rows=actual_rows if audited else None,
                full_recovery_audit=audited and selected is None,
                selected_run_audit=audited and selected is not None,
                verified_run_ids=verified_run_ids if audited else [], source_files_verified=len(trusted['source_files']),
                runtime_prefix=sys.prefix)


def _audit_selected(snapshot: Any, settings: Any, selected: list[str]) -> list[str]:
    """Reuse the authenticated audit_recovery per-run call sequence verbatim.

    Only inventory selection differs: original validators see the complete main
    database through its mode=ro adapter, including every business/lineage row.
    No historical module/function or SQL result is replaced or filtered.
    """
    from supply_chain_analytics.sqlite_ops.etl import SQLiteETLRepository
    from supply_chain_analytics.sqlite_ops.processing import (
        SQLiteBatchProcessor, SQLiteBusinessLoader, _TrackedPipeline, LOADED_STATES,
    )

    repository = SQLiteETLRepository(snapshot)
    verified = []
    for value in selected:
        run_id = UUID(value)
        header = repository.load_batch_checkpoint(run_id)
        require(header[1] is not None and
                header[1]['transformation_version'].startswith('m4-v2:'),
                'Selected historical checkpoint missing or incompatible')
        pipeline = _TrackedPipeline(settings, repository)
        try:
            if header[2]['status'] in LOADED_STATES:
                processor = SQLiteBatchProcessor(snapshot, settings)
                handoff = processor._completed_replay(pipeline, run_id, header)
                result = SQLiteBusinessLoader(snapshot, settings).load(handoff)
                require(result.replay, 'Historical verification attempted a new business load')
            else:
                pipeline.reconstruct(run_id)
            verified.append(value)
        finally:
            if pipeline.owned_handoff is not None and not pipeline.owned_handoff.workspace._closed:
                pipeline.owned_handoff.workspace.discard_owned()
    return verified


if __name__ == '__main__':
    try:
        print(json.dumps(_child(json.load(sys.stdin)), sort_keys=True))
    except Exception as exc:
        # Stable safe error class/code only; no raw values or connection strings.
        print(str(exc) if isinstance(exc, HistoricalRecoveryError) else
              getattr(exc, 'code', type(exc).__name__))
        raise SystemExit(1)
