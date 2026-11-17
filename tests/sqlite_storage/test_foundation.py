"""Disposable local SQLite only; no settings, PostgreSQL or production files."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import socket
import sqlite3
from uuid import uuid4

import pytest

from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.database import sqlite_schema as schema
from supply_chain_analytics.sqlite_poc_schema import (
    ANALYTICAL_VIEWS, BUSINESS_TABLES, encode_scaled_decimal, decode_scaled_decimal,
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Foundation tests forbid network access')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def location(tmp_path):
    # The immediate parent is private and owned; real ACL/mount checks run.
    tmp_path.chmod(0o700)
    root = tmp_path / 'permanent'
    return root / 'application.sqlite', dict(root=root, scratch_root=tmp_path / 'scratch')


def initialize(location):
    path, parameters = location
    storage.initialize_database(path, **parameters)
    return path, parameters


def run(db):
    value = str(uuid4())
    db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?, 'folder','small.csv','RECEIVED')", (value,))
    return value


def test_complete_schema_versions_settings_and_reopen(location):
    path, params = initialize(location)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert not params['scratch_root'].exists()
    with closing(storage.open_database(path, **params)) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        assert names == (set(BUSINESS_TABLES) | set(schema.OPERATIONAL_TABLES) | set(schema.QUOTE_TABLES)
                         | {'schema_migrations'})
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='view'")} == set(ANALYTICAL_VIEWS)
        assert db.execute('PRAGMA user_version').fetchone() == (schema.REVISION,)
        assert db.execute('PRAGMA application_id').fetchone() == (schema.APPLICATION_ID,)
        for name, expected in [('foreign_keys', 1), ('synchronous', 2), ('temp_store', 1), ('busy_timeout', 5000)]:
            assert db.execute(f'PRAGMA {name}').fetchone()[0] == expected
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert db.execute("SELECT poc_valid_uuid('bad'),sca_sha256('bad',0)").fetchone() == (0, 0)
        identifier = run(db)
        db.execute("INSERT INTO customers VALUES ('C1','Customer','OEM',?,?)", (identifier, identifier))
    with closing(storage.open_database(path, read_only=True, **params)) as db:
        assert db.execute('SELECT customer_name FROM customers').fetchone() == ('Customer',)
        assert db.execute('SELECT ingestion_run_id FROM ingestion_runs').fetchone() == (identifier,)
        for name in ANALYTICAL_VIEWS:
            db.execute(f'SELECT * FROM {name}').fetchall()
        with pytest.raises(sqlite3.OperationalError):
            run(db)


def test_missing_open_and_upgrade_never_create(location):
    path, params = location
    params['root'].mkdir(mode=0o700)
    for function in (storage.open_database, storage.upgrade_database):
        with pytest.raises(storage.SQLiteStorageError, match='missing'):
            function(path, **params)
        assert not path.exists()


def test_initialize_never_replaces_and_upgrade_preserves_rows(location):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        identifier = run(db)
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        storage.initialize_database(path, **params)
    assert path.read_bytes() == before
    storage.upgrade_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        assert db.execute('SELECT ingestion_run_id FROM ingestion_runs').fetchone() == (identifier,)
    for target in (0, 1, 3, -1, True):
        with pytest.raises(storage.SQLiteStorageError, match='Unsupported target'):
            storage.upgrade_database(path, target=target, **params)


@pytest.mark.parametrize('alteration', ['foreign', 'future', 'history', 'drift'])
def test_incompatible_or_tampered_database_rejected(location, alteration):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        if alteration == 'foreign':
            db.execute('PRAGMA application_id=0')
        elif alteration == 'future':
            db.execute('PRAGMA user_version=99')
        elif alteration == 'history':
            db.execute("UPDATE schema_migrations SET ddl_sha256=?", ('0' * 64,))
        else:
            db.execute('DROP VIEW vw_inventory_health')
    for function in (storage.open_database, storage.upgrade_database):
        with pytest.raises(storage.SQLiteStorageError):
            function(path, **params)


def test_constraints_on_ops_and_business(location):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        identifier = run(db)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO customers VALUES ('C1',NULL,NULL,?,?)", (str(uuid4()), identifier))
        db.execute("INSERT INTO products VALUES ('P1',NULL,NULL,?, ?, ?)",
                   (encode_scaled_decimal('products', 'default_unit_weight_kg', Decimal('1.25')), identifier, identifier))
        assert decode_scaled_decimal('products', 'default_unit_weight_kg', db.execute('SELECT default_unit_weight_kg FROM products').fetchone()[0]) == Decimal('1.25')
        invalid = [
            ("UPDATE ingestion_runs SET accepted_row_count=-1", ()),
            ("UPDATE ingestion_runs SET status=' '", ()),
            ("UPDATE ingestion_runs SET started_at='2026-01-01'", ()),
            ("INSERT INTO products VALUES ('P2',NULL,NULL,-1,?,?)", (identifier, identifier)),
            ("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES ('bad','folder','x','RECEIVED')", ()),
            ("UPDATE ingestion_runs SET duplicate_row_count='text'", ()),
        ]
        for sql, values in invalid:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, values)
        file_id = str(uuid4())
        sql = 'INSERT INTO ingestion_files(file_id,checksum_sha256,original_filename,archived_path,file_size_bytes,source_type) VALUES (?,?,\'x.csv\',\'x.csv\',1,\'folder\')'
        db.execute(sql, (file_id, 'a' * 64))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, (str(uuid4()), 'a' * 64))
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_checkpoint_masks_and_json_constraints(location):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        identifier = run(db)
        fields = 'ingestion_run_id,accepted_sha256,dq_sha256,transformation_version,settings_sha256,batch_status,source_row_count,accepted_row_count,quarantined_row_count,duplicate_row_count,dq_event_count,invalid_mask_order'
        sql = f'INSERT INTO etl_checkpoints({fields}) VALUES (?,?,?,?,?,\'READY_FOR_LOADING\',15,12,1,2,3,?)'
        version = 'm4-v2:' + 'a' * 64 + ':' + 'b' * 64
        for mask in (None, '[]', '[null]', '{"bad":1}', 'not-json'):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, (identifier, 'a' * 64, 'b' * 64, version, 'c' * 64, mask))
        from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
        db.execute(sql, (identifier, 'a' * 64, 'b' * 64, version, 'c' * 64, json.dumps(process_mask_order())))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO quarantined_records(ingestion_run_id,source_row_number,record_type,raw_record,reason_code,resolution_status) VALUES (?,2,'order','bad','MISSING','OPEN')", (identifier,))
        db.execute("INSERT INTO quarantined_records(ingestion_run_id,source_row_number,record_type,raw_record,reason_code,resolution_status) VALUES (?,2,'order','{}','MISSING','OPEN')", (identifier,))
        db.execute("INSERT INTO data_quality_events(ingestion_run_id,source_row_number,record_type,rule_code,issue_type,severity,action,before_value) VALUES (?,2,'order','RULE','missing','WARNING','FLAG','null')", (identifier,))


def test_failed_initialization_retains_owned_empty_file_and_explicit_upgrade_recovers(location, monkeypatch):
    path, params = location
    original = schema.MIGRATIONS[1]
    monkeypatch.setitem(schema.MIGRATIONS, 1, (*original, 'INVALID SQL'))
    with pytest.raises(sqlite3.OperationalError):
        storage.initialize_database(path, **params)
    assert path.exists()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchall() == []
        assert db.execute('PRAGMA user_version').fetchone() == (0,)
    with pytest.raises(storage.SQLiteStorageError):
        storage.open_database(path, **params)
    monkeypatch.setitem(schema.MIGRATIONS, 1, original)
    storage.upgrade_database(path, **params)
    storage.open_database(path, **params).close()


@pytest.mark.parametrize('kind', ['overlap', 'relative', 'symlink', 'hardlink', 'permissions', 'sidecar'])
def test_security_rejections(location, kind):
    path, params = initialize(location)
    if kind == 'overlap':
        params['scratch_root'] = params['root'] / 'scratch'
    elif kind == 'relative':
        path = Path('relative.sqlite')
    elif kind == 'symlink':
        target = path.with_name('link.sqlite')
        target.symlink_to(path)
        path = target
    elif kind == 'hardlink':
        os.link(path, path.with_name('alias.sqlite'))
    elif kind == 'permissions':
        path.chmod(0o644)
    else:
        path.with_name(path.name + '-journal').write_bytes(b'unsafe')
        path.with_name(path.name + '-journal').chmod(0o644)
    with pytest.raises((storage.SQLiteStorageError, ETLTechnicalError)):
        storage.open_database(path, **params)


def test_operational_timestamp_canonicalization():
    timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert storage.encode_utc(timestamp) == '2026-01-01T00:00:00.000000Z'
    with pytest.raises(ValueError):
        storage.encode_utc(timestamp.replace(tzinfo=None))


def test_all_business_tables_persist_existing_fixture_and_validate_views(location, monkeypatch):
    from tests import sqlite_fixture_rows as fixtures
    path, params = initialize(location)
    def permanent_run(db, run_id):
        value = str(run_id)
        db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?,'folder','small.csv','RECEIVED')", (value,))
        return value
    monkeypatch.setattr(fixtures, '_insert_run', permanent_run)
    with closing(storage.open_database(path, **params)) as db:
        fixtures._insert_business_fixture(db)
    with closing(storage.open_database(path, read_only=True, **params)) as db:
        for name in BUSINESS_TABLES:
            assert db.execute(f'SELECT count(*) FROM {name}').fetchone() == (1,)
            for fk in db.execute(f'PRAGMA foreign_key_list({name})'):
                assert fk[2] != 'prototype_runs'
        for name in ANALYTICAL_VIEWS:
            assert len(db.execute(f'SELECT * FROM {name}').fetchall()) == 1


OPERATIONAL_COLUMNS = {
    'ingestion_files': {
        'file_id', 'checksum_sha256', 'original_filename', 'archived_path', 'file_size_bytes', 'source_type', 'created_at',
    },
    'ingestion_runs': {
        'ingestion_run_id', 'file_id', 'source_type', 'source_identifier', 'original_filename',
        'status', 'source_row_count', 'accepted_row_count', 'quarantined_row_count',
        'duplicate_row_count', 'error_count', 'warning_count', 'replay_of_run_id',
        'received_at', 'started_at', 'completed_at', 'failure_code', 'failure_message',
    },
    'etl_checkpoints': {
        'ingestion_run_id', 'accepted_sha256', 'dq_sha256', 'transformation_version',
        'settings_sha256', 'invalid_mask_order', 'batch_status', 'source_row_count',
        'accepted_row_count', 'quarantined_row_count', 'duplicate_row_count', 'dq_event_count', 'created_at',
    },
    'quarantined_records': {
        'quarantine_id', 'ingestion_run_id', 'source_row_number', 'record_type', 'business_key',
        'raw_record', 'reason_code', 'reason_message', 'resolution_status', 'created_at', 'resolved_at',
    },
    'data_quality_events': {
        'event_id', 'ingestion_run_id', 'source_row_number', 'record_type', 'business_key',
        'field_name', 'rule_code', 'issue_type', 'severity', 'action', 'before_value',
        'after_value', 'message', 'quarantine_id', 'created_at',
    },
    'ai_insight_generations': {
        'generation_id', 'ingestion_run_id', 'request_key', 'filter_hash', 'evidence_hash',
        'generation_no', 'status', 'evidence_snapshot', 'validated_output', 'model_id',
        'prompt_version', 'schema_version', 'prompt_tokens', 'completion_tokens',
        'total_tokens', 'safe_error_code', 'created_at', 'started_at', 'lease_expires_at', 'finished_at',
    },
}


def test_operational_columns_cover_existing_contract(location):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        for name in schema.OPERATIONAL_TABLES:
            assert OPERATIONAL_COLUMNS[name] == {
                row[1] for row in db.execute(f'PRAGMA table_info({name})')}


def test_ai_bounds_unique_pending_and_state_constraints(location):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        identifier = run(db)
        sql = '''INSERT INTO ai_insight_generations(
            generation_id,ingestion_run_id,request_key,filter_hash,evidence_hash,
            generation_no,status,evidence_snapshot,model_id,prompt_version,schema_version,
            created_at,started_at,lease_expires_at)
            VALUES (?,?,?,?,?,?,'PENDING',?,'model','prompt','v1',?,?,?)'''
        start, end = '2026-01-01T00:00:00.000000Z', '2026-01-01T00:02:00.000000Z'
        def values(number, evidence='{}'):
            return (str(uuid4()), identifier, 'a'*64, 'b'*64, 'c'*64, number, evidence, start, start, end)
        for bad in ('[]', 'null', 'not-json', '{"x":NaN}', json.dumps({'x': 'z'*16384})):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, values(1, bad))
        db.execute(sql, values(1))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, values(2))  # One unresolved claim per request.
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE ai_insight_generations SET status='SUCCEEDED'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute('UPDATE ai_insight_generations SET total_tokens=-1')
        db.execute("UPDATE ai_insight_generations SET status='SUCCEEDED',finished_at=?,validated_output='{}'", (end,))
        db.execute(sql, values(2))
    with closing(storage.open_database(path, **params)) as db:
        assert db.execute('SELECT count(*) FROM ai_insight_generations').fetchone() == (2,)


def test_connection_without_validation_functions_cannot_write(location):
    path, params = initialize(location)
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(sqlite3.OperationalError, match='unknown function'):
            db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?,'folder','x','RECEIVED')", (str(uuid4()),))


def test_schema_matches_reused_poc_business_rules_exactly():
    from supply_chain_analytics.sqlite_poc_schema import TABLE_DDL, VIEW_DDL
    sql = schema.MIGRATIONS[1]
    for statement in TABLE_DDL[1:]:
        assert statement.replace('REFERENCES prototype_runs(ingestion_run_id)',
                                 'REFERENCES ingestion_runs(ingestion_run_id)') in sql
    assert all(statement in sql for statement in VIEW_DDL)


def test_registered_upgrade_path_preserves_data_and_is_explicit(location, monkeypatch):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        identifier = run(db)
    # Simulates a future reviewed migration; no revision 3 ships in production.
    monkeypatch.setitem(schema.MIGRATIONS, 3, ('CREATE INDEX ix_test_upgrade ON ingestion_runs(original_filename)',))
    monkeypatch.setattr(storage, 'REVISION', 3)
    with pytest.raises(storage.SQLiteStorageError, match='explicit reviewed upgrade'):
        storage.open_database(path, **params)
    storage.upgrade_database(path, target=3, **params)
    with closing(storage.open_database(path, **params)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (3,)
        assert db.execute('SELECT ingestion_run_id FROM ingestion_runs').fetchone() == (identifier,)
        assert db.execute('SELECT count(*) FROM schema_migrations').fetchone() == (3,)
    storage.upgrade_database(path, target=3, **params)


def test_registered_upgrade_failure_rolls_back_existing_data_and_schema(location, monkeypatch):
    path, params = initialize(location)
    with closing(storage.open_database(path, **params)) as db:
        identifier = run(db)
    monkeypatch.setitem(schema.MIGRATIONS, 3, (
        'CREATE INDEX ix_failed_upgrade ON ingestion_runs(original_filename)', 'INVALID SQL'))
    monkeypatch.setattr(storage, 'REVISION', 3)
    with pytest.raises(sqlite3.OperationalError):
        storage.upgrade_database(path, target=3, **params)
    monkeypatch.setattr(storage, 'REVISION', 2)
    with closing(storage.open_database(path, **params)) as db:
        assert db.execute('SELECT ingestion_run_id FROM ingestion_runs').fetchone() == (identifier,)
        assert db.execute('PRAGMA user_version').fetchone() == (2,)
        assert db.execute("SELECT name FROM sqlite_schema WHERE name='ix_failed_upgrade'").fetchall() == []
