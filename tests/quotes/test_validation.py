"""S5: per-row validation rules (PRD section 10.5)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from supply_chain_analytics.quotes.validation import validate_rows
from supply_chain_analytics.quotes.workbook import EXPECTED_COLUMNS, RawRow

TODAY = dt.date(2026, 11, 17)
CARRIERS = frozenset({"C1", "C2"})
CUSTOMERS = frozenset({"K1", "K2"})
ORIGINS = frozenset({"Pune", "Goa"})
DESTINATIONS = frozenset({"Delhi", "Pune"})


def raw(n=2, **overrides):
    values = {
        "carrier_id": "C1",
        "customer_id": "K1",
        "origin": "Pune",
        "destination": "Delhi",
        "rate_per_kg_inr": 12.5,
        "extra_charges_per_kg_inr": 1.5,
        "extra_charges_note": "fuel",
        "quote_date": "2026-09-05",
    }
    assert set(overrides) <= set(EXPECTED_COLUMNS)
    values.update(overrides)
    return RawRow(n, values)


def run(*rows, today=TODAY):
    return validate_rows(
        rows,
        known_carriers=CARRIERS,
        known_customers=CUSTOMERS,
        known_origins=ORIGINS,
        known_destinations=DESTINATIONS,
        today=today,
    )


def only_code(**overrides):
    result = run(raw(**overrides))
    assert not result.valid, "row unexpectedly valid"
    assert len(result.quarantined) == 1
    return result.quarantined[0].reason_code


def test_good_row_becomes_normalized_valid_row():
    result = run(raw(n=7))
    assert result.quarantined == ()
    row = result.valid[0]
    assert (row.source_row_number, row.carrier_id, row.customer_id) == (7, "C1", "K1")
    assert (row.origin, row.destination) == ("Pune", "Delhi")
    assert row.rate_per_kg_inr == Decimal("12.5000")
    assert row.extra_charges_per_kg_inr == Decimal("1.5000")
    assert row.extra_charges_note == "fuel"
    assert row.quote_date == dt.date(2026, 9, 5)
    assert row.key == ("C1", "K1", "Pune", "Delhi")


def test_blank_customer_means_all_customers_key():
    for blank in (None, "", "   "):
        row = run(raw(customer_id=blank)).valid[0]
        assert row.customer_id is None
        assert row.customer_key == "*"
        assert row.key == ("C1", "*", "Pune", "Delhi")


def test_blank_extra_is_zero_and_blank_note_is_none():
    row = run(raw(extra_charges_per_kg_inr=None, extra_charges_note="  ")).valid[0]
    assert row.extra_charges_per_kg_inr == Decimal("0.0000")
    assert row.extra_charges_note is None


def test_surrounding_whitespace_trimmed_but_case_is_exact():
    row = run(raw(carrier_id=" C1 ", origin="\tPune ")).valid[0]
    assert (row.carrier_id, row.origin) == ("C1", "Pune")
    assert only_code(carrier_id="c1") == "UNKNOWN_CARRIER"
    assert only_code(origin="pune") == "UNKNOWN_ORIGIN"


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("carrier_id", "C9", "UNKNOWN_CARRIER"),
        ("carrier_id", None, "INVALID_CARRIER"),
        ("carrier_id", 5, "INVALID_CARRIER"),
        ("customer_id", "K9", "UNKNOWN_CUSTOMER"),
        ("customer_id", 5, "INVALID_CUSTOMER"),
        ("origin", None, "MISSING_ORIGIN"),
        ("origin", "Mars", "UNKNOWN_ORIGIN"),
        ("destination", " ", "MISSING_DESTINATION"),
        ("destination", "Goa", "UNKNOWN_DESTINATION"),  # Goa is an origin only
        ("rate_per_kg_inr", None, "INVALID_RATE"),
        ("rate_per_kg_inr", "abc", "INVALID_RATE"),
        ("rate_per_kg_inr", True, "INVALID_RATE"),
        ("rate_per_kg_inr", float("nan"), "INVALID_RATE"),
        ("rate_per_kg_inr", 1.00001, "INVALID_RATE"),
        ("rate_per_kg_inr", 0, "NON_POSITIVE_RATE"),
        ("rate_per_kg_inr", -3, "NON_POSITIVE_RATE"),
        ("rate_per_kg_inr", "-3", "NON_POSITIVE_RATE"),
        ("extra_charges_per_kg_inr", "x", "INVALID_EXTRA_CHARGE"),
        ("extra_charges_per_kg_inr", False, "INVALID_EXTRA_CHARGE"),
        ("extra_charges_per_kg_inr", 0.12345, "INVALID_EXTRA_CHARGE"),
        ("extra_charges_per_kg_inr", -0.5, "NEGATIVE_EXTRA_CHARGE"),
        ("extra_charges_note", 12, "INVALID_NOTE"),
        ("extra_charges_note", "n" * 501, "INVALID_NOTE"),
        ("quote_date", None, "MISSING_QUOTE_DATE"),
        ("quote_date", "", "MISSING_QUOTE_DATE"),
        ("quote_date", "2026-13-45", "INVALID_QUOTE_DATE"),
        ("quote_date", "05/09/2026", "INVALID_QUOTE_DATE"),
        ("quote_date", 46000, "INVALID_QUOTE_DATE"),  # integer serial, not a date cell
        ("quote_date", True, "INVALID_QUOTE_DATE"),
        ("quote_date", dt.datetime(2026, 9, 5, 13, 30), "INVALID_QUOTE_DATE"),
        ("quote_date", "2026-11-18", "FUTURE_QUOTE_DATE"),
        ("quote_date", dt.datetime(2027, 1, 1), "FUTURE_QUOTE_DATE"),
    ],
)
def test_rule_violation_quarantines_with_code(field, value, code):
    assert only_code(**{field: value}) == code


def test_note_of_500_chars_accepted():
    assert run(raw(extra_charges_note="n" * 500)).valid


def test_dates_native_text_and_today_boundary():
    assert run(raw(quote_date=dt.datetime(2026, 9, 5))).valid[0].quote_date == dt.date(2026, 9, 5)
    assert run(raw(quote_date=dt.date(2026, 9, 5))).valid[0].quote_date == dt.date(2026, 9, 5)
    assert run(raw(quote_date=" 2026-11-17 ")).valid[0].quote_date == TODAY  # today is not future
    assert run(raw(quote_date="2026-11-17"), today=dt.date(2026, 11, 16)).quarantined[
        0
    ].reason_code == "FUTURE_QUOTE_DATE"


def test_numeric_text_and_float_artefacts_accepted():
    row = run(raw(rate_per_kg_inr=" 13.25 ", extra_charges_per_kg_inr=0.1 + 0.2)).valid[0]
    assert row.rate_per_kg_inr == Decimal("13.2500")
    assert row.extra_charges_per_kg_inr == Decimal("0.3000")
    assert run(raw(rate_per_kg_inr=1.0001)).valid[0].rate_per_kg_inr == Decimal("1.0001")
    assert run(raw(rate_per_kg_inr=5)).valid[0].rate_per_kg_inr == Decimal("5.0000")


def test_zero_extra_is_valid():
    assert run(raw(extra_charges_per_kg_inr=0)).valid[0].extra_charges_per_kg_inr == 0


def test_multiple_failures_reported_first_by_column_order():
    result = run(raw(carrier_id="C9", rate_per_kg_inr=-1, quote_date="2026-12-31"))
    q = result.quarantined[0]
    assert q.reason_code == "UNKNOWN_CARRIER"
    for code in ("UNKNOWN_CARRIER", "NON_POSITIVE_RATE", "FUTURE_QUOTE_DATE"):
        assert code in q.reason_message
    assert q.reason_codes == ("UNKNOWN_CARRIER", "NON_POSITIVE_RATE", "FUTURE_QUOTE_DATE")


def test_quarantine_keeps_row_number_and_raw_values():
    result = run(raw(n=9, rate_per_kg_inr="abc"))
    q = result.quarantined[0]
    assert q.source_row_number == 9
    assert q.raw_values["rate_per_kg_inr"] == "abc"


def test_good_and_bad_rows_split_preserving_row_order():
    result = run(raw(2), raw(3, origin="Mars"), raw(4))
    assert [r.source_row_number for r in result.valid] == [2, 4]
    assert [r.source_row_number for r in result.quarantined] == [3]
