"""Read-only current-quote lookup for carrier answers (PRD §10.5, §16.3).

Lookup order: the customer's own quote for the route, else the carrier's all-customers quote,
else no quote. Rates are stored as scale-4 integers. ``extra_charges_note`` is free text and is
deliberately never read here, so it cannot reach an LLM prompt.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal

_SCALE = Decimal(10_000)
NO_QUOTE_TEXT = "no quote on file"


@dataclass(frozen=True, slots=True)
class QuotedRate:
    source: str  # "CUSTOMER" or "ALL"
    rate: Decimal
    extra: Decimal
    all_in: Decimal


def find_quote(db: sqlite3.Connection, carrier_id: str, customer_id: str,
               origin: str, destination: str) -> QuotedRate | None:
    """Current quote for carrier + route; None when there is none (or no quote tables)."""
    try:
        row = db.execute(
            """SELECT customer_key, rate_per_kg_inr, extra_charges_per_kg_inr FROM carrier_quotes
               WHERE carrier_id = ? AND origin = ? AND destination = ? AND customer_key IN (?, '*')
               ORDER BY customer_key = '*' LIMIT 1""",
            (carrier_id, origin, destination, customer_id)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    rate, extra = Decimal(row[1]) / _SCALE, Decimal(row[2]) / _SCALE
    return QuotedRate("ALL" if row[0] == "*" else "CUSTOMER", rate, extra, rate + extra)


def _money(value: Decimal) -> str:
    return f"₹{value:.2f}"


def format_quote(quote: QuotedRate | None) -> str:
    if quote is None:
        return NO_QUOTE_TEXT
    if quote.extra == 0:
        return f"quoted {_money(quote.all_in)}/kg all-in"
    return f"quoted {_money(quote.rate)} + {_money(quote.extra)} extra = {_money(quote.all_in)}/kg all-in"
