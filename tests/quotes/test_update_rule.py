"""S6: pure update rule decide(valid_rows, current_by_key) (PRD 10.5, DESIGN 4.4)."""

from __future__ import annotations

import datetime as dt
import random
from decimal import Decimal

from supply_chain_analytics.quotes.update_rule import CurrentQuote, decide
from supply_chain_analytics.quotes.validation import ValidRow

KEY = ("C1", "K1", "Pune", "Delhi")
ALL_KEY = ("C1", "*", "Pune", "Delhi")


def d(day, month=9):
    return dt.date(2026, month, day)


def vrow(n, day, base="13", extra="0", *, customer="K1", note=None, month=9):
    return ValidRow(
        source_row_number=n,
        carrier_id="C1",
        customer_id=None if customer is None else customer,
        origin="Pune",
        destination="Delhi",
        rate_per_kg_inr=Decimal(base).quantize(Decimal("0.0001")),
        extra_charges_per_kg_inr=Decimal(extra).quantize(Decimal("0.0001")),
        extra_charges_note=note,
        quote_date=d(day, month),
    )


def cur(day, base="13", extra="0", note=None):
    return CurrentQuote(
        quote_date=d(day),
        rate_per_kg_inr=Decimal(base).quantize(Decimal("0.0001")),
        extra_charges_per_kg_inr=Decimal(extra).quantize(Decimal("0.0001")),
        extra_charges_note=note,
    )


def rows_of(items):
    return sorted(r.source_row_number for r in items)


def q_of(decision):
    return sorted((q.row.source_row_number, q.reason_code) for q in decision.quarantined)


def test_no_current_single_row_becomes_current():
    dec = decide([vrow(2, 5)], {})
    assert rows_of(dec.new_current) == [2]
    assert dec.replaced == () and dec.quarantined == () and dec.noop == ()


def test_prd_example_later_higher_rate_replaces_and_old_goes_to_history():
    dec = decide([vrow(2, 10, "14")], {KEY: cur(5, "13")})
    assert [(r.source_row_number, r.rate_per_kg_inr) for r in dec.new_current] == [
        (2, Decimal("14.0000"))
    ]
    assert [(k, c.quote_date, c.rate_per_kg_inr) for k, c in dec.replaced] == [
        (KEY, d(5), Decimal("13.0000"))
    ]


def test_later_lower_rate_wins():
    dec = decide([vrow(2, 20, "11")], {KEY: cur(10, "14")})
    assert rows_of(dec.new_current) == [2]
    assert [c.rate_per_kg_inr for _, c in dec.replaced] == [Decimal("14.0000")]


def test_same_file_5_sep_13_and_10_sep_14_latest_current_older_to_history():
    dec = decide([vrow(2, 5, "13"), vrow(3, 10, "14")], {})
    assert rows_of(dec.new_current) == [3]
    assert rows_of(dec.history_in_file) == [2]


def test_in_file_older_rows_quarantined_when_candidate_is_older_than_current():
    dec = decide([vrow(2, 3, "9"), vrow(3, 4, "10")], {KEY: cur(10)})
    assert dec.new_current == ()
    assert q_of(dec) == [(2, "OLDER_THAN_CURRENT"), (3, "OLDER_THAN_CURRENT")]
    assert dec.history_in_file == ()


def test_strictly_earlier_than_current_is_quarantined_and_current_untouched():
    dec = decide([vrow(2, 3)], {KEY: cur(5)})
    assert q_of(dec) == [(1 + 1, "OLDER_THAN_CURRENT")]
    assert dec.new_current == () and dec.replaced == ()


def test_same_date_same_rates_is_noop_and_current_note_kept():
    dec = decide([vrow(2, 5, "13", "1.5", note="new")], {KEY: cur(5, "13", "1.5", note="kept")})
    assert rows_of(dec.noop) == [2]
    assert dec.new_current == () and dec.replaced == () and dec.quarantined == ()


def test_f1_older_rows_of_file_quarantined_when_newest_is_noop():
    dec = decide([vrow(2, 3, "9"), vrow(3, 5, "13")], {KEY: cur(5, "13")})
    assert rows_of(dec.noop) == [3]
    assert q_of(dec) == [(2, "OLDER_THAN_CURRENT")]


def test_same_date_different_rates_vs_current_conflict_all_quarantined():
    dec = decide([vrow(2, 3, "9"), vrow(3, 5, "15")], {KEY: cur(5, "13")})
    assert q_of(dec) == [(2, "CONFLICTING_SAME_DATE"), (3, "CONFLICTING_SAME_DATE")]
    assert dec.new_current == () and dec.replaced == ()


def test_same_date_conflict_when_only_extra_differs():
    dec = decide([vrow(2, 5, "13", "1")], {KEY: cur(5, "13", "0")})
    assert q_of(dec) == [(2, "CONFLICTING_SAME_DATE")]


def test_in_file_same_date_conflict_quarantines_all_and_older_rows_current_unchanged():
    dec = decide(
        [vrow(2, 7, "12"), vrow(3, 10, "13"), vrow(4, 10, "14")], {KEY: cur(5, "11")}
    )
    assert q_of(dec) == [
        (2, "CONFLICTING_SAME_DATE"),
        (3, "CONFLICTING_SAME_DATE"),
        (4, "CONFLICTING_SAME_DATE"),
    ]
    assert dec.new_current == () and dec.replaced == () and dec.history_in_file == ()


def test_f7_in_file_conflict_beats_older_than_current():
    dec = decide([vrow(2, 3, "9"), vrow(3, 3, "10")], {KEY: cur(10)})
    assert q_of(dec) == [(2, "CONFLICTING_SAME_DATE"), (3, "CONFLICTING_SAME_DATE")]


def test_in_file_conflict_without_current_leaves_no_current():
    dec = decide([vrow(2, 10, "13"), vrow(3, 10, "14")], {})
    assert dec.new_current == ()
    assert len(dec.quarantined) == 2


def test_identical_duplicate_rows_count_once_lowest_row_kept():
    dec = decide([vrow(5, 5, "13", "1"), vrow(2, 5, "13", "1"), vrow(9, 5, "13", "1")], {})
    assert rows_of(dec.new_current) == [2]
    assert rows_of(dec.duplicates) == [5, 9]
    assert dec.quarantined == ()


def test_rows_differing_only_in_note_are_the_same_quote_lowest_row_note_kept():
    dec = decide(
        [vrow(7, 5, "13", "1", note="later"), vrow(3, 5, "13", "1", note="first")], {}
    )
    assert [(r.source_row_number, r.extra_charges_note) for r in dec.new_current] == [(3, "first")]
    assert rows_of(dec.duplicates) == [7]


def test_rates_compared_exactly_as_scale4_base_plus_extra_pair():
    # 13.0000 + 0.0001 vs 13.0001 + 0: same total but different rate pair -> conflict
    dec = decide([vrow(2, 5, "13", "0.0001"), vrow(3, 5, "13.0001", "0")], {})
    assert q_of(dec) == [(2, "CONFLICTING_SAME_DATE"), (3, "CONFLICTING_SAME_DATE")]
    # 13 + blank-extra(0) equals 13.0000 + 0.0000 -> duplicates
    dec = decide([vrow(2, 5, "13"), vrow(3, 5, "13.0000", "0.0000")], {})
    assert rows_of(dec.duplicates) == [3]


def test_in_file_duplicate_of_older_row_counts_once_and_older_goes_to_history():
    dec = decide([vrow(2, 3, "9"), vrow(3, 3, "9"), vrow(4, 5, "13")], {})
    assert rows_of(dec.new_current) == [4]
    assert rows_of(dec.history_in_file) == [2]
    assert rows_of(dec.duplicates) == [3]


def test_all_customers_and_customer_keys_are_separate():
    all_row = vrow(2, 10, "14", customer=None)
    cust_row = vrow(3, 4, "20", customer="K1")
    dec = decide([all_row, cust_row], {ALL_KEY: cur(5, "13"), KEY: cur(3, "12")})
    assert rows_of(dec.new_current) == [2, 3]
    assert sorted(k for k, _ in dec.replaced) == sorted([ALL_KEY, KEY])


def test_all_key_conflict_does_not_affect_customer_key():
    dec = decide(
        [vrow(2, 5, "1", customer=None), vrow(3, 5, "2", customer=None), vrow(4, 5, "3")],
        {},
    )
    assert rows_of(dec.new_current) == [4]
    assert q_of(dec) == [(2, "CONFLICTING_SAME_DATE"), (3, "CONFLICTING_SAME_DATE")]


def test_other_keys_current_untouched_when_not_in_file():
    dec = decide([vrow(2, 5)], {("C9", "*", "A", "B"): cur(1)})
    assert dec.replaced == ()


def test_decision_independent_of_row_order():
    rows = [
        vrow(2, 3, "9"), vrow(3, 5, "13"), vrow(4, 5, "13", note="n"), vrow(5, 8, "14"),
        vrow(6, 8, "15", customer=None), vrow(7, 2, "5", customer=None),
        vrow(8, 9, "7", customer=None), vrow(9, 9, "7", customer=None),
    ]
    current = {KEY: cur(4, "12"), ALL_KEY: cur(9, "7")}
    expected = decide(rows, current)
    rng = random.Random(20261117)
    for _ in range(25):
        shuffled = rows[:]
        rng.shuffle(shuffled)
        assert decide(shuffled, current) == expected


def test_reconciliation_counts_cover_every_valid_row():
    rows = [
        vrow(2, 3, "9"), vrow(3, 5, "13"), vrow(4, 5, "13"),  # history, current, duplicate
        vrow(5, 5, "7", customer=None), vrow(6, 5, "8", customer=None),  # conflict x2
        vrow(7, 5, "13", customer="K2"),  # noop vs current
        vrow(8, 1, "13", customer="K2"),  # older than current (F1)
        vrow(9, 4, "3", customer="K3"),  # older than current (candidate)
    ]
    current = {("C1", "K2", "Pune", "Delhi"): cur(5, "13"), ("C1", "K3", "Pune", "Delhi"): cur(8)}
    dec = decide(rows, current)
    assert dec.duplicate_row_count == 1
    assert dec.noop_row_count == 1
    assert dec.current_row_count == 1
    assert dec.file_history_row_count == 1
    assert dec.quarantined_row_count == 4
    assert dec.replaced_row_count == 0
    assert (
        dec.duplicate_row_count + dec.noop_row_count + dec.current_row_count
        + dec.file_history_row_count + dec.quarantined_row_count
    ) == len(rows)
