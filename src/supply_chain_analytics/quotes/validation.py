"""Pure per-row validation for transporter quotations (PRD section 10.5).

Known-entity sets and "today" are parameters; nothing is read from a database
or from settings. Every failure of a row is collected; the first one in column
order is the row's ``reason_code``.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Collection, Iterable

from .workbook import RawRow

ALL_CUSTOMERS_KEY = "*"
MAX_NOTE_LENGTH = 500
_RATE_TEXT = re.compile(r"^[+-]?(\d+(\.\d+)?|\.\d+)$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SCALE = Decimal("0.0001")
_ARTEFACT_TOLERANCE = Decimal("1e-9")

QuoteKey = tuple[str, str, str, str]  # carrier, customer key ('*' = all), origin, destination


@dataclass(frozen=True)
class ValidRow:
    source_row_number: int
    carrier_id: str
    customer_id: str | None  # None = quote for all customers
    origin: str
    destination: str
    rate_per_kg_inr: Decimal  # scale 4
    extra_charges_per_kg_inr: Decimal  # scale 4, blank = 0
    extra_charges_note: str | None
    quote_date: dt.date

    @property
    def customer_key(self) -> str:
        return self.customer_id if self.customer_id is not None else ALL_CUSTOMERS_KEY

    @property
    def key(self) -> QuoteKey:
        return (self.carrier_id, self.customer_key, self.origin, self.destination)


@dataclass(frozen=True)
class QuarantinedRow:
    source_row_number: int
    reason_code: str  # first failure in column order
    reason_codes: tuple[str, ...]
    reason_message: str
    raw_values: dict[str, Any]


@dataclass(frozen=True)
class ValidationResult:
    valid: tuple[ValidRow, ...]
    quarantined: tuple[QuarantinedRow, ...]


class _Fail(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _text_id(value: Any, field: str, invalid: str, missing: str | None) -> str:
    if _blank(value):
        raise _Fail(missing or invalid, f"{field} is blank")
    if not isinstance(value, str):
        raise _Fail(invalid, f"{field} must be text")
    return value.strip()


def _decimal(value: Any, field: str, invalid: str) -> Decimal:
    if isinstance(value, bool):
        raise _Fail(invalid, f"{field} must be a number, not a boolean")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _Fail(invalid, f"{field} is not a finite number")
        number = Decimal(repr(value))
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise _Fail(invalid, f"{field} is not a finite number")
        number = value
    elif isinstance(value, str) and _RATE_TEXT.match(value.strip()):
        number = Decimal(value.strip())
    else:
        raise _Fail(invalid, f"{field} is not a number")
    try:
        quantized = number.quantize(_SCALE)
    except InvalidOperation:  # too many digits for the decimal context: never storable
        raise _Fail(invalid, f"{field} is too large") from None
    if abs(number - quantized) >= _ARTEFACT_TOLERANCE:
        raise _Fail(invalid, f"{field} has more than 4 decimal places")
    return quantized


def _quote_date(value: Any, today: dt.date) -> dt.date:
    if _blank(value):
        raise _Fail("MISSING_QUOTE_DATE", "quote_date is blank")
    if isinstance(value, dt.datetime):
        if value.time() != dt.time(0, 0):
            raise _Fail("INVALID_QUOTE_DATE", "quote_date must not carry a time of day")
        result = value.date()
    elif isinstance(value, dt.date):
        result = value
    elif isinstance(value, str):
        text = value.strip()
        try:
            if not _ISO_DATE.match(text):
                raise ValueError(text)
            result = dt.date.fromisoformat(text)
        except ValueError:
            raise _Fail("INVALID_QUOTE_DATE", "quote_date must be YYYY-MM-DD") from None
    else:
        raise _Fail("INVALID_QUOTE_DATE", "quote_date must be a date")
    if result > today:
        raise _Fail("FUTURE_QUOTE_DATE", "quote_date is in the future")
    return result


def _validate_one(
    row: RawRow,
    carriers: Collection[str],
    customers: Collection[str],
    origins: Collection[str],
    destinations: Collection[str],
    today: dt.date,
) -> ValidRow | QuarantinedRow:
    v = row.values
    failures: list[_Fail] = []

    def attempt(fn):
        try:
            return fn()
        except _Fail as fail:
            failures.append(fail)
            return None

    def carrier():
        value = _text_id(v.get("carrier_id"), "carrier_id", "INVALID_CARRIER", None)
        if value not in carriers:
            raise _Fail("UNKNOWN_CARRIER", f"carrier_id {value!r} is not a known carrier")
        return value

    def customer():
        raw_value = v.get("customer_id")
        if _blank(raw_value):
            return None
        value = _text_id(raw_value, "customer_id", "INVALID_CUSTOMER", None)
        if value not in customers:
            raise _Fail("UNKNOWN_CUSTOMER", f"customer_id {value!r} is not a known customer")
        return value

    def location(field: str, known: Collection[str], missing: str, unknown: str):
        value = _text_id(v.get(field), field, unknown, missing)
        if value not in known:
            raise _Fail(unknown, f"{field} {value!r} is not a location in shipment data")
        return value

    def base():
        number = _decimal(v.get("rate_per_kg_inr"), "rate_per_kg_inr", "INVALID_RATE")
        if number <= 0:
            raise _Fail("NON_POSITIVE_RATE", "rate_per_kg_inr must be greater than 0")
        return number

    def extra():
        if _blank(v.get("extra_charges_per_kg_inr")):
            return Decimal(0).quantize(_SCALE)
        number = _decimal(
            v.get("extra_charges_per_kg_inr"), "extra_charges_per_kg_inr", "INVALID_EXTRA_CHARGE"
        )
        if number < 0:
            raise _Fail("NEGATIVE_EXTRA_CHARGE", "extra_charges_per_kg_inr must not be negative")
        return number

    def note():
        value = v.get("extra_charges_note")
        if _blank(value):
            return None
        if not isinstance(value, str):
            raise _Fail("INVALID_NOTE", "extra_charges_note must be text")
        value = value.strip()
        if len(value) > MAX_NOTE_LENGTH:
            raise _Fail("INVALID_NOTE", f"extra_charges_note exceeds {MAX_NOTE_LENGTH} characters")
        return value

    carrier_id = attempt(carrier)
    customer_id = attempt(customer)
    origin = attempt(lambda: location("origin", origins, "MISSING_ORIGIN", "UNKNOWN_ORIGIN"))
    destination = attempt(
        lambda: location("destination", destinations, "MISSING_DESTINATION", "UNKNOWN_DESTINATION")
    )
    rate = attempt(base)
    extra_charge = attempt(extra)
    note_text = attempt(note)
    quote_date = attempt(lambda: _quote_date(v.get("quote_date"), today))

    if failures:
        codes = tuple(f.code for f in failures)
        return QuarantinedRow(
            source_row_number=row.source_row_number,
            reason_code=codes[0],
            reason_codes=codes,
            reason_message="; ".join(f"{f.code}: {f.message}" for f in failures),
            raw_values=dict(v),
        )
    return ValidRow(
        source_row_number=row.source_row_number,
        carrier_id=carrier_id,
        customer_id=customer_id,
        origin=origin,
        destination=destination,
        rate_per_kg_inr=rate,
        extra_charges_per_kg_inr=extra_charge,
        extra_charges_note=note_text,
        quote_date=quote_date,
    )


def validate_rows(
    rows: Iterable[RawRow],
    *,
    known_carriers: Collection[str],
    known_customers: Collection[str],
    known_origins: Collection[str],
    known_destinations: Collection[str],
    today: dt.date,
) -> ValidationResult:
    """Split raw rows into valid rows and quarantined rows (never dropped)."""
    valid: list[ValidRow] = []
    quarantined: list[QuarantinedRow] = []
    for row in rows:
        outcome = _validate_one(
            row, known_carriers, known_customers, known_origins, known_destinations, today
        )
        (valid if isinstance(outcome, ValidRow) else quarantined).append(outcome)
    return ValidationResult(valid=tuple(valid), quarantined=tuple(quarantined))
