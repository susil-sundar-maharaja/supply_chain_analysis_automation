"""QUOTE-M2 S3: transporter quotation intake settings (PRD §10.5)."""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from supply_chain_analytics.config.settings import PROJECT_ROOT, Settings

QUOTE_ENV = ('QUOTE_INPUT_FOLDER', 'QUOTE_ARCHIVE_FOLDER', 'QUOTE_REJECTED_FOLDER',
             'QUOTE_MAX_FILE_SIZE_BYTES', 'QUOTE_MAX_DATA_ROWS', 'QUOTE_MAX_UNCOMPRESSED_BYTES')


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in (*QUOTE_ENV, 'INPUT_FOLDER', 'ARCHIVE_FOLDER', 'REJECTED_FOLDER', 'LOG_FOLDER'):
        monkeypatch.delenv(name, raising=False)


def folders(tmp_path: Path, **changes) -> dict:
    values = dict(input_folder=tmp_path / 'inbox', archive_folder=tmp_path / 'archive',
                  rejected_folder=tmp_path / 'rejected', quote_input_folder=tmp_path / 'quotes/inbox',
                  quote_archive_folder=tmp_path / 'quotes/archive',
                  quote_rejected_folder=tmp_path / 'quotes/rejected')
    values.update(changes)
    return values


def test_quote_defaults_live_under_project_data_quotes():
    settings = Settings(_env_file=None)
    assert settings.quote_input_folder == (PROJECT_ROOT / 'data/quotes/inbox').resolve()
    assert settings.quote_archive_folder == (PROJECT_ROOT / 'data/quotes/archive').resolve()
    assert settings.quote_rejected_folder == (PROJECT_ROOT / 'data/quotes/rejected').resolve()
    assert settings.quote_max_file_size_bytes == 10 * 1024 * 1024
    assert settings.quote_max_uncompressed_bytes == 64 * 1024 * 1024
    assert settings.quote_max_data_rows == 10_000


def test_quote_settings_come_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv('QUOTE_INPUT_FOLDER', str(tmp_path / 'q-in'))
    monkeypatch.setenv('QUOTE_MAX_DATA_ROWS', '500')
    monkeypatch.setenv('QUOTE_MAX_FILE_SIZE_BYTES', '2048')
    settings = Settings(_env_file=None)
    assert settings.quote_input_folder == (tmp_path / 'q-in').resolve()
    assert settings.quote_max_data_rows == 500
    assert settings.quote_max_file_size_bytes == 2048


def test_relative_quote_folders_resolve_against_project_root():
    settings = Settings(_env_file=None, quote_input_folder=Path('data/other-quotes/inbox'))
    assert settings.quote_input_folder == (PROJECT_ROOT / 'data/other-quotes/inbox').resolve()


@pytest.mark.parametrize('changes, names', [
    (dict(quote_archive_folder='same'), ('QUOTE_INPUT_FOLDER', 'QUOTE_ARCHIVE_FOLDER')),
    (dict(quote_rejected_folder='nested'), ('QUOTE_ARCHIVE_FOLDER', 'QUOTE_REJECTED_FOLDER')),
    (dict(quote_input_folder='shipments'), ('INPUT_FOLDER', 'QUOTE_INPUT_FOLDER')),
    (dict(quote_input_folder='parent'), ('INPUT_FOLDER', 'QUOTE_INPUT_FOLDER')),
    (dict(quote_rejected_folder='under-archive'), ('ARCHIVE_FOLDER', 'QUOTE_REJECTED_FOLDER')),
])
def test_all_six_intake_folders_are_distinct_and_non_nested(tmp_path, changes, names):
    (key, kind), = changes.items()
    path = {'same': tmp_path / 'quotes/inbox', 'nested': tmp_path / 'quotes/archive/rejected',
            'shipments': tmp_path / 'inbox', 'parent': tmp_path,
            'under-archive': tmp_path / 'archive/quotes'}[kind]
    with pytest.raises(ValidationError, match='distinct, non-nested') as raised:
        Settings(_env_file=None, **folders(tmp_path, **{key: path}))
    assert all(name in str(raised.value) for name in names)


def test_distinct_sibling_quote_folders_are_accepted(tmp_path):
    settings = Settings(_env_file=None, **folders(tmp_path))
    assert settings.quote_rejected_folder == (tmp_path / 'quotes/rejected').resolve()


@pytest.mark.parametrize('name, value', [
    ('quote_max_file_size_bytes', 0), ('quote_max_file_size_bytes', 50 * 1024 * 1024 + 1),
    ('quote_max_uncompressed_bytes', 0), ('quote_max_uncompressed_bytes', 256 * 1024 * 1024 + 1),
    ('quote_max_data_rows', 0), ('quote_max_data_rows', 100_001),
])
def test_quote_caps_are_bounded(name, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{name: value})


@pytest.mark.parametrize('name, value', [
    ('quote_max_file_size_bytes', 50 * 1024 * 1024), ('quote_max_uncompressed_bytes', 256 * 1024 * 1024),
    ('quote_max_data_rows', 100_000), ('quote_max_data_rows', 1),
])
def test_quote_cap_upper_and_lower_limits_are_inclusive(name, value):
    assert getattr(Settings(_env_file=None, **{name: value}), name) == value


def test_audit_log_must_stay_outside_quote_folders(tmp_path):
    quotes = Path.home() / 'sca-quote-settings-test-never-created'
    with pytest.raises(ValidationError, match='outside project and managed data folders'):
        Settings(_env_file=None, quote_archive_folder=quotes,
                 chatbot_audit_log_path=quotes / 'audit.jsonl')
    assert not quotes.exists()
