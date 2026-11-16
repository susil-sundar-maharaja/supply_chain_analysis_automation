"""P0-D2-1 contract compatibility and isolated imports; no database or intake I/O.

shared_contracts_baseline.json captures the original declarative definitions from
the working tree before extraction, including all ordered specs and KPI metadata.
"""

from dataclasses import FrozenInstanceError, MISSING, asdict, fields, replace
import importlib
import inspect
import json
from pathlib import Path
import pickle
import socket
import sqlite3
import subprocess
import sys
from uuid import UUID

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASELINE = json.loads(Path(__file__).with_name("shared_contracts_baseline.json").read_text())


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Contract tests prohibit database and network access")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    try:
        import psycopg

        monkeypatch.setattr(psycopg, "connect", forbidden)
        monkeypatch.setattr(psycopg.Connection, "connect", forbidden)
    except ImportError:
        pass
    try:
        from sqlalchemy.engine import Engine

        monkeypatch.setattr(Engine, "connect", forbidden)
        monkeypatch.setattr(Engine, "begin", forbidden)
    except ImportError:
        pass


def test_ingestion_contracts_keep_legacy_identity_fields_and_conversions():
    from supply_chain_analytics.ingestion import contracts, repository, service
    from supply_chain_analytics.sqlite_ops import ingestion

    assert repository.FileRecord is service.FileRecord is ingestion.FileRecord is contracts.FileRecord
    assert repository.RunRecord is service.RunRecord is ingestion.RunRecord is contracts.RunRecord
    run_id = UUID("12345678-1234-5678-1234-567812345678")
    file_id = UUID("87654321-4321-8765-4321-876543218765")
    file_values = (file_id, "a" * 64, "fixture.csv", "archive/fixture.csv", 42)
    run_values = (run_id, None, None, "fixture.csv", "RECEIVED")
    file = contracts.FileRecord(*file_values)
    run = contracts.RunRecord(*run_values)
    assert tuple(asdict(file)) == (
        "file_id", "checksum_sha256", "original_filename", "archived_path", "file_size_bytes",
    )
    assert tuple(asdict(run)) == (
        "ingestion_run_id", "file_id", "source_identifier", "original_filename", "status",
    )
    assert tuple(asdict(file).values()) == file_values
    assert tuple(asdict(run).values()) == run_values
    assert all(field.default is MISSING and field.default_factory is MISSING
               for record in (file, run) for field in fields(record))
    assert repository._file_record(type("Row", (), asdict(file))()) == file
    assert repository._run_record(type("Row", (), asdict(run))()) == run
    assert ingestion.file_record({**asdict(file), "file_id": str(file_id)}) == file
    assert ingestion.run_record({**asdict(run), "ingestion_run_id": str(run_id)}) == run
    assert ingestion.file_record(None) is ingestion.run_record(None) is None
    assert replace(run, status="COMPLETED").status == "COMPLETED"
    with pytest.raises(FrozenInstanceError):
        run.status = "COMPLETED"


def test_loading_specs_match_complete_pre_extraction_snapshot_and_aliases():
    from supply_chain_analytics.loading import contracts, repository
    from supply_chain_analytics.loading.mapper import FRAME_SPECS

    for name in ("DatabaseTableSpec", "DATABASE_SPECS", "SPEC_BY_NAME", "FK_REQUIREMENTS", "_spec"):
        assert getattr(repository, name) is getattr(contracts, name)
    # JSON round-trip changes tuples to lists, matching the stored snapshot.
    actual = json.loads(json.dumps([asdict(spec) for spec in contracts.DATABASE_SPECS]))
    assert actual == BASELINE["database_specs"]
    assert [list(fk) for fk in contracts.FK_REQUIREMENTS] == BASELINE["fk_requirements"]
    assert len(contracts.DATABASE_SPECS) == 12
    assert sum(spec.master for spec in contracts.DATABASE_SPECS) == 7
    assert tuple(contracts.SPEC_BY_NAME) == tuple(spec.table_name for spec in FRAME_SPECS)
    for spec, frame in zip(contracts.DATABASE_SPECS, FRAME_SPECS, strict=True):
        assert contracts.SPEC_BY_NAME[spec.name] is spec
        assert spec.key == frame.key
        assert spec.qualified_name == f"analytics.{spec.name}"
        lineage = ("first_seen_run_id", "last_seen_run_id") if spec.master else ("ingestion_run_id",)
        assert spec.columns == frame.destination_columns + lineage
    minimal = contracts.DatabaseTableSpec("test", "analytics", "m5_test", "id", ("id",), ())
    assert minimal.master is False
    with pytest.raises(FrozenInstanceError):
        minimal.master = True


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_extracted_records_retain_legacy_pickle_paths(protocol):
    from supply_chain_analytics.ingestion.contracts import FileRecord, RunRecord
    from supply_chain_analytics.loading.contracts import DATABASE_SPECS

    identity = UUID("12345678-1234-5678-1234-567812345678")
    records = (
        FileRecord(identity, "a" * 64, "fixture.csv", "archive/fixture.csv", 42),
        RunRecord(identity, None, None, "fixture.csv", "RECEIVED"),
        DATABASE_SPECS[0],
    )
    for record in records:
        expected_module = ("supply_chain_analytics.loading.repository" if record is records[2]
                           else "supply_chain_analytics.ingestion.repository")
        assert type(record).__module__ == expected_module
        restored = pickle.loads(pickle.dumps(record, protocol=protocol))
        assert type(restored) is type(record)
        assert restored == record


def test_kpi_metadata_matches_ordered_snapshot_and_shared_consumers():
    from supply_chain_analytics.ai import prompts
    from supply_chain_analytics.kpi import metadata
    from supply_chain_analytics import sqlite_poc_kpi
    from supply_chain_analytics.sqlite_ops import kpi

    assert json.loads(json.dumps(list(metadata.META.items()))) == BASELINE["meta"]
    assert sorted(metadata.PERCENTAGE_KEYS) == BASELINE["percentage_keys"]
    assert len(metadata.META) == 20
    assert metadata.PERCENTAGE_KEYS <= metadata.META.keys()
    assert all(metadata.META[key][1] == "percent" for key in metadata.PERCENTAGE_KEYS)
    assert metadata.META is prompts.META is sqlite_poc_kpi.META is kpi.META


def test_etl_protocols_match_existing_boundaries_without_duplicating_etl_input():
    from supply_chain_analytics.etl import contracts, pipeline
    from supply_chain_analytics.sqlite_ops.etl import ETLInput, SQLiteETLRepository

    assert ETLInput is contracts.ETLInput
    assert ETLInput is pipeline.ETLInput
    for name in ("load_input", "set_status", "persist_result", "load_recovery_evidence"):
        assert inspect.signature(getattr(contracts.ETLRepositoryProtocol, name)) == inspect.signature(
            getattr(pipeline.Repository, name)
        )
    for name in ("load_input", "begin_batch_validation", "load_batch_checkpoint",
                 "persist_batch_result", "verify_batch_recovery"):
        protocol_sig = inspect.signature(getattr(contracts.BatchETLRepositoryProtocol, name))
        impl_sig = inspect.signature(getattr(SQLiteETLRepository, name))
        for param_name, param in protocol_sig.parameters.items():
            assert param_name in impl_sig.parameters
            assert param.kind == impl_sig.parameters[param_name].kind


@pytest.mark.parametrize("package,names,module", [
    ("etl", ("ETLPipeline",), "etl.pipeline"),
])
def test_lazy_legacy_public_exports_remain_identical(package, names, module):
    public = importlib.import_module(f"supply_chain_analytics.{package}")
    implementation = importlib.import_module(f"supply_chain_analytics.{module}")
    for name in names:
        assert name in public.__all__ and name in dir(public)
        assert getattr(public, name) is getattr(implementation, name)
        assert getattr(public, name) is getattr(public, name)
    with pytest.raises(AttributeError, match="no attribute"):
        getattr(public, "unknown_contract_export")


@pytest.mark.parametrize("modules", [
    ("database", "etl", "loading", "kpi"),
    ("ingestion.contracts", "loading.contracts", "kpi.metadata", "etl.contracts"),
    ("ingestion.service", "sqlite_ops.ingestion"),
    ("loading.mapper", "sqlite_poc_schema"),
    ("sqlite_poc_kpi", "sqlite_ops.kpi", "ai.prompts"),
])
def test_neutral_imports_do_not_load_postgresql_or_provider_implementations(modules):
    # A fresh interpreter prevents previously cached modules from hiding an eager
    # dependency. Block whole SQLAlchemy/driver/provider packages, not just connects.
    script = '''
import importlib.abc
import importlib
import socket
import sqlite3
import sys
sys.path.insert(0, sys.argv[1])
blocked = (
    'psycopg', 'sqlalchemy', 'alembic', 'groq',
    'supply_chain_analytics.database.connection',
    'supply_chain_analytics.database.tables',
    'supply_chain_analytics.etl.repository',
    'supply_chain_analytics.etl.pipeline',
    'supply_chain_analytics.loading.repository',
    'supply_chain_analytics.loading.loader',
    'supply_chain_analytics.kpi.service',
    'supply_chain_analytics.ai.repository',
    'supply_chain_analytics.ai.service',
    'supply_chain_analytics.orchestration.worker',
)
def forbidden(*args, **kwargs):
    raise AssertionError('No database or network I/O in an import probe')
socket.socket.connect = socket.create_connection = sqlite3.connect = forbidden
class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + '.') for name in blocked):
            raise AssertionError('Forbidden dependency: ' + fullname)
sys.meta_path.insert(0, Blocker())
for name in sys.argv[2:]:
    importlib.import_module('supply_chain_analytics.' + name)
assert not any(name == prefix or name.startswith(prefix + '.')
               for name in sys.modules for prefix in blocked)
'''
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(ROOT / "src"), *modules],
        capture_output=True, text=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
