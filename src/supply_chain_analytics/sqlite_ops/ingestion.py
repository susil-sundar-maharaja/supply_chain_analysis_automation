"""M3 metadata semantics on SQLite; archive I/O remains in IngestionService."""
from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
from uuid import UUID

from supply_chain_analytics.ingestion.repository import FileRecord, RunRecord
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore, OperationalConflict, insert, update_run, now


def file_record(row):
    return FileRecord(UUID(row['file_id']), row['checksum_sha256'], row['original_filename'],
                      row['archived_path'], row['file_size_bytes']) if row else None


def run_record(row):
    return RunRecord(UUID(row['ingestion_run_id']), UUID(row['file_id']) if row['file_id'] else None,
                     row['source_identifier'], row['original_filename'], row['status']) if row else None


class SQLiteIngestionRepository:
    def __init__(self, store: SQLiteOperationalStore) -> None:
        self.store = store

    def get_run(self, run_id: UUID) -> RunRecord | None:
        with self.store.transaction() as db:
            return run_record(db.execute('SELECT * FROM ingestion_runs WHERE ingestion_run_id=?', (str(run_id),)).fetchone())

    def find_file_by_checksum(self, checksum_sha256: str) -> FileRecord | None:
        with self.store.transaction() as db:
            return file_record(db.execute('SELECT * FROM ingestion_files WHERE checksum_sha256=?', (checksum_sha256,)).fetchone())

    def find_run_by_source_identifier(self, source_identifier: str) -> RunRecord | None:
        with self.store.transaction() as db:
            return run_record(db.execute("SELECT * FROM ingestion_runs WHERE source_type='folder' AND source_identifier=? ORDER BY received_at DESC,ingestion_run_id DESC LIMIT 1", (source_identifier,)).fetchone())

    def create_run(self, *, run_id: UUID, source_identifier: str, original_filename: str, file_id: UUID | None = None, status: str = 'RECEIVED') -> RunRecord:
        with self.store.transaction(write=True) as db:
            row = db.execute('SELECT * FROM ingestion_runs WHERE ingestion_run_id=?', (str(run_id),)).fetchone()
            if row:
                # A completed receipt retry must not reset its status or lineage.
                if row['source_identifier'] != source_identifier or row['original_filename'] != original_filename or row['source_type'] != 'folder':
                    raise OperationalConflict('Run identity differs')
                if file_id is not None and row['file_id'] != str(file_id):
                    raise OperationalConflict('Run file identity differs')
                return run_record(row)
            prior = db.execute("SELECT * FROM ingestion_runs WHERE source_type='folder' AND source_identifier=? ORDER BY received_at DESC LIMIT 1", (source_identifier,)).fetchone()
            if prior:
                if prior['original_filename'] != original_filename:
                    raise OperationalConflict('Source identity differs')
                return run_record(prior)
            insert(db, 'ingestion_runs', dict(ingestion_run_id=str(run_id), file_id=str(file_id) if file_id else None,
                   source_type='folder', source_identifier=source_identifier, original_filename=original_filename, status=status))
            return run_record(db.execute('SELECT * FROM ingestion_runs WHERE ingestion_run_id=?', (str(run_id),)).fetchone())

    def attach_canonical_file(self, *, run_id: UUID, file_id: UUID, checksum_sha256: str, original_filename: str, archived_path: str, file_size_bytes: int) -> tuple[FileRecord, bool]:
        archive = PurePosixPath(archived_path)
        if archive.is_absolute() or PureWindowsPath(archived_path).drive or '..' in archive.parts or '\\' in archived_path or not archived_path.strip():
            raise OperationalConflict('Archive identity must be a safe relative path')
        with self.store.transaction(write=True) as db:
            run = db.execute('SELECT * FROM ingestion_runs WHERE ingestion_run_id=?', (str(run_id),)).fetchone()
            if not run:
                raise OperationalConflict('Run does not exist')
            row = db.execute('SELECT * FROM ingestion_files WHERE checksum_sha256=?', (checksum_sha256,)).fetchone()
            created = row is None
            if row is None:
                insert(db, 'ingestion_files', dict(file_id=str(file_id), checksum_sha256=checksum_sha256,
                       original_filename=original_filename, archived_path=archived_path,
                       file_size_bytes=file_size_bytes, source_type='folder'))
                row = db.execute('SELECT * FROM ingestion_files WHERE file_id=?', (str(file_id),)).fetchone()
            elif row['file_size_bytes'] != file_size_bytes:
                raise OperationalConflict('Checksum metadata size differs')
            if run['file_id'] is not None:
                if run['file_id'] != row['file_id']:
                    raise OperationalConflict('Run already references different content')
                return file_record(row), run['status'] != 'DUPLICATE'
            if run['status'] != 'RECEIVED':
                raise OperationalConflict('Run cannot attach content in this state')
            update_run(db, run_id, dict(file_id=row['file_id'], status='RECEIVED' if created else 'DUPLICATE',
                       completed_at=None if created else now(), failure_code=None, failure_message=None))
            return file_record(row), created

    def update_run(self, run_id: UUID, *, status: str, file_id: UUID | None = None, failure_code: str | None = None, failure_message: str | None = None, terminal: bool = False) -> None:
        values = dict(status=status, failure_code=failure_code, failure_message=failure_message,
                      completed_at=now() if terminal else None)
        if file_id is not None:
            values['file_id'] = str(file_id)
        with self.store.transaction(write=True) as db:
            update_run(db, run_id, values)

    def list_unresolved_folder_runs(self) -> list[RunRecord]:
        with self.store.transaction() as db:
            return [run_record(row) for row in db.execute("SELECT * FROM ingestion_runs WHERE source_type='folder' AND completed_at IS NULL ORDER BY received_at,ingestion_run_id")]
