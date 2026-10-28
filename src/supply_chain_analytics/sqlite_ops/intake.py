"""Folder intake with the private archive contract required by SQLite recovery."""
from contextlib import contextmanager
import os

from supply_chain_analytics.etl import spool
from supply_chain_analytics.ingestion.service import IngestionService


class SQLiteIngestionService(IngestionService):
    def ensure_directories(self) -> None:
        for path in (self.settings.input_folder, self.settings.archive_folder, self.settings.rejected_folder):
            spool._prepare_root(path)

    def _copy_to_canonical_archive(self, source, final, checksum, expected_size):
        root = self.settings.archive_folder
        relative = final.relative_to(root)
        parent = root
        spool._acl(root)
        for part in relative.parts[:-1]:
            parent = spool._prepare_root(parent / part)
        spool._safe_component(final)
        if final.exists():
            spool._acl(final)
        super()._copy_to_canonical_archive(source, final, checksum, expected_size)
        spool._acl(final)

    @contextmanager
    def _archive_output(self, path):
        spool._safe_component(path)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(descriptor, 'wb') as output:
            spool._acl(path, secure=True)
            yield output
