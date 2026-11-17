"""Pure quotation update rule (PRD section 10.5, DESIGN section 4.4).

``decide`` takes the valid rows of one file and the current quotes by key and
returns what to do with every row. No database, no clock, no row-order effects.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Mapping

from .validation import QuoteKey, ValidRow

OLDER_THAN_CURRENT = "OLDER_THAN_CURRENT"  # "older than current quote"
CONFLICTING_SAME_DATE = "CONFLICTING_SAME_DATE"  # "conflicting same-date quote"
REASON_MESSAGES = {
    OLDER_THAN_CURRENT: "older than current quote",
    CONFLICTING_SAME_DATE: "conflicting same-date quote",
}
HISTORY_REPLACED = "REPLACED"
HISTORY_OLDER_IN_FILE = "OLDER_IN_FILE"


@dataclass(frozen=True)
class CurrentQuote:
    """The stored current quote of a key (rates at scale 4)."""

    quote_date: dt.date
    rate_per_kg_inr: Decimal
    extra_charges_per_kg_inr: Decimal
    extra_charges_note: str | None = None


@dataclass(frozen=True)
class QuarantinedQuote:
    row: ValidRow
    reason_code: str
    reason_message: str


@dataclass(frozen=True)
class Decision:
    new_current: tuple[ValidRow, ...]  # upsert as current (new key or replacing)
    replaced: tuple[tuple[QuoteKey, CurrentQuote], ...]  # old current -> history REPLACED
    history_in_file: tuple[ValidRow, ...]  # older accepted rows -> history OLDER_IN_FILE
    quarantined: tuple[QuarantinedQuote, ...]
    noop: tuple[ValidRow, ...]  # same date, same rates as current
    duplicates: tuple[ValidRow, ...]  # extra copies of an identical quote, counted once

    @property
    def current_row_count(self) -> int:
        return len(self.new_current)

    @property
    def replaced_row_count(self) -> int:
        return len(self.replaced)

    @property
    def file_history_row_count(self) -> int:
        return len(self.history_in_file)

    @property
    def quarantined_row_count(self) -> int:
        return len(self.quarantined)

    @property
    def noop_row_count(self) -> int:
        return len(self.noop)

    @property
    def duplicate_row_count(self) -> int:
        return len(self.duplicates)


def _rates(item: ValidRow | CurrentQuote) -> tuple[Decimal, Decimal]:
    return (item.rate_per_kg_inr, item.extra_charges_per_kg_inr)


def decide(
    valid_rows: Iterable[ValidRow], current_by_key: Mapping[QuoteKey, CurrentQuote]
) -> Decision:
    by_key: dict[QuoteKey, list[ValidRow]] = defaultdict(list)
    for row in valid_rows:
        by_key[row.key].append(row)

    new_current: list[ValidRow] = []
    replaced: list[tuple[QuoteKey, CurrentQuote]] = []
    history: list[ValidRow] = []
    quarantined: list[QuarantinedQuote] = []
    noop: list[ValidRow] = []
    duplicates: list[ValidRow] = []

    def quarantine(rows: Iterable[ValidRow], code: str) -> None:
        quarantined.extend(QuarantinedQuote(r, code, REASON_MESSAGES[code]) for r in rows)

    for key in sorted(by_key):
        # Pre-step: identical (date, base, extra) rows are one quote; lowest row keeps its note.
        groups: dict[tuple, list[ValidRow]] = defaultdict(list)
        for row in sorted(by_key[key], key=lambda r: r.source_row_number):
            groups[(row.quote_date, *_rates(row))].append(row)
        quotes: list[ValidRow] = []
        for members in groups.values():
            quotes.append(members[0])
            duplicates.extend(members[1:])
        latest = max(q.quote_date for q in quotes)
        candidates = [q for q in quotes if q.quote_date == latest]
        older = [q for q in quotes if q.quote_date < latest]
        current = current_by_key.get(key)

        if len(candidates) > 1:  # F7: in-file same-date conflict wins over everything
            quarantine(candidates + older, CONFLICTING_SAME_DATE)
            continue
        candidate = candidates[0]
        if current is None or candidate.quote_date > current.quote_date:
            new_current.append(candidate)
            history.extend(older)
            if current is not None:
                replaced.append((key, current))
        elif candidate.quote_date == current.quote_date:
            if _rates(candidate) == _rates(current):
                noop.append(candidate)
                quarantine(older, OLDER_THAN_CURRENT)  # F1
            else:
                quarantine([candidate] + older, CONFLICTING_SAME_DATE)
        else:
            quarantine([candidate] + older, OLDER_THAN_CURRENT)

    by_row = lambda r: r.source_row_number  # noqa: E731
    return Decision(
        new_current=tuple(sorted(new_current, key=by_row)),
        replaced=tuple(sorted(replaced, key=lambda item: item[0])),
        history_in_file=tuple(sorted(history, key=by_row)),
        quarantined=tuple(sorted(quarantined, key=lambda q: q.row.source_row_number)),
        noop=tuple(sorted(noop, key=by_row)),
        duplicates=tuple(sorted(duplicates, key=by_row)),
    )
