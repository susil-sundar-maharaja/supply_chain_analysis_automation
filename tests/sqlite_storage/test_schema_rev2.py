"""QUOTE-M2 S1: additive SQLite schema revision 2 (quote tables).

Disposable local SQLite only; no settings, network, PostgreSQL or real databases.
"""
from contextlib import closing
import hashlib
import json
import re
import socket
import sqlite3
from uuid import uuid4

import pytest

from supply_chain_analytics.database import sqlite_schema as schema
from supply_chain_analytics.database import sqlite_storage as storage

# Independent source of truth: the reviewed revision-1 DDL digest (DESIGN.md §1).
REVISION_1_DIGEST = 'e03f9e9396f311a50edb44a7f96b35c761ec8347a171733f9578de61b291968d'
# Pinned at QUOTE-M2 S1 so the composed revision-2 DDL text can never drift silently.
REVISION_2_DIGEST = '444f485110075b28e88feda118bb9d158639ec50621bf936a82359de3ac380db'
QUOTE_TABLES = {'carrier_quotes', 'carrier_quote_history', 'quote_files',
                'quote_intake_runs', 'quote_quarantine'}
QUOTE_INDEXES = {'ux_quote_runs_applied', 'ix_quote_runs_source', 'ix_quote_runs_unresolved',
                 'ix_carrier_quotes_run', 'ix_quote_history_key', 'ix_quote_history_archived_by'}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Schema tests forbid network access')
    from tests.sqlite_fixture_rows import prohibit_postgresql
    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.fixture
def location(tmp_path):
    tmp_path.chmod(0o700)
    root = tmp_path / 'permanent'
    return root / 'application.sqlite', dict(root=root, scratch_root=tmp_path / 'scratch')


def revision1_database(location, monkeypatch):
    """Create storage exactly as the pre-QUOTE-M2 code did (revision 1 only)."""
    path, params = location
    monkeypatch.setattr(storage, 'REVISION', 1)
    storage.initialize_database(path, **params)
    monkeypatch.setattr(storage, 'REVISION', schema.REVISION)
    return path, params


def revision1_tables():
    """Revision-1 data tables; schema_migrations gains its revision-2 row by design."""
    return [re.match(r'CREATE TABLE (\w+)', sql)[1] for sql in schema.MIGRATIONS[1]
            if sql.startswith('CREATE TABLE') and not sql.startswith('CREATE TABLE schema_migrations')]


def content_digest(db, tables):
    digest = hashlib.sha256()
    for name in tables:
        digest.update(name.encode())
        for row in db.execute(f'SELECT * FROM {name} ORDER BY 1'):
            digest.update(json.dumps(list(row)).encode())
    return digest.hexdigest()


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def seed(db):
    """Masters plus one received quote file/run; returns the run id and checksum."""
    shipment_run = str(uuid4())
    db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) "
               "VALUES (?, 'folder','small.csv','RECEIVED')", (shipment_run,))
    db.execute("INSERT INTO carriers VALUES ('CAR1','Carrier',?,?)", (shipment_run, shipment_run))
    db.execute("INSERT INTO customers VALUES ('C1','Customer','OEM',?,?)", (shipment_run, shipment_run))
    return add_run(db)


def add_run(db, status='RECEIVED', name='quotes.xlsx'):
    file_id, run_id, checksum = str(uuid4()), str(uuid4()), sha(str(uuid4()))
    db.execute('INSERT INTO quote_files(file_id,checksum_sha256,original_filename,archived_path,file_size_bytes) '
               'VALUES (?,?,?,?,?)', (file_id, checksum, name, f'archive/2026/11/{checksum}__{name}', 100))
    db.execute('INSERT INTO quote_intake_runs(intake_run_id,file_id,checksum_sha256,source_identifier,'
               'original_filename,status) VALUES (?,?,?,?,?,?)',
               (run_id, file_id, checksum, name, name, status))
    return run_id, checksum


QUOTE_COLUMNS = ('carrier_id', 'customer_id', 'customer_key', 'origin', 'destination', 'rate_per_kg_inr',
                 'extra_charges_per_kg_inr', 'extra_charges_note', 'quote_date', 'intake_run_id',
                 'source_file_sha256', 'source_row_number')


def quote(run_id, checksum, **changes):
    values = dict(carrier_id='CAR1', customer_id='C1', customer_key='C1', origin='Pune',
                  destination='Delhi', rate_per_kg_inr=130_000, extra_charges_per_kg_inr=0,
                  extra_charges_note=None, quote_date='2026-09-05', intake_run_id=run_id,
                  source_file_sha256=checksum, source_row_number=2)
    values.update(changes)
    return values


def insert(db, table, values):
    names = ','.join(values)
    db.execute(f'INSERT INTO {table} ({names}) VALUES ({",".join("?" for _ in values)})',
               tuple(values.values()))


def test_revision1_ddl_is_unchanged_and_revision2_is_additive_only():
    assert storage._digest(schema.MIGRATIONS[1]) == REVISION_1_DIGEST
    assert storage._digest(schema.MIGRATIONS[2]) == REVISION_2_DIGEST
    assert schema.REVISION == 2
    assert set(schema.QUOTE_TABLES) == QUOTE_TABLES
    assert not set(schema.QUOTE_TABLES) & set(schema.OPERATIONAL_TABLES)
    for sql in schema.MIGRATIONS[2]:
        assert re.match(r'CREATE (UNIQUE )?(TABLE|INDEX) \w+', sql), sql
        assert 'TRIGGER' not in sql.upper() and 'ALTER' not in sql.upper()
        assert not sql.startswith('CREATE TABLE') or sql.endswith('STRICT')


def test_fresh_initialize_installs_both_revisions_in_one_history(location):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, read_only=True, **params)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (2,)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        indexes = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='index'")}
        assert QUOTE_TABLES <= tables and QUOTE_INDEXES <= indexes
        assert db.execute('SELECT revision,ddl_sha256 FROM schema_migrations ORDER BY revision').fetchall() == [
            (1, REVISION_1_DIGEST), (2, REVISION_2_DIGEST)]
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)


def test_revision1_database_fails_closed_until_explicit_upgrade_preserving_contents(location, monkeypatch):
    path, params = revision1_database(location, monkeypatch)
    monkeypatch.setattr(storage, 'REVISION', 1)
    with closing(storage.open_database(path, **params)) as db:
        run = str(uuid4())
        db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) "
                   "VALUES (?, 'folder','small.csv','RECEIVED')", (run,))
        db.execute("INSERT INTO customers VALUES ('C1','Customer','OEM',?,?)", (run, run))
        before = content_digest(db, revision1_tables())
        history = db.execute('SELECT * FROM schema_migrations').fetchall()
    monkeypatch.setattr(storage, 'REVISION', schema.REVISION)
    with pytest.raises(storage.SQLiteStorageError, match='explicit reviewed upgrade'):
        storage.open_database(path, **params)
    storage.upgrade_database(path, **params)
    with closing(storage.open_database(path, read_only=True, **params)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (2,)
        assert content_digest(db, revision1_tables()) == before
        assert all(db.execute(f'SELECT count(*) FROM {name}').fetchone() == (0,) for name in QUOTE_TABLES)
        assert db.execute('SELECT * FROM schema_migrations WHERE revision = 1').fetchall() == history
        assert db.execute('SELECT count(*) FROM schema_migrations').fetchone() == (2,)


def test_failed_revision2_upgrade_rolls_back_to_intact_revision1(location, monkeypatch):
    path, params = revision1_database(location, monkeypatch)
    monkeypatch.setitem(schema.MIGRATIONS, 2, (*schema.MIGRATIONS[2], 'INVALID SQL'))
    with pytest.raises(sqlite3.OperationalError):
        storage.upgrade_database(path, **params)
    monkeypatch.setattr(storage, 'REVISION', 1)
    with closing(storage.open_database(path, read_only=True, **params)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (1,)
        names = {row[0] for row in db.execute('SELECT name FROM sqlite_schema')}
        assert not names & (QUOTE_TABLES | QUOTE_INDEXES)


@pytest.mark.parametrize('drop', ['DROP INDEX ux_quote_runs_applied', 'DROP TABLE quote_quarantine'])
def test_missing_revision2_object_is_schema_drift(location, drop):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        db.execute(drop)
    with pytest.raises(storage.SQLiteStorageError, match='drift'):
        storage.open_database(path, **params)


def test_valid_current_history_and_quarantine_rows_are_accepted(location):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        run_id, checksum = seed(db)
        insert(db, 'carrier_quotes', quote(run_id, checksum))
        insert(db, 'carrier_quotes', quote(run_id, checksum, customer_id=None, customer_key='*',
                                           source_row_number=3, extra_charges_per_kg_inr=5000,
                                           extra_charges_note='loading'))
        insert(db, 'carrier_quote_history', {**quote(run_id, checksum, quote_date='2026-09-01'),
               'history_reason': 'OLDER_IN_FILE', 'archived_by_run_id': run_id})
        insert(db, 'quote_quarantine', dict(intake_run_id=run_id, source_row_number=4,
               business_key='CAR1|*|Pune|Delhi', raw_record='{"carrier_id": "CAR1"}',
               reason_code='UNKNOWN_ORIGIN', reason_message='Origin is not a known shipment origin'))
        db.execute("UPDATE quote_intake_runs SET status='APPLIED',completed_at=?,source_row_count=4,"
                   "blank_row_count=0,duplicate_row_count=0,quarantined_row_count=1,current_row_count=2,"
                   "file_history_row_count=1,replaced_row_count=0,noop_row_count=0",
                   ('2026-11-17T00:00:00.000000Z',))
        assert db.execute('SELECT count(*) FROM carrier_quotes').fetchone() == (2,)
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


@pytest.mark.parametrize('changes', [
    dict(customer_key='*'),                                    # key must mirror customer
    dict(customer_id='*', customer_key='*'),                   # '*' is reserved for ALL
    dict(customer_id=None, customer_key='C1'),
    dict(customer_id='NOPE', customer_key='NOPE'),             # unknown customer FK
    dict(carrier_id='NOPE'),                                   # unknown carrier FK
    dict(rate_per_kg_inr=0), dict(rate_per_kg_inr=-1), dict(rate_per_kg_inr=1.5),
    dict(rate_per_kg_inr=100_000_000_000_000),
    dict(extra_charges_per_kg_inr=-1), dict(extra_charges_per_kg_inr=None),
    dict(extra_charges_note='x' * 501),
    dict(origin=' Pune'), dict(origin=''), dict(destination='Delhi '),
    dict(quote_date='2026-13-45'), dict(quote_date='05/09/2026'),
    dict(source_row_number=1),
    dict(source_file_sha256='0' * 64),                         # run/checksum mismatch FK
])
def test_current_quote_constraints_reject_bad_rows(location, changes):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        run_id, checksum = seed(db)
        with pytest.raises(sqlite3.IntegrityError):
            insert(db, 'carrier_quotes', quote(run_id, checksum, **changes))


def test_business_key_is_unique_including_all_customers(location):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        run_id, checksum = seed(db)
        for customer in ('C1', None):
            row = quote(run_id, checksum, customer_id=customer, customer_key=customer or '*')
            insert(db, 'carrier_quotes', row)
            with pytest.raises(sqlite3.IntegrityError):
                insert(db, 'carrier_quotes', {**row, 'source_row_number': 9})


@pytest.mark.parametrize('changes', [
    dict(history_reason='DELETED'),
    dict(history_reason='OLDER_IN_FILE', archived_by_run_id='other'),  # same-file rows only
    dict(archived_by_run_id=str(uuid4())),                             # unknown run FK
    dict(rate_per_kg_inr=0),
    dict(customer_key='*'),
])
def test_history_constraints_reject_bad_rows(location, changes):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        run_id, checksum = seed(db)
        other_run, _ = add_run(db, name='other.xlsx')
        row = {**quote(run_id, checksum), 'history_reason': 'REPLACED', 'archived_by_run_id': other_run}
        if changes.get('archived_by_run_id') == 'other':
            changes = {**changes, 'archived_by_run_id': other_run}
        with pytest.raises(sqlite3.IntegrityError):
            insert(db, 'carrier_quote_history', {**row, **changes})


@pytest.mark.parametrize('changes', [
    dict(raw_record='not json'), dict(raw_record='{"x": "' + 'y' * 8200 + '"}'),
    dict(reason_code='unknown_origin'), dict(reason_code=''), dict(reason_message=' '),
    dict(source_row_number=1), dict(intake_run_id=str(uuid4())),
])
def test_quarantine_constraints_reject_bad_rows(location, changes):
    path, params = location
    storage.initialize_database(path, **params)
    with closing(storage.open_database(path, **params)) as db:
        run_id, _ = seed(db)
        row = dict(intake_run_id=run_id, source_row_number=2, business_key=None, raw_record='{}',
                   reason_code='UNKNOWN_ORIGIN', reason_message='Unknown origin')
        insert(db, 'quote_quarantine', row)
        with pytest.raises(sqlite3.IntegrityError):
            insert(db, 'quote_quarantine', {**row, 'source_row_number': 3, **changes})
        with pytest.raises(sqlite3.IntegrityError):
            insert(db, 'quote_quarantine', row)  # one quarantine row per source row


def test_run_status_reconciliation_and_applied_checksum_uniqueness(location):
    path, params = location
    storage.initialize_database(path, **params)
    done = '2026-11-17T00:00:00.000000Z'
    counts = ("source_row_count=5,blank_row_count=1,duplicate_row_count=1,quarantined_row_count=1,"
              "current_row_count=1,file_history_row_count=1,replaced_row_count=3,noop_row_count={noop}")
    with closing(storage.open_database(path, **params)) as db:
        run_id, checksum = seed(db)
        for bad in ("status='DONE'", "status='APPLIED'",                      # no counts / completion
                    f"status='APPLIED',completed_at='{done}'," + counts.format(noop=1),  # 6 != 5
                    f"status='APPLIED',completed_at='{done}',source_row_count=0",       # NULL counts
                    f"status='APPLIED',completed_at='{done}'," + counts.format(noop=-1)):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f'UPDATE quote_intake_runs SET {bad} WHERE intake_run_id=?', (run_id,))
        db.execute(f"UPDATE quote_intake_runs SET status='APPLIED',completed_at='{done}',"
                   + counts.format(noop=0) + ' WHERE intake_run_id=?', (run_id,))
        second = str(uuid4())
        file_id = db.execute('SELECT file_id FROM quote_files').fetchone()[0]
        db.execute("INSERT INTO quote_intake_runs(intake_run_id,file_id,checksum_sha256,source_identifier,"
                   "original_filename,status) VALUES (?,?,?,'again.xlsx','again.xlsx','DUPLICATE')",
                   (second, file_id, checksum))
        with pytest.raises(sqlite3.IntegrityError):  # one APPLIED run per checksum
            db.execute(f"UPDATE quote_intake_runs SET status='APPLIED',completed_at='{done}',"
                       + counts.format(noop=0) + ' WHERE intake_run_id=?', (second,))
        with pytest.raises(sqlite3.IntegrityError):  # file and checksum are attached together
            db.execute("INSERT INTO quote_intake_runs(intake_run_id,file_id,source_identifier,"
                       "original_filename,status) VALUES (?,?,'x','x','RECEIVED')", (str(uuid4()), file_id))
        with pytest.raises(sqlite3.IntegrityError):  # duplicate archived checksum
            db.execute('INSERT INTO quote_files(file_id,checksum_sha256,original_filename,archived_path,'
                       "file_size_bytes) VALUES (?,?,'x.xlsx','archive/x.xlsx',1)", (str(uuid4()), checksum))
        with pytest.raises(sqlite3.IntegrityError):  # empty files are never archived
            db.execute('INSERT INTO quote_files(file_id,checksum_sha256,original_filename,archived_path,'
                       "file_size_bytes) VALUES (?,?,'x.xlsx','archive/x.xlsx',0)", (str(uuid4()), sha('z')))
