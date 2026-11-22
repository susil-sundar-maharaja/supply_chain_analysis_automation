"""DEMO-M2: put the bundled sample data into the inboxes on the very first start.

Runs before the watcher scans, so normal ingestion loads the copies. Sample files are
only read; issue manifests (test-only) are never copied. A marker beside the database
makes this happen once per storage; deleting storage/ for a reset seeds again.
Quotations need the carriers that the shipment load creates (unknown carriers are
quarantined), so they wait behind a second marker until a shipment run completes.
"""
import logging
import os
import shutil
from uuid import uuid4

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.configuration import configured_store

LOGGER = logging.getLogger(__name__)
MARKER_NAME = 'sample-data-seeded'
QUOTES_PENDING_NAME = 'sample-quotes-pending'


def _storage_is_empty(settings: Settings) -> bool:
    with configured_store(settings).transaction() as db:
        runs = db.execute("SELECT count(*) FROM ingestion_runs WHERE status != 'REJECTED'").fetchone()[0]
        quotes = db.execute('SELECT count(*) FROM quote_files').fetchone()[0]
    return runs == 0 and quotes == 0


def seed_sample_data(settings: Settings) -> bool:
    """Copy sample shipments and quotations once into empty storage; True when copied."""
    if not settings.sample_data_on_first_start:
        return False
    marker = configured_store(settings).root.parent / MARKER_NAME
    if marker.exists() or not _storage_is_empty(settings):
        return False
    source = settings.sample_shipments_file
    if not source.is_file():
        LOGGER.warning('Sample data not found at %s; the dashboard starts empty. Create it with '
                       'python scripts/generate_manufacturing_supply_chain_dataset.py --output %s', source, source,
                       extra={'run_id': '-'})
        return False
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        os.close(os.open(marker, flags, 0o600))  # Claim first: one seeder even if two start.
    except FileExistsError:
        return False
    try:
        _copy_all([source], settings.input_folder)
        if _sample_quotes(settings):
            os.close(os.open(marker.parent / QUOTES_PENDING_NAME, flags, 0o600))
    except OSError as error:
        marker.unlink(missing_ok=True)
        (marker.parent / QUOTES_PENDING_NAME).unlink(missing_ok=True)
        (settings.input_folder / source.name).unlink(missing_ok=True)
        _warn(error)
        return False
    LOGGER.info('Sample shipments copied for first start; sample quotations follow once they are loaded',
                extra={'run_id': '-'})
    return True


def seed_pending_quotes(settings: Settings) -> bool:
    """Copy the sample quotations once a shipment run has completed; True when copied."""
    if not settings.sample_data_on_first_start:
        return False
    pending = configured_store(settings).root.parent / QUOTES_PENDING_NAME
    if not pending.exists():  # Cheap check first: the watcher calls this periodically.
        return False
    with configured_store(settings).transaction() as db:
        completed = db.execute("SELECT count(*) FROM ingestion_runs WHERE status = 'COMPLETED'").fetchone()[0]
    if not completed:
        return False
    quotes = _sample_quotes(settings)
    try:
        _copy_all(quotes, settings.quote_input_folder)
    except OSError as error:
        _warn(error)  # Marker kept: the next call tries again.
        return False
    pending.unlink(missing_ok=True)
    LOGGER.info('Sample quotations copied: %d files', len(quotes), extra={'run_id': '-'})
    return True


def _sample_quotes(settings: Settings) -> list:
    folder = settings.sample_quotes_folder
    return sorted(folder.glob('*.xlsx')) if folder.is_dir() else []


def _copy_all(items, folder) -> None:
    """Copy each file under a hidden temporary name, then rename; undo all on any failure."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    done = []
    try:
        for item in items:
            # Hidden temporary names are ignored by both intakes until the rename.
            temporary = folder / f'.{item.name}.{uuid4().hex}.tmp'
            try:
                shutil.copyfile(item, temporary)
                os.replace(temporary, folder / item.name)
            finally:
                temporary.unlink(missing_ok=True)
            done.append(folder / item.name)
    except OSError:
        for path in done:
            path.unlink(missing_ok=True)
        raise


def _warn(error: OSError) -> None:
    LOGGER.warning('Sample data could not be copied (%s); the dashboard starts empty and the next start '
                   'tries again.', error.strerror or type(error).__name__, extra={'run_id': '-'})
