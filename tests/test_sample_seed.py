"""DEMO-M2: first start copies the bundled sample data into the inboxes exactly once.

Disposable private storage under pytest tmp_path only; never the project data or storage.
"""
import logging
import os
import threading
import time
from contextlib import closing

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.ingestion import sample_seed
from supply_chain_analytics.sqlite_ops import configuration


@pytest.fixture
def settings(tmp_path):
    tmp_path.chmod(0o700)
    sample = tmp_path / 'sample'
    (sample / 'quotes').mkdir(parents=True)
    (sample / 'shipments.csv').write_text('order_id\nA1\n')
    (sample / 'quotes' / 'CAR001_quotation.xlsx').write_bytes(b'xlsx-1')
    (sample / 'quotes' / 'CAR002_quotation.xlsx').write_bytes(b'xlsx-2')
    (sample / 'quotes' / 'quotation_issue_manifest.csv').write_text('test only\n')
    root, scratch = tmp_path / 'state' / 'database', tmp_path / 'scratch'
    settings = Settings(_env_file=None, DATABASE_URL=None, sqlite_path=root / 'application.sqlite',
                        sqlite_root=root, sqlite_scratch_root=scratch, etl_scratch_folder=scratch,
                        sqlite_journal_mode='WAL', input_folder=tmp_path / 'inbox',
                        archive_folder=tmp_path / 'archive', rejected_folder=tmp_path / 'rejected',
                        log_folder=tmp_path / 'logs', quote_input_folder=tmp_path / 'qinbox',
                        quote_archive_folder=tmp_path / 'qarchive',
                        quote_rejected_folder=tmp_path / 'qrejected',
                        sample_shipments_file=sample / 'shipments.csv',
                        sample_quotes_folder=sample / 'quotes', sample_data_on_first_start=True)
    for folder in (settings.input_folder, settings.quote_input_folder):
        folder.mkdir(mode=0o700)
    configuration.ensure_configured_database(settings)
    return settings


def add_run(settings, run_id, filename, status):
    store = configuration.configured_store(settings)
    with closing(storage.open_database(store.path, root=store.root, scratch_root=store.scratch_root,
                                       journal_mode='WAL')) as db:
        db.execute("INSERT INTO ingestion_runs (ingestion_run_id, source_type, original_filename, status) "
                   "VALUES (?, 'folder', ?, ?)", (run_id, filename, status))
        db.commit()


def names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_first_start_copies_sample_shipments_only_and_never_manifests(settings):
    assert sample_seed.seed_sample_data(settings) is True
    assert names(settings.input_folder) == ['shipments.csv']
    assert (settings.input_folder / 'shipments.csv').read_text() == 'order_id\nA1\n'
    # Quotes need the carriers that the shipment load creates; they wait for a completed shipment run.
    assert names(settings.quote_input_folder) == []
    assert (settings.sample_quotes_folder / 'quotation_issue_manifest.csv').exists()


def test_quotes_are_copied_only_after_a_shipment_run_completes_and_only_once(settings):
    sample_seed.seed_sample_data(settings)
    assert sample_seed.seed_pending_quotes(settings) is False
    add_run(settings, '00000000-0000-4000-8000-000000000003', 'shipments.csv', 'VALIDATING')
    assert sample_seed.seed_pending_quotes(settings) is False
    add_run(settings, '00000000-0000-4000-8000-000000000004', 'shipments.csv', 'COMPLETED')
    assert sample_seed.seed_pending_quotes(settings) is True
    assert names(settings.quote_input_folder) == ['CAR001_quotation.xlsx', 'CAR002_quotation.xlsx']
    for item in settings.quote_input_folder.iterdir():
        item.unlink()
    assert sample_seed.seed_pending_quotes(settings) is False
    assert names(settings.quote_input_folder) == []


def test_no_pending_quotes_without_seeding(settings):
    add_run(settings, '00000000-0000-4000-8000-000000000005', 'real.csv', 'COMPLETED')
    assert sample_seed.seed_pending_quotes(settings) is False
    assert names(settings.quote_input_folder) == []


def test_second_start_does_not_copy_again(settings):
    assert sample_seed.seed_sample_data(settings) is True
    for folder in (settings.input_folder, settings.quote_input_folder):
        for item in folder.iterdir():
            item.unlink()
    assert sample_seed.seed_sample_data(settings) is False
    assert names(settings.input_folder) == [] and names(settings.quote_input_folder) == []


def test_database_with_real_shipment_runs_is_never_seeded(settings):
    add_run(settings, '00000000-0000-4000-8000-000000000001', 'real.csv', 'COMPLETED')
    assert sample_seed.seed_sample_data(settings) is False
    assert names(settings.input_folder) == []


def test_only_rejected_runs_still_count_as_empty(settings):
    add_run(settings, '00000000-0000-4000-8000-000000000002', 'gitkeep', 'REJECTED')
    assert sample_seed.seed_sample_data(settings) is True


def test_test_suite_disables_seeding_by_default():
    assert Settings(_env_file=None).sample_data_on_first_start is False


def test_disabled_setting_copies_nothing(settings):
    disabled = settings.model_copy(update=dict(sample_data_on_first_start=False))
    assert sample_seed.seed_sample_data(disabled) is False
    assert names(settings.input_folder) == []


def test_missing_sample_file_warns_and_retries_later(settings, caplog):
    settings.sample_shipments_file.unlink()
    caplog.set_level(logging.WARNING, logger=sample_seed.__name__)
    assert sample_seed.seed_sample_data(settings) is False
    assert any('generate_manufacturing_supply_chain_dataset' in r.getMessage() for r in caplog.records)
    assert names(settings.input_folder) == [] and names(settings.quote_input_folder) == []
    settings.sample_shipments_file.write_text('order_id\nA1\n')
    assert sample_seed.seed_sample_data(settings) is True


def test_default_settings_point_at_the_bundled_sample_and_are_enabled(monkeypatch):
    monkeypatch.delenv('SAMPLE_DATA_ON_FIRST_START')
    defaults = Settings(_env_file=None)
    assert defaults.sample_data_on_first_start is True
    assert defaults.sample_shipments_file.name == 'manufacturing_supply_chain_100k.csv'
    assert defaults.sample_quotes_folder.parts[-2:] == ('quotes', 'sample')


def test_missing_inbox_folders_are_created_then_seeded(settings):
    for folder in (settings.input_folder, settings.quote_input_folder):
        folder.rmdir()
    assert sample_seed.seed_sample_data(settings) is True
    assert names(settings.input_folder) == ['shipments.csv']


def test_copy_failure_is_logged_rolled_back_and_retried_next_start(settings, monkeypatch, caplog):
    real_copy = sample_seed.shutil.copyfile

    def fail_on_quotes(src, dst):
        if str(dst).endswith('.tmp'):
            raise OSError(28, 'No space left on device')
        return real_copy(src, dst)
    monkeypatch.setattr(sample_seed.shutil, 'copyfile', fail_on_quotes)
    caplog.set_level(logging.WARNING, logger=sample_seed.__name__)
    assert sample_seed.seed_sample_data(settings) is False
    assert any(r.levelname == 'WARNING' for r in caplog.records)
    assert names(settings.input_folder) == [] and names(settings.quote_input_folder) == []
    monkeypatch.setattr(sample_seed.shutil, 'copyfile', real_copy)
    assert sample_seed.seed_sample_data(settings) is True


def test_files_appear_only_complete_under_a_hidden_temporary_name(settings, monkeypatch):
    real_copy, destinations = sample_seed.shutil.copyfile, []

    def record(src, dst):
        destinations.append(os.path.basename(dst))
        return real_copy(src, dst)
    monkeypatch.setattr(sample_seed.shutil, 'copyfile', record)
    assert sample_seed.seed_sample_data(settings) is True
    assert destinations and all(name.startswith('.') and name.endswith('.tmp') for name in destinations)
    assert not [n for f in (settings.input_folder, settings.quote_input_folder) for n in names(f) if n.startswith('.')]


def test_two_watchers_starting_together_seed_exactly_once(settings, monkeypatch):
    real_copy, barrier = sample_seed.shutil.copyfile, threading.Barrier(2)

    def slow(src, dst):
        time.sleep(0.05)
        return real_copy(src, dst)
    monkeypatch.setattr(sample_seed.shutil, 'copyfile', slow)
    results, errors = [], []

    def start():
        try:
            barrier.wait()
            results.append(sample_seed.seed_sample_data(settings))
        except BaseException as error:  # pragma: no cover - failure path
            errors.append(error)
    threads = [threading.Thread(target=start) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and sorted(results) == [False, True]
    assert names(settings.input_folder) == ['shipments.csv']


def test_disabled_setting_never_releases_pending_quotes(settings):
    sample_seed.seed_sample_data(settings)
    add_run(settings, '00000000-0000-4000-8000-000000000006', 'shipments.csv', 'COMPLETED')
    disabled = settings.model_copy(update=dict(sample_data_on_first_start=False))
    assert sample_seed.seed_pending_quotes(disabled) is False
    assert names(settings.quote_input_folder) == []
