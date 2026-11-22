"""Explicit permanent SQLite initialization/open/upgrade for local application storage.

All callers supply an absolute private storage root and a separate scratch root.
No environment URL is read. Ordinary foundation opens still expect DELETE;
the application reliability worker explicitly activates and requests WAL.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import errno
import stat
import sys
import json
import os
from pathlib import Path
import re
import sqlite3

from supply_chain_analytics.database.sqlite_schema import APPLICATION_ID, MIGRATIONS, REVISION
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.schemas import (
    INTEGER_COLUMNS, NUMERIC_COLUMNS, BOOLEAN_COLUMNS, DATE_COLUMNS, TIMESTAMP_COLUMNS,
)
from supply_chain_analytics.sqlite_poc_schema import configure_connection


class SQLiteStorageError(RuntimeError):
    """Permanent storage is unsafe, missing, foreign or incompatible."""


def _require(condition, message):
    if not condition:
        raise SQLiteStorageError(message)


def default_database_path() -> Path:
    """Suggested path only; calling this never creates directories or databases."""
    return Path(__file__).resolve().parents[3] / 'storage' / 'database' / 'application.sqlite'


def encode_utc(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Operational timestamp must be timezone-aware')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _utc(value):
    try:
        return int(isinstance(value, str) and len(value) == 27 and value.endswith('Z') and
                   encode_utc(datetime.fromisoformat(value.replace('Z', '+00:00'))) == value)
    except (ValueError, TypeError):
        return 0


def _sha(value, insensitive):
    return int(isinstance(value, str) and re.fullmatch(
        '[0-9a-fA-F]{64}' if insensitive else '[0-9a-f]{64}', value) is not None)


def _json_object(value):
    try:
        if not isinstance(value, str) or len(value.encode()) > 16384:
            return 0
        parsed = json.loads(value)
        json.dumps(parsed, allow_nan=False)
        # Match the existing conservative JSONB text-size contract, while using
        # ordinary JSON TEXT storage. Imports no provider or database factory.
        from supply_chain_analytics.ai.models import jsonb_text_bytes
        return int(isinstance(parsed, dict) and len(value.encode()) <= 16384 and
                   jsonb_text_bytes(parsed) <= 16384)
    except (ValueError, TypeError, UnicodeError):
        return 0


def _checkpoint(version, mask):
    try:
        if mask is None:
            return int(not version.startswith('m4-v2:'))
        values = json.loads(mask)
        expected = INTEGER_COLUMNS | NUMERIC_COLUMNS | BOOLEAN_COLUMNS | DATE_COLUMNS | TIMESTAMP_COLUMNS
        return int(re.fullmatch(r'm4-v2:[0-9a-f]{64}:[0-9a-f]{64}', version) is not None and
                   isinstance(values, list) and all(isinstance(item, str) for item in values) and
                   len(values) == len(expected) and set(values) == expected)
    except (ValueError, TypeError, AttributeError):
        return 0


def _configure(db, *, read_only, journal_mode="DELETE", busy_timeout_ms=5000):
    _require(type(busy_timeout_ms) is int and 0 <= busy_timeout_ms <= 5000, "Invalid busy timeout")
    _require(journal_mode in {None, "DELETE", "WAL"}, "Unsupported journal policy")
    _require(sqlite3.sqlite_version_info >= (3, 37, 0), 'SQLite 3.37 or newer required')
    _require(db.execute("SELECT json_valid('{}')").fetchone()[0] == 1, 'SQLite JSON support required')
    configure_connection(db)  # Reuses all reviewed POC business validation UDFs.
    for name, arity, function in (
        ('sca_valid_utc', 1, _utc), ('sca_sha256', 2, _sha),
        ('sca_json_object', 1, _json_object), ('sca_valid_checkpoint', 2, _checkpoint),
    ):
        db.create_function(name, arity, function, deterministic=True)
    db.enable_load_extension(False)
    db.execute(f'PRAGMA busy_timeout={busy_timeout_ms}')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA cache_size=-4096')
    db.execute('PRAGMA temp_store=FILE')
    db.execute('PRAGMA recursive_triggers=ON')
    actual = db.execute('PRAGMA journal_mode').fetchone()[0].upper()
    _require(actual in {'DELETE','WAL'} and (journal_mode is None or actual == journal_mode),
             'Unsupported persistent journal mode')
    db.execute('PRAGMA mmap_size=0')
    db.execute('PRAGMA wal_autocheckpoint=1000')
    _require(db.execute('PRAGMA synchronous').fetchone()[0] == 2, 'Full durability unavailable')
    db.execute(f'PRAGMA query_only={int(read_only)}')


def _verify_database_files(path):
    """Verify live DB files without dropping SQLite's POSIX inode locks.

    Closing any separately opened FD for a locked inode drops all POSIX record
    locks held by this process on it. Directory handles are safe; file stat and
    xattr syscalls therefore must NOT open/close the database, WAL or SHM file.
    """
    if sys.platform != 'linux':
        spool._verify_workspace_files(path)
        return
    allowed = {path.name, *(path.name + suffix for suffix in ('-journal','-wal','-shm'))}
    spool._acl(path.parent)
    found = False
    with os.scandir(path.parent) as entries:
        for entry in entries:
            _require(entry.name in allowed, 'Unexpected permanent database directory entry')
            target = path.parent / entry.name
            spool._safe_component(target)
            try:
                before = target.lstat()
                _require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid() and
                         stat.S_IMODE(before.st_mode) == 0o600 and before.st_nlink == 1,
                         'Unsafe permanent database file ownership, mode or links')
                for attribute in ('system.posix_acl_access','system.posix_acl_default'):
                    try:
                        os.getxattr(target, attribute, follow_symlinks=False)
                    except OSError as error:
                        _require(error.errno == errno.ENODATA, 'Database ACL cannot be verified')
                    else:
                        raise SQLiteStorageError('Extended database ACL is not permitted')
                after = target.lstat()
                _require((before.st_dev,before.st_ino) == (after.st_dev,after.st_ino),
                         'Database file changed during security verification')
                found |= entry.name == path.name
            except FileNotFoundError:
                # SQLite may remove a sidecar when its last connection closes.
                _require(entry.name != path.name, 'Permanent database disappeared')
    _require(found, 'Permanent database is missing')


def _paths(path, root, scratch_root, *, create=False):
    path, root, scratch_root = Path(path), Path(root), Path(scratch_root)
    for item in (path, root, scratch_root):
        spool._safe_component(item)
    root_real, scratch_real = root.resolve(), scratch_root.resolve()
    _require(not root_real.is_relative_to(scratch_real) and
             not scratch_real.is_relative_to(root_real), 'Permanent and scratch roots must be disjoint')
    _require(path.parent == root and path.name not in ('', '.', '..'), 'Database must be directly inside storage root')
    if create:
        spool._prepare_root(root)  # Creates only a new private root; never chmods existing paths.
    else:
        _require(root.is_dir(), 'Permanent storage root is missing')
        spool._verify_ntfs(root)
        spool._acl(root.parent, parent=True)
        spool._acl(root)
    if path.exists():
        _require(path.is_file(), 'Database is not a regular file')
        _verify_database_files(path)
    return path


def _digest(statements):
    return hashlib.sha256('\n'.join(statements).encode()).hexdigest()


def _catalog(db):
    return {(kind, name): sql for kind, name, sql in db.execute(
        "SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL")}


def _expected(revision):
    result = {}
    for number in range(1, revision + 1):
        for sql in MIGRATIONS[number]:
            match = re.match(r'CREATE (UNIQUE )?(TABLE|INDEX|VIEW) (\w+)', sql)
            _require(match is not None, 'Unsupported migration statement')
            result[(match[2].lower(), match[3])] = sql
    return result


def _validate(db, *, expected_revision=None):
    _require(db.execute('PRAGMA application_id').fetchone()[0] == APPLICATION_ID, 'Foreign database identity')
    version = db.execute('PRAGMA user_version').fetchone()[0]
    expected_revision = REVISION if expected_revision is None else expected_revision
    _require(version == expected_revision, 'Schema version differs; explicit reviewed upgrade required')
    rows = db.execute('SELECT revision,ddl_sha256 FROM schema_migrations ORDER BY revision').fetchall()
    _require(rows == [(i, _digest(MIGRATIONS[i])) for i in range(1, version + 1)], 'Migration history differs')
    _require(_catalog(db) == _expected(version), 'Schema drift detected')
    _require(db.execute('PRAGMA foreign_key_check').fetchone() is None, 'Foreign key integrity failed')


def _open(path, root, scratch_root, *, read_only=False, journal_mode="DELETE", busy_timeout_ms=5000):
    path = _paths(path, root, scratch_root)
    _require(path.exists(), 'Permanent database is missing; initialize explicitly')
    before = path.stat()
    db = sqlite3.connect(path.as_uri() + ('?mode=ro' if read_only else '?mode=rw'),
                         uri=True, isolation_level=None, timeout=5)
    try:
        _configure(db, read_only=read_only, journal_mode=journal_mode, busy_timeout_ms=busy_timeout_ms)
        after = path.stat()
        _require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino), 'Database identity changed')
        _paths(path, root, scratch_root)
        return db
    except BaseException:
        db.close()
        raise


def open_database(path: Path, *, root: Path, scratch_root: Path, read_only=False, journal_mode="DELETE", busy_timeout_ms=5000):
    """Open an existing, current schema. Never initialize or upgrade on startup."""
    _require(journal_mode in {"DELETE", "WAL"}, "Explicit journal policy required")
    db = _open(path, root, scratch_root, read_only=read_only, journal_mode=journal_mode, busy_timeout_ms=busy_timeout_ms)
    try:
        db.execute('BEGIN')
        _validate(db)
        db.execute('COMMIT')
        return db
    except BaseException:
        db.close()
        raise


def _upgrade(db, target):
    _require(type(target) is int and target == REVISION, 'Unsupported target revision')
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(db.execute('PRAGMA application_id').fetchone()[0] == APPLICATION_ID, 'Foreign database identity')
        current = db.execute('PRAGMA user_version').fetchone()[0]
        _require(0 <= current <= target, 'Unsupported schema version or downgrade')
        if current:
            _validate(db, expected_revision=current)  # Verify the old revision before any DDL.
        else:
            _require(not _catalog(db), 'Unversioned database contains objects')
        for revision in range(current + 1, target + 1):
            _require(revision in MIGRATIONS, 'Missing migration path')
            for sql in MIGRATIONS[revision]:
                db.execute(sql)
            db.execute('INSERT INTO schema_migrations(revision,ddl_sha256) VALUES (?,?)',
                       (revision, _digest(MIGRATIONS[revision])))
            db.execute(f'PRAGMA user_version={revision}')
        _validate(db)
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise


def initialize_database(path: Path, *, root: Path, scratch_root: Path):
    """Exclusively create new storage, atomically install revision 1, then close.

    On failure the owned file is retained, never deleted automatically. A marked
    empty revision-0 file can be recovered using the explicit upgrade API.
    """
    path = _paths(path, root, scratch_root, create=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    os.close(fd)
    spool._acl(path)
    db = _open(path, root, scratch_root)
    try:
        db.execute(f'PRAGMA application_id={APPLICATION_ID}')
        _upgrade(db, REVISION)
    finally:
        db.close()


def upgrade_database(path: Path, *, root: Path, scratch_root: Path, target=REVISION):
    """Explicit upgrade only. Reject foreign, drifted, newer and unsupported DBs."""
    db = _open(path, root, scratch_root)
    try:
        _upgrade(db, target)
    finally:
        db.close()


def main():
    """Operator-only schema actions; never invoked by application startup."""
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('initialize', 'upgrade', 'check'))
    parser.add_argument('path', type=Path)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--scratch-root', type=Path, required=True)
    args = parser.parse_args()
    parameters = dict(root=args.root, scratch_root=args.scratch_root)
    if args.action == 'initialize':
        initialize_database(args.path, **parameters)
    elif args.action == 'upgrade':
        upgrade_database(args.path, **parameters)
    else:
        open_database(args.path, read_only=True, **parameters).close()
    print(f'SQLite schema revision {REVISION}: {args.action} successful')


if __name__ == '__main__':
    main()
