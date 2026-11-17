"""S4: whole-file reading and rejection of quotation workbooks."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import pytest

from conftest import HEADER
from supply_chain_analytics.quotes.workbook import (
    WorkbookRejected,
    read_quote_workbook,
)

GOOD = ["C1", None, "Pune", "Delhi", 12.5, None, None, "2026-09-05"]
CAPS = dict(
    max_file_bytes=1_000_000,
    max_uncompressed_bytes=10_000_000,
    max_entries=1000,
    max_data_rows=100,
)


def read(data, **overrides):
    return read_quote_workbook(data, **{**CAPS, **overrides})


def reject_code(data, **overrides):
    with pytest.raises(WorkbookRejected) as info:
        read(data, **overrides)
    return info.value.code


def test_valid_workbook_yields_rows_keyed_by_column_with_excel_row_numbers(make_xlsx):
    content = read(make_xlsx([GOOD, ["C2", "K1", "Goa", "Pune", 9, 1.5, "toll", "2026-09-06"]]))
    assert [r.source_row_number for r in content.rows] == [2, 3]
    assert content.rows[1].values == {
        "carrier_id": "C2",
        "customer_id": "K1",
        "origin": "Goa",
        "destination": "Pune",
        "rate_per_kg_inr": 9,
        "extra_charges_per_kg_inr": 1.5,
        "extra_charges_note": "toll",
        "quote_date": "2026-09-06",
    }
    assert content.skipped_empty_row_count == 0


def test_native_excel_date_cell_is_passed_through(make_xlsx):
    row = list(GOOD)
    row[7] = dt.datetime(2026, 9, 5)
    content = read(make_xlsx([row]))
    assert content.rows[0].values["quote_date"] == dt.datetime(2026, 9, 5)


def test_two_sheets_rejected(make_xlsx):
    assert reject_code(make_xlsx([GOOD], extra_sheets=["Other"])) == "MULTIPLE_SHEETS"


def test_hidden_extra_sheet_still_counts(make_xlsx):
    data = make_xlsx([GOOD], extra_sheets=["Hidden"], hidden_extra=True)
    assert reject_code(data) == "MULTIPLE_SHEETS"


@pytest.mark.parametrize(
    "header",
    [
        ["carrier_id", "customer_id", "origin", "destination", "rate_per_kg_inr",
         "extra_charges_per_kg_inr", "extra_charges_note"],  # missing
        ["carrier_id", "customer_id", "origin", "destination", "rate_per_kg_inr",
         "extra_charges_per_kg_inr", "extra_charges_note", "quote_date", "bonus"],  # extra
        ["carrier_id", "carrier_id", "origin", "destination", "rate_per_kg_inr",
         "extra_charges_per_kg_inr", "extra_charges_note", "quote_date"],  # duplicate
        ["Carrier_ID", "customer_id", "origin", "destination", "rate_per_kg_inr",
         "extra_charges_per_kg_inr", "extra_charges_note", "quote_date"],  # case
        ["carrier", "customer_id", "origin", "destination", "rate_per_kg_inr",
         "extra_charges_per_kg_inr", "extra_charges_note", "quote_date"],  # renamed
    ],
)
def test_bad_header_rejected(make_xlsx, header):
    assert reject_code(make_xlsx([GOOD], header=header)) == "HEADER_MISMATCH"


def test_header_any_order_and_whitespace_accepted(make_xlsx):
    header = [" quote_date ", "carrier_id", "customer_id", "origin", "destination",
              "rate_per_kg_inr", "extra_charges_per_kg_inr", "extra_charges_note"]
    row = ["2026-09-05", "C1", None, "Pune", "Delhi", 12.5, None, None]
    content = read(make_xlsx([row], header=header))
    assert content.rows[0].values["carrier_id"] == "C1"
    assert content.rows[0].values["quote_date"] == "2026-09-05"


def test_trailing_empty_header_cells_ignored(make_xlsx):
    content = read(make_xlsx([GOOD + [None, None]], header=[*HEADER, None, None]))
    assert len(content.rows) == 1


def test_data_under_trailing_empty_header_rejects_file(make_xlsx):
    data = make_xlsx([GOOD + ["stray"]], header=[*HEADER, None])
    assert reject_code(data) == "HEADER_MISMATCH"


def test_header_only_rejected(make_xlsx):
    assert reject_code(make_xlsx([])) == "NO_DATA_ROWS"


def test_only_blank_rows_rejected_as_no_data(make_xlsx):
    assert reject_code(make_xlsx([[None] * 8, ["  "] + [None] * 7])) == "NO_DATA_ROWS"


def test_blank_rows_skipped_and_counted_keeping_excel_row_numbers(make_xlsx):
    content = read(make_xlsx([GOOD, [None] * 8, [" "] + [None] * 7, GOOD]))
    assert [r.source_row_number for r in content.rows] == [2, 5]
    assert content.skipped_empty_row_count == 2


def test_too_many_rows_rejected(make_xlsx):
    assert reject_code(make_xlsx([GOOD] * 4), max_data_rows=3) == "TOO_MANY_ROWS"
    assert len(read(make_xlsx([GOOD] * 3), max_data_rows=3).rows) == 3


@pytest.mark.parametrize("data", [b"not a zip at all", b"", b"PK\x03\x04truncated"])
def test_corrupt_bytes_rejected(data):
    assert reject_code(data) == "UNREADABLE_WORKBOOK"


def test_zip_without_workbook_rejected():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("hello.txt", "hi")
    assert reject_code(buffer.getvalue()) == "UNREADABLE_WORKBOOK"


def _rewrite_zip(data, *, add=None, flag_bits=None):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info))
        for name, payload in (add or {}).items():
            dst.writestr(name, payload)
    result = out.getvalue()
    if flag_bits is not None:
        # set the "encrypted" general-purpose flag in the first central directory entry
        marker = b"PK\x01\x02"
        pos = result.index(marker)
        flags = int.from_bytes(result[pos + 8 : pos + 10], "little") | flag_bits
        result = result[: pos + 8] + flags.to_bytes(2, "little") + result[pos + 10 :]
    return result


def test_macro_part_rejected(make_xlsx):
    data = _rewrite_zip(make_xlsx([GOOD]), add={"xl/vbaProject.bin": b"x"})
    assert reject_code(data) == "MACRO_WORKBOOK"


def test_encrypted_zip_entry_rejected(make_xlsx):
    data = _rewrite_zip(make_xlsx([GOOD]), flag_bits=0x1)
    assert reject_code(data) == "UNREADABLE_WORKBOOK"


def test_file_over_size_cap_rejected(make_xlsx):
    assert reject_code(make_xlsx([GOOD]), max_file_bytes=100) == "WORKBOOK_TOO_LARGE"


def test_uncompressed_total_over_cap_rejected(make_xlsx):
    assert reject_code(make_xlsx([GOOD]), max_uncompressed_bytes=100) == "WORKBOOK_TOO_LARGE"


def test_too_many_zip_entries_rejected(make_xlsx):
    data = _rewrite_zip(make_xlsx([GOOD]), add={f"junk/{i}.txt": b"" for i in range(5)})
    assert reject_code(data, max_entries=4) == "WORKBOOK_TOO_LARGE"


def test_rejection_message_is_present(make_xlsx):
    with pytest.raises(WorkbookRejected) as info:
        read(make_xlsx([GOOD], extra_sheets=["Other"]))
    assert info.value.message
