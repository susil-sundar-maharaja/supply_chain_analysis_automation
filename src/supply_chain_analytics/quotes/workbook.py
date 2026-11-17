"""Pure reader for transporter quotation workbooks (PRD section 10.5).

No database and no settings: every cap is a parameter. The reader returns raw
cell values per row; row validation lives in ``validation``.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from typing import Any

from openpyxl import load_workbook

EXPECTED_COLUMNS: tuple[str, ...] = (
    "carrier_id",
    "customer_id",
    "origin",
    "destination",
    "rate_per_kg_inr",
    "extra_charges_per_kg_inr",
    "extra_charges_note",
    "quote_date",
)

UNREADABLE_WORKBOOK = "UNREADABLE_WORKBOOK"
WORKBOOK_TOO_LARGE = "WORKBOOK_TOO_LARGE"
MACRO_WORKBOOK = "MACRO_WORKBOOK"
MULTIPLE_SHEETS = "MULTIPLE_SHEETS"
HEADER_MISMATCH = "HEADER_MISMATCH"
TOO_MANY_ROWS = "TOO_MANY_ROWS"
NO_DATA_ROWS = "NO_DATA_ROWS"


class WorkbookRejected(Exception):
    """The whole file is rejected; none of its rows may load."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RawRow:
    source_row_number: int  # Excel row number (header is row 1)
    values: dict[str, Any]  # keyed by column name, raw cell values


@dataclass(frozen=True)
class WorkbookContent:
    rows: tuple[RawRow, ...]
    skipped_empty_row_count: int


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _check_container(
    data: bytes, max_file_bytes: int, max_uncompressed_bytes: int, max_entries: int
) -> None:
    if len(data) > max_file_bytes:
        raise WorkbookRejected(WORKBOOK_TOO_LARGE, "file is larger than the size limit")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        raise WorkbookRejected(UNREADABLE_WORKBOOK, "file is not a readable xlsx archive") from None
    with archive:
        if any(info.flag_bits & 0x1 for info in infos):
            raise WorkbookRejected(UNREADABLE_WORKBOOK, "encrypted workbook")
        if len(infos) > max_entries:
            raise WorkbookRejected(WORKBOOK_TOO_LARGE, "too many archive entries")
        if sum(info.file_size for info in infos) > max_uncompressed_bytes:
            raise WorkbookRejected(WORKBOOK_TOO_LARGE, "uncompressed size exceeds the limit")
        names = {info.filename.lower() for info in infos}
        if "xl/vbaproject.bin" in names:
            raise WorkbookRejected(MACRO_WORKBOOK, "workbook contains macros")
        if "xl/workbook.xml" not in names:
            raise WorkbookRejected(UNREADABLE_WORKBOOK, "archive is not an xlsx workbook")


def _resolve_header(header_cells: tuple[Any, ...]) -> tuple[list[str], int]:
    """Return (column name per position, width) after trimming trailing empties."""
    cells = list(header_cells)
    while cells and _is_blank(cells[-1]):
        cells.pop()
    names: list[str] = []
    for cell in cells:
        if not isinstance(cell, str):
            raise WorkbookRejected(HEADER_MISMATCH, "header cells must be text")
        names.append(cell.strip())
    if sorted(names) != sorted(EXPECTED_COLUMNS):
        raise WorkbookRejected(
            HEADER_MISMATCH,
            "header must contain exactly the columns " + ", ".join(EXPECTED_COLUMNS),
        )
    return names, len(names)


def read_quote_workbook(
    data: bytes,
    *,
    max_file_bytes: int,
    max_uncompressed_bytes: int,
    max_entries: int,
    max_data_rows: int,
) -> WorkbookContent:
    """Read one quotation workbook or raise :class:`WorkbookRejected`."""
    _check_container(data, max_file_bytes, max_uncompressed_bytes, max_entries)
    try:
        workbook = load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False
        )
    except Exception:  # openpyxl raises many types for malformed input
        raise WorkbookRejected(UNREADABLE_WORKBOOK, "workbook could not be opened") from None
    try:
        if len(workbook.sheetnames) != 1:
            raise WorkbookRejected(MULTIPLE_SHEETS, "workbook must contain exactly one sheet")
        sheet = workbook[workbook.sheetnames[0]]
        try:
            row_iter = sheet.iter_rows(values_only=True)
            header_row = next(row_iter, None)
            if header_row is None:
                raise WorkbookRejected(HEADER_MISMATCH, "sheet has no header row")
            names, width = _resolve_header(tuple(header_row))
            rows: list[RawRow] = []
            skipped = 0
            for offset, cells in enumerate(row_iter, start=2):
                cells = tuple(cells)
                if all(_is_blank(c) for c in cells):
                    skipped += 1
                    continue
                if any(not _is_blank(c) for c in cells[width:]):
                    raise WorkbookRejected(
                        HEADER_MISMATCH, "data found under an unnamed header column"
                    )
                if len(rows) >= max_data_rows:
                    raise WorkbookRejected(TOO_MANY_ROWS, "too many data rows")
                padded = list(cells[:width]) + [None] * (width - len(cells))
                rows.append(RawRow(offset, dict(zip(names, padded))))
        except WorkbookRejected:
            raise
        except Exception:
            raise WorkbookRejected(UNREADABLE_WORKBOOK, "sheet could not be read") from None
    finally:
        workbook.close()
    if not rows:
        raise WorkbookRejected(NO_DATA_ROWS, "workbook has no data rows")
    return WorkbookContent(rows=tuple(rows), skipped_empty_row_count=skipped)
