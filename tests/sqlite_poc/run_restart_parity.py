"""Opt-in S3-B1 durable restart experiment; importing this module performs no I/O.

Live execution requires separate approval. Uses the established legacy M4/M5
baseline, not the M9 worker (whose revision preflight is deliberately untouched).
SQLite has no separate operational M4 store: its pre-load handoff below is
explicitly test-owned metadata, revalidated by the real POC loader on resume.
Failed/ambiguous runs retain all state. Cleanup is an explicit, separate action.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, replace
import getpass
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5
import warnings

import psycopg
from sqlalchemy import URL, create_engine, event, insert, select, text
from sqlalchemy.pool import NullPool

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.batch_checkpoint import (
    BatchCheckpoint, process_mask_order, validate_mask_order,
)
from supply_chain_analytics.etl.models import BatchStatus, ETLRecoveryError
from supply_chain_analytics.etl.pipeline import ETLPipeline, _ReadOnlyReplayRepository
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.kpi.service import KPIService
from supply_chain_analytics.loading.loader import DataLoader
from supply_chain_analytics.loading.repository import DATABASE_SPECS
from supply_chain_analytics.sqlite_poc_kpi import SQLitePoCKPIService
from supply_chain_analytics.sqlite_poc_loader import PrototypeSource
from supply_chain_analytics.sqlite_poc_schema import create_prototype_database
from tests.sqlite_poc.parity import (
    IsolatedClusterAuthorization, RunSnapshot, capture_dq, capture_kpis,
    compare_run, dataset_identity, kpi_precision_equivalences,
    read_postgres_tables, read_sqlite_tables, verify_postgres_identity,
)
from tests.sqlite_poc.run_small_parity import (
    CHUNK_ROWS, HEAD, OPS_TABLES, RATIO, REVISION, SOURCE_NAME,
    EvidenceSQLiteLoader, PreparationError, fixture_rows, kpi_cases,
    private_directory, require, stored_dq_differences,
)

PROJECT = Path(__file__).resolve().parents[2]
SYSTEM_ID = "7701331013518725986"
APPROVAL = f"EXECUTE S3-B1 ON {SYSTEM_ID}"
PHASES = ("m4", "tamper", "load", "replay", "replay")
LOCK_ID = 73180301  # Suite coordination only; never the production M5 lock.
FILES = ("run_restart_parity.py", "run_small_parity.py", "parity.py")
NAMES = tuple(spec.qualified_name for spec in DATABASE_SPECS) + tuple(
    f"ops.{name}" for name in OPS_TABLES)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


def fixture_bytes():
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(fixture_rows())
    return stream.getvalue().encode()


def check_head():
    head = subprocess.check_output(["git", "-C", str(PROJECT), "rev-parse", "HEAD"], text=True).strip()
    require(head == HEAD, "Unexpected HEAD; explicit gate review required")


def code_identity():
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in FILES}


def new_manifest(suite_id):
    suite = UUID(str(suite_id))
    return {"version": 1, "suite_id": str(suite), "run_id": str(uuid5(suite, "run")),
            "file_id": str(uuid5(suite, "file")), "head": HEAD, "code": code_identity(),
            "target": {"system_id": SYSTEM_ID, "database": "s3_parity_test_small",
                       "port": 5544, "directory": "/var/lib/postgresql/18/s3parity"},
            "source_sha256": hashlib.sha256(fixture_bytes()).hexdigest(),
            "source_size": len(fixture_bytes()), "completed": [], "pg_state": None,
            "sqlite_state": None, "sqlite_checkpoint": None, "sqlite_inode": None,
            "cleaned": False, "coordinator_pid": None}


def validate_manifest(value, directory):
    expected = new_manifest(value["suite_id"])
    for field in ("version", "suite_id", "run_id", "file_id", "head", "code", "target",
                  "source_sha256", "source_size"):
        require(value[field] == expected[field], f"Ownership manifest differs: {field}")
    require(directory.name == value["suite_id"], "Suite directory identity differs")
    done = value["completed"]
    require(done == list(PHASES[:len(done)]) and len(done) <= len(PHASES), "Invalid phase history")
    source = directory / "archive" / SOURCE_NAME
    spool._safe_component(source)
    spool._acl(source)
    require(source.read_bytes() == fixture_bytes(), "Immutable fixture identity differs")
    if value["sqlite_inode"] is not None:
        database = directory / "business/prototype.sqlite"
        spool._safe_component(database)
        spool._acl(database)
        require(list((database.stat().st_dev, database.stat().st_ino)) == value["sqlite_inode"],
                "SQLite ownership inode differs")
    require(type(value["coordinator_pid"]) is int and value["coordinator_pid"] > 0,
            "Coordinator identity missing")
    return value


def save_manifest(directory, value):
    """Atomic private checkpoint metadata only; never serialize CSV/DQ payloads."""
    temporary = directory / "manifest.pending"
    with temporary.open("x", encoding="utf-8") as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, directory / "manifest.json")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load_manifest(path):
    require(path.name == "manifest.json" and path.is_absolute(), "Explicit absolute manifest required")
    # The S2 local-filesystem, symlink, ACL, owner and parent checks stay active.
    spool._prepare_root(path.parent)
    spool._safe_component(path)
    spool._acl(path)
    require(path.stat().st_size < 128_000, "Manifest exceeds bound")
    return validate_manifest(json.loads(path.read_text()), path.parent)


def clean_environment():
    return {key: value for key, value in os.environ.items()
            if key.upper() != "DATABASE_URL" and not key.upper().startswith("PG")}


class RawIdentityConnection:
    """Adapt a newly opened DBAPI handle to the existing exact identity guard."""
    def __init__(self, raw):
        self.raw = raw

    def execute(self, statement):
        with self.raw.cursor() as cursor:
            cursor.execute(str(statement))
            rows = cursor.fetchall()
            names = [column[0] for column in cursor.description]
        return SimpleNamespace(
            mappings=lambda: SimpleNamespace(one=lambda: dict(zip(names, rows[0], strict=True))),
            scalars=lambda: SimpleNamespace(all=lambda: [row[0] for row in rows]))


def guarded_creator(password, authorization, connector=psycopg.connect):
    authorization.validate()
    require(bool(password), "Explicit password required")

    def connect():
        # All libpq target parameters are explicit; no service/.env/DATABASE_URL path.
        raw = connector(host="127.0.0.1", hostaddr="127.0.0.1", port=5544,
                        dbname="s3_parity_test_small", user="s3_parity_loader", password=password,
                        connect_timeout=5, options="-c search_path=public -c statement_timeout=60000")
        try:
            adapted = RawIdentityConnection(raw)
            verify_postgres_identity(adapted, authorization, require_read_only=False)
            require(adapted.execute(text("SELECT version_num FROM public.alembic_version"))
                    .scalars().all() == [REVISION], "Test database revision differs")
            raw.rollback()
            return raw
        except BaseException:
            raw.close()
            raise
    return connect


def engine_for(password):
    url = URL.create("postgresql+psycopg", username="s3_parity_loader", host="127.0.0.1",
                     port=5544, database="s3_parity_test_small")
    authorization = IsolatedClusterAuthorization(str(url), APPROVAL)
    engine = create_engine(url, creator=guarded_creator(password, authorization),
                           poolclass=NullPool, hide_parameters=True,
                           isolation_level="REPEATABLE READ")
    @event.listens_for(engine, "engine_connect")
    def mark(connection):
        connection.info["s3_parity_authorization"] = authorization
    return engine


def settings_for(directory, ratio=RATIO):
    return Settings(_env_file=None, DATABASE_URL=None, archive_folder=directory / "archive",
                    input_folder=directory / "inbox", rejected_folder=directory / "rejected",
                    log_folder=directory / "logs", etl_scratch_folder=directory / "scratch",
                    etl_source_chunk_rows=CHUNK_ROWS, etl_max_quarantine_ratio=ratio,
                    automatic_ai_generation=False)


def pg_state(connection):
    """Full durable-state fingerprint, including DQ IDs/timestamps, held in memory."""
    rows = {}
    for name in NAMES:
        result = connection.execute(text(f"SELECT * FROM {name} LIMIT 5001")).mappings().all()
        require(len(result) <= 5000, "State exceeds small-suite bound")
        rows[name] = sorted((dict(row) for row in result), key=lambda row: digest(row))
    return rows


def owned_state(rows, manifest):
    """Require the entire disposable DB to contain only this exact suite's rows."""
    run_id, file_id = manifest["run_id"], manifest["file_id"]
    allowed = {spec.name: {row[spec.key] for row in fixture_rows() if row[spec.key]}
               for spec in DATABASE_SPECS}
    for spec in DATABASE_SPECS:
        for row in rows[spec.qualified_name]:
            lineage = ("first_seen_run_id", "last_seen_run_id") if spec.master else ("ingestion_run_id",)
            require(row[spec.key] in allowed[spec.name] and
                    all(str(row[column]) == run_id for column in lineage),
                    f"Unowned business row: {spec.qualified_name}")
    for name in OPS_TABLES:
        for row in rows[f"ops.{name}"]:
            require(name != "ai_insight_generations", "Unowned AI history")
            if name == "ingestion_files":
                require(str(row["file_id"]) == file_id and
                        row["checksum_sha256"] == manifest["source_sha256"] and
                        row["file_size_bytes"] == manifest["source_size"] and
                        row["archived_path"] == SOURCE_NAME and row["source_type"] == "s3_b1_test",
                        "Unowned archive registration")
            else:
                require(str(row["ingestion_run_id"]) == run_id, f"Unowned ops row: {name}")
                if name == "ingestion_runs":
                    require(str(row["file_id"]) == file_id and
                            row["source_identifier"] == f"s3-b1:{manifest['suite_id']}" and
                            row["source_type"] == "s3_b1_test", "Unowned run registration")
    return digest(rows)


def sqlite_tables(directory):
    return read_sqlite_tables(directory / "business/prototype.sqlite", root=directory / "business",
                              scratch_path=directory / "scratch/dq.sqlite")


def verify_previous(engine, directory, manifest):
    with engine.connect() as connection:
        rows = pg_state(connection)
        if manifest["pg_state"] is None:
            require(not any(rows.values()), "Initial test database must be empty")
        else:
            require(owned_state(rows, manifest) == manifest["pg_state"], "Durable PostgreSQL state changed")
    if manifest["sqlite_state"] is not None:
        require(digest(sqlite_tables(directory)) == manifest["sqlite_state"], "Durable SQLite state changed")


class ResumeSQLiteLoader(EvidenceSQLiteLoader):
    """Supply only the validated test handoff's mask order across process seeds."""
    def __init__(self, *args, checkpoint, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved_checkpoint = checkpoint

    def _quality(self, run_id, archive, source, order):
        # Native replay order is checked by the prototype_runs metadata comparison
        # in SQLitePOCLoader.load; no checkpoint comparison is bypassed.
        order = validate_mask_order(self.saved_checkpoint.invalid_mask_order)
        return super()._quality(run_id, archive, source, order)


def checkpoint_from(value):
    return BatchCheckpoint(**{**value, "invalid_mask_order": validate_mask_order(value["invalid_mask_order"])})


def sqlite_loader(directory, checkpoint, ratio=RATIO):
    return ResumeSQLiteLoader(directory / "business/prototype.sqlite", directory / "archive",
                              directory / "scratch", checkpoint=checkpoint,
                              source_chunk_rows=CHUNK_ROWS, max_quarantine_ratio=ratio)


def source_for(manifest):
    return PrototypeSource(SOURCE_NAME, manifest["source_sha256"], manifest["source_size"])


def register(engine, manifest):
    with engine.begin() as connection:
        # Lock and recheck immediately before the first durable write.
        connection.execute(text(f"LOCK TABLE {', '.join(NAMES)} IN SHARE ROW EXCLUSIVE MODE"))
        require(not any(pg_state(connection).values()), "Initial database no longer empty")
        connection.execute(insert(tables.ingestion_files).values(
            file_id=UUID(manifest["file_id"]), checksum_sha256=manifest["source_sha256"],
            original_filename=SOURCE_NAME, archived_path=SOURCE_NAME,
            file_size_bytes=manifest["source_size"], source_type="s3_b1_test"))
        connection.execute(insert(tables.ingestion_runs).values(
            ingestion_run_id=UUID(manifest["run_id"]), file_id=UUID(manifest["file_id"]),
            source_type="s3_b1_test", source_identifier=f"s3-b1:{manifest['suite_id']}",
            original_filename=SOURCE_NAME, status="RECEIVED"))


def prepare_m4(engine, directory, manifest):
    run = UUID(manifest["run_id"])
    register(engine, manifest)
    result = ETLPipeline(settings_for(directory), ETLRepository(engine)).run(run)
    require(result.batch_status == BatchStatus.READY_FOR_LOADING, "Fixture batch rejected")
    dq = capture_dq(result, max_quarantine_ratio=RATIO)
    require(tuple(dq.counts[name] for name in ("accepted_rows", "quarantined_rows", "removed_duplicate_rows"))
            == (12, 1, 2), "Unexpected fixture dispositions")
    with engine.connect() as connection:
        require(not stored_dq_differences(connection, result, dq), "Persisted M4 evidence differs")
        require(all(not records for records in read_postgres_tables(connection).values()),
                "M5 rows exist before loading")
    database = directory / "business/prototype.sqlite"
    create_prototype_database(database, scratch_path=directory / "scratch/dq.sqlite").close()
    os.chmod(database, 0o600)
    loader = EvidenceSQLiteLoader(database, directory / "archive", directory / "scratch",
                                  source_chunk_rows=CHUNK_ROWS, max_quarantine_ratio=RATIO)
    workspace, _, checkpoint = loader._quality(run, directory / "archive" / SOURCE_NAME,
                                               source_for(manifest), process_mask_order())
    workspace.discard_owned()
    require(not any(sqlite_tables(directory).values()), "SQLite loaded before restart")
    return {"sqlite_checkpoint": asdict(checkpoint),
            "sqlite_inode": [database.stat().st_dev, database.stat().st_ino]}


class AlteredRecoveryRepository:
    """Mutate only returned test evidence, never committed PostgreSQL objects."""
    def __init__(self, repository, kind):
        self.repository, self.kind = repository, kind

    def load_recovery_evidence(self, run_id):
        source, checkpoint, run, dq, events, quarantines = self.repository.load_recovery_evidence(run_id)
        checkpoint = dict(checkpoint)
        if self.kind == "archive":
            source = replace(source, checksum_sha256="0" * 64)
        elif self.kind == "checkpoint":
            checkpoint["accepted_sha256"] = "0" * 64
        elif self.kind == "dq":
            dq = "0" * 64
        elif self.kind == "version":
            checkpoint["transformation_version"] += ":tampered"
        elif self.kind == "counts":
            run = {**run, "accepted_row_count": run["accepted_row_count"] + 1}
        else:
            raise PreparationError("Unknown tamper probe")
        return source, checkpoint, run, dq, events, quarantines


def expect_recovery_rejection(call, code):
    try:
        call()
    except ETLRecoveryError as exc:
        require(exc.code == code, f"Wrong recovery rejection: expected {code}")
        return code
    raise PreparationError(f"Tampered recovery was accepted: {code}")


def tamper(engine, directory, manifest):
    run = UUID(manifest["run_id"])
    repository = ETLRepository(engine)
    rejected = []
    for kind, code in (("archive", "ARCHIVE_INTEGRITY_MISMATCH"),
                       ("checkpoint", "ACCEPTED_DATA_MISMATCH"), ("dq", "DQ_EVIDENCE_MISMATCH"),
                       ("version", "TRANSFORMATION_CHANGED"), ("counts", "RUN_COUNTS_MISMATCH")):
        rejected.append(expect_recovery_rejection(
            lambda: ETLPipeline(settings_for(directory), AlteredRecoveryRepository(repository, kind)).reconstruct(run), code))
    rejected.append(expect_recovery_rejection(
        lambda: ETLPipeline(settings_for(directory, .2), repository).reconstruct(run), "SETTINGS_CHANGED"))
    checkpoint = checkpoint_from(manifest["sqlite_checkpoint"])
    source = source_for(manifest)
    for kind in ("archive", "checkpoint", "dq", "settings"):
        expected = (replace(checkpoint, accepted_sha256="0" * 64) if kind == "checkpoint" else
                    replace(checkpoint, dq_sha256="0" * 64) if kind == "dq" else checkpoint)
        try:
            sqlite_loader(directory, checkpoint, .2 if kind == "settings" else RATIO).load(
                run, replace(source, sha256="0" * 64) if kind == "archive" else source,
                expected_checkpoint=expected)
        except ValueError as exc:
            require(("immutable source" if kind == "archive" else "checkpoint identity") in str(exc),
                    f"Wrong SQLite tamper rejection: {kind}")
        else:
            raise PreparationError(f"SQLite accepted tampered {kind}")
    verify_previous(engine, directory, manifest)
    return {"rejections": rejected + ["sqlite:archive", "sqlite:checkpoint", "sqlite:dq", "sqlite:settings"]}


def load_after_restart(engine, directory, manifest):
    run = UUID(manifest["run_id"])
    result = ETLPipeline(settings_for(directory), ETLRepository(engine)).reconstruct(run)
    require(not DataLoader(engine).load(result).already_loaded, "First M5 load unexpectedly replayed")
    checkpoint = checkpoint_from(manifest["sqlite_checkpoint"])
    loaded = sqlite_loader(directory, checkpoint).load(run, source_for(manifest), expected_checkpoint=checkpoint)
    require(not loaded.replay, "First SQLite load unexpectedly replayed")
    return {}


def replay(engine, directory, manifest):
    run = UUID(manifest["run_id"])
    repository = ETLRepository(engine)
    # Native reconstruct intentionally rejects completed runs. Re-evaluate via
    # production's read-only replay repository, then check persisted evidence.
    etl_input = repository.load_input(run)
    require(etl_input.status == "ANALYTICS_READY", "Loaded run not durable")
    pipeline = ETLPipeline(settings_for(directory), _ReadOnlyReplayRepository(etl_input))
    pipeline._verify_archive(directory / "archive" / SOURCE_NAME, etl_input)
    result = pipeline.run(run)
    dq = capture_dq(result, max_quarantine_ratio=RATIO)
    with engine.connect() as connection:
        differences = stored_dq_differences(connection, result, dq)
        pg_tables = read_postgres_tables(connection)
        pg_kpis = capture_kpis(KPIService(connection), kpi_cases())
    require(DataLoader(engine).load(result).already_loaded, "M5 replay not idempotent")
    checkpoint = checkpoint_from(manifest["sqlite_checkpoint"])
    loader = sqlite_loader(directory, checkpoint)
    require(loader.load(run, source_for(manifest), expected_checkpoint=checkpoint).replay,
            "SQLite replay not idempotent")
    sq_kpis = capture_kpis(SQLitePoCKPIService(directory / "business/prototype.sqlite"), kpi_cases())
    identity = dataset_identity(directory / "archive" / SOURCE_NAME, run_id=run,
                                archive_identity=SOURCE_NAME,
                                settings={"etl_max_quarantine_ratio": RATIO, "etl_source_chunk_rows": CHUNK_ROWS})
    differences += compare_run(RunSnapshot(identity, pg_tables, dq, pg_kpis),
                               RunSnapshot(identity, sqlite_tables(directory), loader.dq_snapshot, sq_kpis),
                               run_ids=(run,))
    verify_previous(engine, directory, manifest)  # Includes exact operational evidence.
    return {"mismatches": [asdict(item) for item in differences],
            "kpi_precision_equivalences": [asdict(item) for item in kpi_precision_equivalences(pg_kpis, sq_kpis)]}


def cleanup(engine, directory, manifest):
    require(manifest["pg_state"] is not None and not manifest["cleaned"], "No sealed ownership state")
    verify_previous(engine, directory, manifest)
    with engine.begin() as connection:
        connection.execute(text(f"LOCK TABLE {', '.join(NAMES)} IN SHARE ROW EXCLUSIVE MODE"))
        require(owned_state(pg_state(connection), manifest) == manifest["pg_state"], "Cleanup state changed")
        for spec in reversed(DATABASE_SPECS):
            lineage = "first_seen_run_id" if spec.master else "ingestion_run_id"
            connection.execute(text(f"DELETE FROM {spec.qualified_name} WHERE {lineage} = :run"),
                               {"run": UUID(manifest["run_id"])})
        for name in ("data_quality_events", "quarantined_records", "etl_checkpoints", "ingestion_runs"):
            connection.execute(text(f"DELETE FROM ops.{name} WHERE ingestion_run_id = :run"),
                               {"run": UUID(manifest["run_id"])})
        connection.execute(tables.ingestion_files.delete().where(tables.ingestion_files.c.file_id == UUID(manifest["file_id"])))
        require(not any(pg_state(connection).values()), "Cleanup left unexpected rows")
    # Retain SQLite/archive/manifests/reports for inspection. No recursive delete,
    # schema drop, sequence reset, or deletion of ambiguous/foreign state.
    return {"cleaned": True}


def run_phase(phase, engine, directory, manifest):
    require(not manifest["cleaned"], "Suite already cleaned")
    if phase != "cleanup":
        require(len(manifest["completed"]) < len(PHASES) and
                PHASES[len(manifest["completed"])] == phase, "Unauthorized phase transition")
    verify_previous(engine, directory, manifest)
    output = {"m4": prepare_m4, "tamper": tamper, "load": load_after_restart,
              "replay": replay, "cleanup": cleanup}[phase](engine, directory, manifest)
    if phase != "cleanup":
        with engine.connect() as connection:
            output["pg_state"] = owned_state(pg_state(connection), manifest)
        output["sqlite_state"] = digest(sqlite_tables(directory))
    return {**output, "pid": os.getpid(), "hash_seed": os.environ.get("PYTHONHASHSEED")}


def child_command(phase, manifest):
    return [sys.executable, "-B", "-m", "tests.sqlite_poc.run_restart_parity",
            "--child", phase, "--manifest", str(manifest), "--authorize-cluster", SYSTEM_ID, "--execute"]


def launch_child(phase, manifest, password, index):
    environment = clean_environment()
    environment.update(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED=str(101 + index))
    completed = subprocess.run(child_command(phase, manifest), input=password, text=True,
                               capture_output=True, env=environment, cwd=PROJECT, timeout=180)
    if completed.returncode != 0:
        try:
            diagnostic = json.loads(completed.stdout)["safe_error"]
        except (ValueError, KeyError, TypeError):
            diagnostic = "No safe child diagnostic available"
        require(False, f"Child phase {phase} failed; durable state retained for review: {diagnostic}")
    result = json.loads(completed.stdout)
    require(result["hash_seed"] == str(101 + index), "Child seed differs")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--authorize-cluster")
    parser.add_argument("--child", choices=(*dict.fromkeys(PHASES), "cleanup"))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--work-root", type=Path, default=Path.home() / ".local/state/s3-b1")
    parser.add_argument("--offline-probe", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.offline_probe:
        # A fresh-process smoke probe only, never a database/ETL phase.
        print(json.dumps({"pid": os.getpid(), "hash_seed": os.environ.get("PYTHONHASHSEED"),
                          "head": HEAD, "fixture_sha256": hashlib.sha256(fixture_bytes()).hexdigest()}))
        return 0
    require(args.execute and args.authorize_cluster == SYSTEM_ID, "Separate live execution approval required")
    check_head()
    for name in tuple(os.environ):
        if name not in clean_environment():
            os.environ.pop(name)
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    if args.child:
        require(args.manifest is not None, "Child ownership manifest required")
        manifest = load_manifest(args.manifest)
        # Anonymous stdin pipe only; no credential in argv, environment or files.
        password = sys.stdin.read(4097)
        require(0 < len(password) <= 4096, "Explicit piped password required")
        engine = engine_for(password)
        try:
            with engine.connect() as connection:
                require(connection.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                    "AND classid = 0 AND objid = :key AND objsubid = 1 AND granted AND pid = :pid)"),
                    {"key": LOCK_ID, "pid": manifest["coordinator_pid"]}), "Coordinator lock is missing")
            print(json.dumps(run_phase(args.child, engine, args.manifest.parent, manifest), default=str))
        finally:
            engine.dispose()
        return 0
    require(args.cleanup == (args.manifest is not None), "Manifest is accepted only for explicit cleanup")
    warnings.simplefilter("error", getpass.GetPassWarning)
    password = getpass.getpass("s3_parity_loader password: ")
    engine = engine_for(password)
    try:
        # The coordinator holds a suite-only session lock across fresh children.
        # This is distinct from M5's transaction lock and cannot bypass it.
        with engine.connect() as coordinator:
            require(coordinator.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_ID}),
                    "Another S3-B1 coordinator is active")
            if args.cleanup:
                manifest = load_manifest(args.manifest)
                manifest["coordinator_pid"] = coordinator.scalar(text("SELECT pg_backend_pid()"))
                save_manifest(args.manifest.parent, manifest)
                output = launch_child("cleanup", args.manifest, password, 9)
                manifest.update(cleaned=output["cleaned"])
                save_manifest(args.manifest.parent, manifest)
                print("Owned PostgreSQL rows removed; local evidence retained")
                return 0
            root = spool._prepare_root(args.work_root)
            suite = uuid4()
            directory = private_directory(root, str(suite))
            private_directory(directory, "archive")
            private_directory(directory, "business")
            with (directory / "archive" / SOURCE_NAME).open("xb") as stream:
                stream.write(fixture_bytes())
                stream.flush()
                os.fsync(stream.fileno())
            manifest = new_manifest(suite)
            manifest["coordinator_pid"] = coordinator.scalar(text("SELECT pg_backend_pid()"))
            save_manifest(directory, manifest)
            reports = []
            for index, phase in enumerate(PHASES):
                output = launch_child(phase, directory / "manifest.json", password, index)
                reports.append({"phase": phase, **output})
                for key in ("pg_state", "sqlite_state", "sqlite_checkpoint", "sqlite_inode"):
                    if key in output:
                        manifest[key] = output[key]
                manifest["completed"].append(phase)
                save_manifest(directory, manifest)
                with (directory / f"phase-{index}.json").open("x") as stream:
                    json.dump(reports[-1], stream, sort_keys=True, indent=2)
                require(not output.get("mismatches"), "Parity mismatches; review private phase report")
            require(len({row["pid"] for row in reports}) == len(PHASES), "Fresh process identities differ")
            print(f"S3-B1 complete; durable state retained: {directory / 'manifest.json'}")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Never print a driver exception, URL, supplied password or traceback.
        safe = (str(error) if isinstance(error, PreparationError) else
                f"S3-B1 stopped ({type(error).__name__}); state retained, do not retry blindly")
        if "--child" in sys.argv:
            print(json.dumps({"safe_error": safe}))
        else:
            print(safe, file=sys.stderr)
        raise SystemExit(1)
