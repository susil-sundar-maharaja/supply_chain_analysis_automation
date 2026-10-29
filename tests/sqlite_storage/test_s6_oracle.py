"""Tiny adversarial tests of the independent S6 test oracle; no 100K ETL."""
import csv
import sqlite3

import pytest

from tests.sqlite_storage.run_s6_100k import (
    check_duplicate_oracle, duplicate_manifest_coverage, source_duplicate_oracle,
)


@pytest.fixture
def oracle(tmp_path):
    source = tmp_path/'source.csv'
    with source.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerows([
            ['key', 'value'], ['A', 'first'], ['B', 'other'],
            ['A', 'first'], ['A', 'first'], ['B', 'different'],
        ])
    db = sqlite3.connect(tmp_path/'oracle.sqlite')
    db.executescript(
        'CREATE TABLE events (source_row_number INTEGER, rule_code TEXT, action TEXT);'
        'CREATE TABLE manifest (rownum INTEGER, issue TEXT, field TEXT);')
    source_duplicate_oracle(db, source)
    try:
        yield db
    finally:
        db.close()


def removals(db, rows):
    db.executemany('INSERT INTO events VALUES (?, ?, ?)',
                   ((row, 'EXACT_DUPLICATE', 'REMOVE_DUPLICATE') for row in rows))


@pytest.mark.parametrize('marked', [2, 4, 5])
def test_manifest_can_mark_first_or_later_occurrence(oracle, marked):
    removals(oracle, [4, 5])
    oracle.execute('INSERT INTO manifest VALUES (?, ?, ?)', (marked, 'duplicate_row', '*'))
    assert check_duplicate_oracle(oracle, 2) == 2
    assert duplicate_manifest_coverage(oracle) == dict(
        total=1, matched=1, retained_first=int(marked == 2), removed_later=int(marked != 2))


def test_source_order_and_full_values_define_expected_accepted_rows(oracle):
    # Same business key with different data is not an exact duplicate.
    assert oracle.execute('SELECT * FROM source_rows ORDER BY rownum').fetchall() == [
        (2, 2), (3, 3), (4, 2), (5, 2), (6, 6)]
    assert oracle.execute('SELECT rownum FROM source_rows WHERE rownum=first_row ORDER BY rownum').fetchall() == [
        (2,), (3,), (6,)]
    removals(oracle, [4, 5])
    # Other DQ evidence on a retained row must not be mistaken for removal.
    oracle.execute("INSERT INTO events VALUES (2, 'OUTLIER_FLAG', 'FLAG')")
    assert check_duplicate_oracle(oracle, 2) == 2


@pytest.mark.parametrize('rows', [
    [2, 5],  # Correct count but retained a later copy instead of the first.
    [4],  # Missing duplicate.
    [4, 5, 6],  # Removed a unique row with a repeated business key.
    [4, 4, 5],  # Repeated DQ evidence.
    [4, 99],  # Correct count but row outside the source.
    [],
])
def test_incorrect_duplicate_dispositions_fail(oracle, rows):
    removals(oracle, rows)
    with pytest.raises(RuntimeError, match='duplicate|Duplicate'):
        check_duplicate_oracle(oracle, 2)


@pytest.mark.parametrize('rule,action', [
    ('EXACT_DUPLICATE', 'FLAG'),
    ('CANONICAL_DUPLICATE', 'REMOVE_DUPLICATE'),
])
def test_wrong_duplicate_rule_or_action_fails(oracle, rule, action):
    oracle.executemany('INSERT INTO events VALUES (?, ?, ?)', [(4, rule, action), (5, rule, action)])
    with pytest.raises(RuntimeError, match='DQ action'):
        check_duplicate_oracle(oracle, 2)


def test_receipt_count_cannot_replace_independent_disposition_check(oracle):
    removals(oracle, [4, 5])
    with pytest.raises(RuntimeError, match='reconciliation'):
        check_duplicate_oracle(oracle, 1)


@pytest.mark.parametrize('marked', [3, 6, 99])
def test_manifest_must_identify_a_row_with_an_exact_peer(oracle, marked):
    oracle.execute('INSERT INTO manifest VALUES (?, ?, ?)', (marked, 'duplicate_row', '*'))
    with pytest.raises(RuntimeError, match='manifest row'):
        duplicate_manifest_coverage(oracle)


def test_exact_values_include_whitespace_null_text_and_csv_quoting(tmp_path):
    path = tmp_path/'quoted.csv'
    with path.open('w', newline='') as stream:
        csv.writer(stream).writerows([
            ['key', 'value'], ['A', 'comma, newline\nquoted"'],
            ['A', 'comma, newline\nquoted"'], ['A', ' comma, newline\nquoted"'],
            ['B', ''], ['B', 'NA'],
        ])
    with sqlite3.connect(':memory:') as db:
        source_duplicate_oracle(db, path)
        assert db.execute('SELECT rownum FROM source_rows WHERE rownum<>first_row').fetchall() == [(3,)]
