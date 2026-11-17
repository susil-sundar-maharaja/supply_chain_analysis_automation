"""QUOTE-M2 S12: backup/restore with quote tables (DESIGN section 3).

The backup API copies the whole database, so revision-2 quote tables are included;
quote quarantine never counts as partial M4 evidence; revision-1 artifacts are
refused by revision-2 code. Private temporary SQLite only; network forbidden.
"""
import hashlib
import json
import os

import pytest

from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.database.sqlite_schema import APPLICATION_ID, QUOTE_TABLES, REVISION
from supply_chain_analytics.quotes.repository import QuoteRepository
from supply_chain_analytics.sqlite_ops.backup import create_backup, restore_backup
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker, WorkerOwnershipError
from tests.quotes.quote_support import TODAY, content, received_run
from tests.sqlite_storage.test_processing import context, register  # noqa: F401  (fixture)
from tests.sqlite_storage.test_reliability import offline, registered, target_context  # noqa: F401

ROWS = (
    ["CAR901", "CUS9001", "Pune", "Mumbai", 13.5, 0.75, "fuel surcharge", "2026-09-05"],
    ["CAR901", None, "Pune", "Mumbai", 14, None, None, "2026-09-05"],
    ["CAR999", None, "Pune", "Mumbai", 14, None, None, "2026-09-05"],  # quarantined
)


def quote_state(store):
    with store.transaction() as db:
        return {name: [tuple(r) for r in db.execute(f"SELECT * FROM {name} ORDER BY 1")] for name in QUOTE_TABLES}


def test_backup_includes_quote_tables_and_restore_reproduces_them(context):
    store, settings = context
    run = registered(context)
    with SQLiteWorker(store, settings) as worker:
        worker.process(run)
        repository = QuoteRepository(worker.store)
        repository.apply(received_run(repository), content(*ROWS), today=TODAY)
        update = received_run(repository, "CAR901_update.xlsx")
        repository.apply(update, content(["CAR901", None, "Pune", "Mumbai", 15, 0, None, "2026-09-20"]), today=TODAY)
        before = quote_state(worker.store)
        with worker.store.transaction() as db:
            m4_quarantine = db.execute("SELECT count(*) FROM quarantined_records").fetchone()[0]
        assert len(before["quote_quarantine"]) == 1 and len(before["carrier_quote_history"]) == 1
        # Quote quarantine has no M4 checkpoint and must not be "partial M4 evidence".
        artifact = create_backup(worker, store.root.parent / "backups")
        manifest = json.loads((artifact.directory / "manifest.json").read_text())
        assert manifest["revision"] == REVISION == 2
        assert (artifact.archives_verified, artifact.checkpoints_verified) == (1, 1)
        target, target_settings = target_context(context)
        restore_backup(artifact.directory, target, target_settings)
    assert quote_state(target) == before
    with target.transaction() as db:
        assert db.execute("SELECT count(*) FROM quarantined_records").fetchone()[0] == m4_quarantine


def _revision1_artifact(base, monkeypatch, *, claimed_revision):
    """A genuine revision-1 snapshot (as the pre-QUOTE-M2 release wrote it) + manifest."""
    directory = base / "rev1-artifact"
    directory.mkdir(mode=0o700)
    database_root = directory / "database"
    snapshot = database_root / "snapshot.sqlite"
    monkeypatch.setattr(storage, "REVISION", 1)
    storage.initialize_database(snapshot, root=database_root, scratch_root=base / "rev1-scratch")
    monkeypatch.setattr(storage, "REVISION", REVISION)
    data = snapshot.read_bytes()
    manifest = dict(format=1, application_id=APPLICATION_ID, revision=claimed_revision,
                    database_sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data),
                    archives_verified=0, checkpoints_verified=0)
    fd = os.open(directory / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(manifest, stream, sort_keys=True)
    return directory


@pytest.mark.parametrize("claimed, message", [(1, "revision is incompatible"), (2, "Schema version differs")])
def test_revision1_backup_is_refused_by_revision2_code_without_creating_target(context, monkeypatch,
                                                                               claimed, message):
    store, settings = context
    artifact = _revision1_artifact(store.root.parent, monkeypatch, claimed_revision=claimed)
    target, target_settings = target_context(context)
    with pytest.raises((WorkerOwnershipError, storage.SQLiteStorageError), match=message):
        restore_backup(artifact, target, target_settings)
    assert not target.path.exists()
