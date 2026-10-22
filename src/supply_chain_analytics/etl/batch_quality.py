"""Inactive, disk-backed O2-B evaluator for one complete scratch workspace.

The legacy evaluator and M4/M5 handoff remain the production path. This module
keeps run-sized state in the verified SQLite main database and yields bounded
pages; a partly evaluated workspace is never a valid result.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from typing import Iterator, Sequence
from uuid import UUID

import numpy as np
import pandas as pd

from supply_chain_analytics.etl.models import (
    Action, BatchStatus, DQEvent, QuarantineRecord, ReasonCode, Severity,
)
from supply_chain_analytics.etl.quality import (
    BUSINESS_KEYS, CRITICAL_COLUMNS, IQR_MINIMUM_GROUP_SIZE, IQR_MULTIPLIER,
    KPI_CRITICAL_COLUMNS, MASTER_MAPPINGS, RECORD_TYPE, _event,
    _exact_mismatch, _numeric_mismatch, _safe_scalar,
)
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.etl.spool import ScratchWorkspace, _quoted, _typed_scalar


_COLUMNS_SQL = ", ".join(_quoted(column) for column in CANONICAL_COLUMNS)
_DERIVED_COLUMNS = (
    "order_value", "total_weight_kg", "freight_cost_per_kg", "transit_time_hours",
    "turnaround_time_hours", "delivery_delay_days", "vehicle_utilization_pct",
    "damage_pct", "on_time_flag", "in_full_flag", "otif_flag", "stockout_flag",
)
_MASK_PHASE = 2
_DERIVED_PHASE = 3
_IQR_FIELDS = ("freight_cost", "downtime_minutes", "ordered_quantity", "transit_time_hours")
_PAGE = 256


@dataclass(frozen=True)
class BatchDisposition:
    source_row_number: int
    kind: str
    reason_code: ReasonCode | None
    reason_message: str | None


@dataclass(frozen=True)
class BatchReconciliation:
    source_rows: int
    accepted_rows: int
    quarantined_rows: int
    removed_duplicate_rows: int
    raw_exact_duplicate_rows: int
    warning_count: int
    error_count: int
    correction_count: int
    outlier_flag_count: int

    @property
    def is_balanced(self) -> bool:
        return self.source_rows == (
            self.accepted_rows + self.quarantined_rows + self.removed_duplicate_rows
        )


@dataclass(frozen=True)
class BatchQualityResult:
    """Small metadata handoff with replayable, at-most-one-chunk readers."""

    ingestion_run_id: UUID
    workspace: ScratchWorkspace
    reconciliation: BatchReconciliation
    batch_status: BatchStatus

    def iter_accepted_chunks(self) -> Iterator[pd.DataFrame]:
        for raw, _ in self.workspace.iter_chunks():
            work = self.workspace.work_chunk(raw.index)
            with self.workspace.dq_session() as db:
                statuses = dict(db.execute(
                    "SELECT source_row_number, disposition FROM dq_state "
                    "WHERE source_row_number BETWEEN ? AND ? ORDER BY source_row_number",
                    (int(raw.index[0]), int(raw.index[-1])),
                ).fetchall())
            accepted = [row for row in work.index if statuses[int(row)] == "ACTIVE"]
            if accepted:
                yield work.loc[accepted, CANONICAL_COLUMNS]

    def iter_dispositions(self) -> Iterator[BatchDisposition]:
        with self.workspace.dq_session() as db:
            cursor = db.execute(
                "SELECT source_row_number, disposition, reason_code, reason_message "
                "FROM dq_state ORDER BY source_row_number"
            )
            while rows := cursor.fetchmany(_PAGE):
                for row, disposition, code, message in rows:
                    kind = "ACCEPTED" if disposition == "ACTIVE" else disposition
                    yield BatchDisposition(row, kind, ReasonCode(code) if code else None, message)

    def iter_events(self) -> Iterator[DQEvent]:
        with self.workspace.dq_session() as db:
            cursor = db.execute(
                "SELECT payload FROM dq_events INDEXED BY dq_event_order "
                "ORDER BY phase, rule, source_row_number, event_id"
            )
            while rows := cursor.fetchmany(_PAGE):
                for (payload,) in rows:
                    yield _decode_event(payload)

    def iter_event_evidence(self) -> Iterator[tuple[DQEvent, int | None]]:
        """Generation order plus the final quarantine relationship for v1 hashing."""
        with self.workspace.dq_session() as db:
            cursor = db.execute(
                "SELECT e.payload, CASE WHEN s.disposition = 'QUARANTINED' "
                "THEN s.source_row_number ELSE NULL END "
                "FROM dq_events AS e INDEXED BY dq_event_order "
                "LEFT JOIN dq_state AS s ON s.source_row_number = e.source_row_number "
                "ORDER BY e.phase, e.rule, e.source_row_number, e.event_id"
            )
            while rows := cursor.fetchmany(_PAGE):
                for payload, quarantine_source_row in rows:
                    yield _decode_event(payload), quarantine_source_row

    def iter_quarantines(self) -> Iterator[QuarantineRecord]:
        with self.workspace.dq_session() as db:
            cursor = db.execute(
                f"SELECT s.source_row_number, s.reason_code, s.reason_message, {_COLUMNS_SQL} "
                "FROM dq_state AS s JOIN raw_rows AS r "
                "ON r.source_row_number = s.source_row_number "
                "WHERE s.disposition = 'QUARANTINED' ORDER BY s.source_row_number"
            )
            while rows := cursor.fetchmany(_PAGE):
                for row in rows:
                    source, code, message = row[:3]
                    raw_record = dict(zip(CANONICAL_COLUMNS, row[3:], strict=True))
                    key = _business_key_values(
                        *(_working_value(db, source, column) for column in BUSINESS_KEYS)
                    )
                    yield QuarantineRecord(
                        self.ingestion_run_id, source, RECORD_TYPE, key,
                        raw_record, ReasonCode(code), message,
                    )


def _encode_event(event: DQEvent) -> str:
    return json.dumps(
        [str(event.ingestion_run_id), event.source_row_number, event.record_type,
         event.business_key, event.field_name, event.rule_code.value, event.issue_type,
         event.severity.value, event.action.value, event.before_value,
         event.after_value, event.message],
        ensure_ascii=False, separators=(",", ":"),
    )


def _decode_event(payload: str) -> DQEvent:
    (run, row, record_type, key, field, code, issue_type, severity, action,
     before, after, message) = json.loads(payload)
    return DQEvent(
        UUID(run), row, record_type, key, field, ReasonCode(code), issue_type,
        Severity(severity), Action(action), before, after, message,
    )


def _emit(db, phase: int, rule: int, event: DQEvent) -> None:
    db.execute(
        "INSERT INTO dq_events (phase, rule, source_row_number, rule_code, severity, payload) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (phase, rule, event.source_row_number, event.rule_code.value,
         event.severity.value, _encode_event(event)),
    )


def _quarantine(db, row: int, code: ReasonCode, message: str) -> None:
    db.execute(
        "UPDATE dq_state SET disposition = 'QUARANTINED', reason_code = ?, "
        "reason_message = ? WHERE source_row_number = ? "
        "AND disposition IN ('ACTIVE', 'QUARANTINED') AND reason_code IS NULL",
        (code.value, message, row),
    )


def _business_key_values(*values: object) -> str | None:
    parts = [f"{column}={_safe_scalar(value)}" for column, value in zip(BUSINESS_KEYS, values, strict=True)
             if _safe_scalar(value) is not None]
    return ";".join(parts) or None


def _working_value(db, row: int, column: str) -> object:
    return db.execute(
        f"SELECT {_quoted(column)} FROM dq_work WHERE source_row_number = ?", (row,)
    ).fetchone()[0]


def _db_event(
    db, run_id: UUID, row: int, code: ReasonCode, severity: Severity,
    action: Action, *, field: str | None = None, before: object = None,
    after: object = None, message: str | None = None,
) -> DQEvent:
    keys = db.execute(
        "SELECT order_line_id, production_order_id, shipment_id "
        "FROM dq_work WHERE source_row_number = ?", (row,)
    ).fetchone()
    return DQEvent(
        run_id, row, RECORD_TYPE, _business_key_values(*keys), field,
        code, code.value, severity, action, _safe_scalar(before),
        _safe_scalar(after), message,
    )


def _fingerprint(values: Sequence[object]) -> str:
    # The fingerprint narrows an indexed lookup; every match is checked by value.
    normalized = []
    for value in values:
        if value is None:
            normalized.append(["n"])
        elif isinstance(value, float):
            normalized.append(["f", (0.0 if value == 0 else value).hex()])
        elif isinstance(value, int):
            normalized.append(["i", value])
        else:
            normalized.append(["s", value])
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _same_values(left: Sequence[object], right: Sequence[object]) -> bool:
    return all(
        (a is None and b is None) or (a is not None and b is not None and a == b)
        for a, b in zip(left, right, strict=True)
    )


def _matched_representative(db, table: str, source_table: str, digest: str,
                            values: Sequence[object]) -> int | None:
    cursor = db.execute(
        f"SELECT source_row_number FROM {table} WHERE fingerprint = ? "
        "ORDER BY source_row_number", (digest,)
    )
    for (first_row,) in cursor:
        prior = db.execute(
            f"SELECT {_COLUMNS_SQL} FROM {source_table} WHERE source_row_number = ?",
            (first_row,),
        ).fetchone()
        if _same_values(values, prior):
            return first_row
    return None


def _raw_duplicates(run_id: UUID, workspace: ScratchWorkspace) -> None:
    for raw, normalized in workspace.iter_chunks():
        with workspace.dq_session(write=True) as db:
            for row, values in raw.iterrows():
                source = int(row)
                actual = tuple(str(value) for value in values)
                digest = _fingerprint(actual)
                first = _matched_representative(
                    db, "dq_raw_representatives", "raw_rows", digest, actual,
                )
                if first is None:
                    db.execute(
                        "INSERT INTO dq_raw_representatives VALUES (?, ?)", (digest, source)
                    )
                    continue
                db.execute(
                    "UPDATE dq_state SET disposition = 'RAW_DUPLICATE' "
                    "WHERE source_row_number = ?", (source,),
                )
                _emit(db, 0, 0, _event(
                    run_id, normalized.dataframe, source, ReasonCode.EXACT_DUPLICATE,
                    Severity.INFO, Action.REMOVE_DUPLICATE,
                    message="Later exact source-row copy removed",
                ))


def _canonical_duplicates(run_id: UUID, workspace: ScratchWorkspace) -> None:
    for raw, _ in workspace.iter_chunks():
        work = workspace.work_chunk(raw.index)
        with workspace.dq_session(write=True) as db:
            dispositions = dict(db.execute(
                "SELECT source_row_number, disposition FROM dq_state "
                "WHERE source_row_number BETWEEN ? AND ? ORDER BY source_row_number",
                (int(raw.index[0]), int(raw.index[-1])),
            ).fetchall())
            for row, values in work.iterrows():
                source = int(row)
                if dispositions[source] != "ACTIVE":
                    continue
                actual = tuple(_typed_scalar(column, value) for column, value in
                               zip(CANONICAL_COLUMNS, values, strict=True))
                digest = _fingerprint(actual)
                first = _matched_representative(
                    db, "dq_typed_representatives", "dq_work", digest, actual,
                )
                if first is None:
                    db.execute(
                        "INSERT INTO dq_typed_representatives VALUES (?, ?)",
                        (digest, source),
                    )
                    continue
                db.execute(
                    "UPDATE dq_state SET disposition = 'CANONICAL_DUPLICATE' "
                    "WHERE source_row_number = ?", (source,),
                )
                _emit(db, 0, 1, _event(
                    run_id, work, source, ReasonCode.DUPLICATE_BUSINESS_KEY,
                    Severity.INFO, Action.REMOVE_DUPLICATE,
                    message="Canonically identical business-key row removed",
                ))


def _surviving(db, column: str):
    """Stream survivors in one prebuilt identifier index, including quarantines."""
    return db.execute(
        f"SELECT w.{_quoted(column)}, w.source_row_number FROM dq_work AS w "
        f"INDEXED BY dq_work_{column} JOIN dq_state AS s "
        "ON s.source_row_number = w.source_row_number "
        f"WHERE w.{_quoted(column)} IS NOT NULL "
        "AND s.disposition NOT IN ('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') "
        f"ORDER BY w.{_quoted(column)}, w.source_row_number"
    )


def _business_conflicts(run_id: UUID, workspace: ScratchWorkspace) -> None:
    for ordinal, key in enumerate(BUSINESS_KEYS, start=2):
        with workspace.dq_session(write=True) as db:
            previous: object = None
            repeated = False
            for value, _ in _surviving(db, key):
                if value != previous:
                    previous, repeated = value, False
                elif not repeated:
                    repeated = True
                    # Scan this one indexed group; never retain its row identities.
                    members = db.execute(
                        f"SELECT w.source_row_number, w.{_quoted(key)} FROM dq_work AS w "
                        f"INDEXED BY dq_work_{key} JOIN dq_state AS s "
                        "ON s.source_row_number = w.source_row_number "
                        f"WHERE w.{_quoted(key)} = ? AND s.disposition NOT IN "
                        "('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') "
                        "ORDER BY w.source_row_number", (value,),
                    )
                    for row, before in members:
                        message = f"Conflicting rows share {key}"
                        _quarantine(db, row, ReasonCode.CONFLICTING_BUSINESS_KEY, message)
                        _emit(db, 0, ordinal, _db_event(
                            db, run_id, row, ReasonCode.CONFLICTING_BUSINESS_KEY,
                            Severity.ERROR, Action.QUARANTINE, field=key,
                            before=before, message=message,
                        ))


def _apply_master_group(db, run_id: UUID, ordinal: int, identifier: str,
                        field: str, identity: object, trusted: object,
                        conflicting: bool) -> None:
    members = db.execute(
        f"SELECT w.source_row_number, w.{_quoted(field)} FROM dq_work AS w "
        f"INDEXED BY dq_work_{identifier} JOIN dq_state AS s "
        "ON s.source_row_number = w.source_row_number "
        f"WHERE w.{_quoted(identifier)} = ? AND s.disposition NOT IN "
        "('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') ORDER BY w.source_row_number",
        (identity,),
    )
    for row, before in members:
        if conflicting:
            message = f"{identifier} maps to conflicting {field} values"
            _quarantine(db, row, ReasonCode.CONFLICTING_BUSINESS_KEY, message)
            _emit(db, 1, ordinal * 2, _db_event(
                db, run_id, row, ReasonCode.CONFLICTING_BUSINESS_KEY,
                Severity.ERROR, Action.QUARANTINE, field=field,
                before=before, message=message,
            ))
        elif trusted is not None and before is None:
            _emit(db, 1, ordinal * 2 + 1, _db_event(
                db, run_id, row, ReasonCode.SAFE_CORRECTION,
                Severity.INFO, Action.CORRECT, field=field, before=None,
                after=trusted,
                message=f"Recovered {field} from unambiguous {identifier} mapping",
            ))
            db.execute(
                f"UPDATE dq_work SET {_quoted(field)} = ? WHERE source_row_number = ?",
                (trusted, row),
            )


def _master_mappings(run_id: UUID, workspace: ScratchWorkspace) -> None:
    for ordinal, (identifier, field) in enumerate(MASTER_MAPPINGS):
        with workspace.dq_session(write=True) as db:
            previous: object = None
            trusted: object = None
            conflicting = False
            cursor = db.execute(
                f"SELECT w.{_quoted(identifier)}, w.{_quoted(field)} FROM dq_work AS w "
                f"INDEXED BY dq_work_{identifier} JOIN dq_state AS s "
                "ON s.source_row_number = w.source_row_number "
                f"WHERE w.{_quoted(identifier)} IS NOT NULL AND s.disposition NOT IN "
                "('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') "
                f"ORDER BY w.{_quoted(identifier)}, w.source_row_number"
            )
            for identity, value in cursor:
                if identity != previous:
                    if previous is not None:
                        _apply_master_group(
                            db, run_id, ordinal, identifier, field,
                            previous, trusted, conflicting,
                        )
                    previous, trusted, conflicting = identity, None, False
                if value is not None:
                    if trusted is None:
                        trusted = value
                    elif value != trusted:
                        conflicting = True
            if previous is not None:
                _apply_master_group(
                    db, run_id, ordinal, identifier, field,
                    previous, trusted, conflicting,
                )


def _selected_rows(mask: pd.Series) -> Iterator[int]:
    for row in mask.index[mask.fillna(False)]:
        yield int(row)


def _local_rules(run_id: UUID, workspace: ScratchWorkspace) -> None:
    for raw_chunk, normalized in workspace.iter_chunks():
        work_chunk = workspace.work_chunk(raw_chunk.index)
        with workspace.dq_session(write=True) as db:
            dispositions = dict(db.execute(
                "SELECT source_row_number, disposition FROM dq_state "
                "WHERE source_row_number BETWEEN ? AND ? ORDER BY source_row_number",
                (int(raw_chunk.index[0]), int(raw_chunk.index[-1])),
            ).fetchall())
            survivors = [row for row in raw_chunk.index if dispositions[int(row)] not in
                         {"RAW_DUPLICATE", "CANONICAL_DUPLICATE"}]
            if not survivors:
                continue
            raw = raw_chunk.loc[survivors]
            work = work_chunk.loc[survivors].copy()
            rule = 0

            for column, mask in normalized.invalid_type_masks.items():
                for row in _selected_rows(mask.reindex(work.index, fill_value=False)):
                    message = f"Nonblank {column} value could not be converted"
                    _quarantine(db, row, ReasonCode.INVALID_TYPE, message)
                    _emit(db, _MASK_PHASE, rule, _event(
                        run_id, work, row, ReasonCode.INVALID_TYPE,
                        Severity.ERROR, Action.QUARANTINE, field=column,
                        before=raw.at[row, column], message=message,
                    ))
                rule += 1

            for column in CRITICAL_COLUMNS:
                for row in _selected_rows(work[column].isna()):
                    message = f"Required field {column} is missing"
                    _quarantine(db, row, ReasonCode.MISSING_CRITICAL_FIELD, message)
                    _emit(db, _MASK_PHASE, rule, _event(
                        run_id, work, row, ReasonCode.MISSING_CRITICAL_FIELD,
                        Severity.ERROR, Action.QUARANTINE, field=column, message=message,
                    ))
                rule += 1

            for column in KPI_CRITICAL_COLUMNS:
                for row in _selected_rows(work[column].isna()):
                    _emit(db, _MASK_PHASE, rule, _event(
                        run_id, work, row, ReasonCode.KPI_FIELD_MISSING,
                        Severity.WARNING, Action.EXCLUDE_KPI, field=column,
                        message=f"Missing {column}; affected future KPI must exclude row",
                    ))
                rule += 1

            def invalid(mask: pd.Series, field: str, message: str,
                        code: ReasonCode = ReasonCode.INVALID_RANGE) -> None:
                nonlocal rule
                for row in _selected_rows(mask):
                    _quarantine(db, row, code, message)
                    _emit(db, _MASK_PHASE, rule, _event(
                        run_id, work, row, code, Severity.ERROR, Action.QUARANTINE,
                        field=field, before=work.at[row, field], message=message,
                    ))
                rule += 1

            invalid(work["ordered_quantity"].notna() & work["ordered_quantity"].le(0),
                    "ordered_quantity", "ordered_quantity must be positive")
            nonnegative = (
                "planned_production_qty", "actual_production_qty", "defective_quantity",
                "downtime_minutes", "opening_stock", "received_quantity", "available_stock",
                "dispatched_quantity", "closing_stock", "reorder_level", "shipped_quantity",
                "delivered_quantity", "damaged_quantity", "freight_cost", "distance_km",
                "unit_weight_kg", "total_weight_kg", "vehicle_capacity_kg",
                "supplier_lead_time_days",
            )
            for column in nonnegative:
                invalid(work[column].notna() & work[column].lt(0), column,
                        f"{column} must be nonnegative")
            invalid(
                work["delivered_quantity"].notna() & work["shipped_quantity"].notna()
                & work["delivered_quantity"].gt(work["shipped_quantity"]),
                "delivered_quantity", "delivered_quantity exceeds shipped_quantity",
                ReasonCode.BUSINESS_RULE_VIOLATION,
            )
            invalid(
                work["damaged_quantity"].notna() & work["shipped_quantity"].notna()
                & work["damaged_quantity"].gt(work["shipped_quantity"]),
                "damaged_quantity", "damaged_quantity exceeds shipped_quantity",
                ReasonCode.BUSINESS_RULE_VIOLATION,
            )
            invalid(
                work["defective_quantity"].notna() & work["actual_production_qty"].notna()
                & work["defective_quantity"].gt(work["actual_production_qty"]),
                "defective_quantity", "defective_quantity exceeds actual_production_qty",
                ReasonCode.BUSINESS_RULE_VIOLATION,
            )
            for start_column, completion_column in (
                ("planned_start_date", "planned_completion_date"),
                ("actual_start_date", "actual_completion_date"),
                ("pickup_timestamp", "delivered_timestamp"),
            ):
                invalid(
                    work[start_column].notna() & work[completion_column].notna()
                    & work[completion_column].lt(work[start_column]),
                    completion_column, f"{completion_column} precedes {start_column}",
                    ReasonCode.BUSINESS_RULE_VIOLATION,
                )
            invalid(
                work["available_stock"].notna()
                & work["opening_stock"].notna()
                & work["received_quantity"].notna()
                & work["available_stock"].ne(work["opening_stock"] + work["received_quantity"]),
                "available_stock", "available_stock inventory equation failed",
                ReasonCode.BUSINESS_RULE_VIOLATION,
            )
            invalid(
                work["closing_stock"].notna()
                & work["available_stock"].notna()
                & work["dispatched_quantity"].notna()
                & work["closing_stock"].ne(work["available_stock"] - work["dispatched_quantity"]),
                "closing_stock", "closing_stock inventory equation failed",
                ReasonCode.BUSINESS_RULE_VIOLATION,
            )
            invalid(
                work["supplier_rating"].notna()
                & ~work["supplier_rating"].between(0, 5, inclusive="both"),
                "supplier_rating", "supplier_rating is outside 0..5",
            )

            warning_rules = (
                (work["received_quantity"].notna()
                 & work["actual_production_qty"].notna()
                 & work["defective_quantity"].notna()
                 & work["received_quantity"].ne(
                     work["actual_production_qty"] - work["defective_quantity"]),
                 "received_quantity",
                 "received_quantity differs from actual production less defects"),
                (work["dispatched_quantity"].notna()
                 & work["shipped_quantity"].notna()
                 & work["dispatched_quantity"].ne(work["shipped_quantity"]),
                 "dispatched_quantity",
                 "dispatched_quantity differs from shipped_quantity"),
            )
            for mask, field, message in warning_rules:
                for row in _selected_rows(mask):
                    _emit(db, _MASK_PHASE, rule, _event(
                        run_id, work, row, ReasonCode.BUSINESS_RULE_VIOLATION,
                        Severity.WARNING, Action.FLAG, field=field,
                        before=work.at[row, field], message=message,
                    ))
                rule += 1

            _derived_rules(db, run_id, work)


def _derived_rules(db, run_id: UUID, work: pd.DataFrame) -> None:
    order_value = np.round(work["ordered_quantity"] * work["unit_price"], 2).astype("Float64")
    total_weight = np.round(work["ordered_quantity"] * work["unit_weight_kg"], 2).astype("Float64")
    shipped_weight = work["shipped_quantity"] * work["unit_weight_kg"]
    freight_per_kg = (work["freight_cost"] / shipped_weight.where(shipped_weight.gt(0))).round(2).astype("Float64")
    transit = ((work["delivered_timestamp"] - work["pickup_timestamp"]).dt.total_seconds() / 3600).round(2).astype("Float64")
    order_start = work["order_date"] + pd.Timedelta(hours=9)
    turnaround = ((work["delivered_timestamp"] - order_start).dt.total_seconds() / 3600).round(2).astype("Float64")
    delay_days = (work["actual_delivery_date"] - work["promised_delivery_date"]).dt.days.clip(lower=0).astype("Int64")
    utilization = (shipped_weight / work["vehicle_capacity_kg"].where(work["vehicle_capacity_kg"].gt(0)) * 100).round(2).astype("Float64")
    damage = (work["damaged_quantity"] / work["shipped_quantity"].where(work["shipped_quantity"].gt(0)) * 100).round(2).astype("Float64")
    on_time = work["actual_delivery_date"].le(work["promised_delivery_date"]).where(
        work["actual_delivery_date"].notna() & work["promised_delivery_date"].notna()
    ).astype("boolean")
    in_full = work["delivered_quantity"].ge(work["ordered_quantity"]).where(
        work["delivered_quantity"].notna() & work["ordered_quantity"].notna()
    ).astype("boolean")
    otif = (on_time & in_full).where(on_time.notna() & in_full.notna()).astype("boolean")
    stockout = work["available_stock"].lt(work["ordered_quantity"]).where(
        work["available_stock"].notna() & work["ordered_quantity"].notna()
    ).astype("boolean")

    for rule, (column, expected, numeric) in enumerate((
        ("order_value", order_value, True),
        ("total_weight_kg", total_weight, True),
        ("freight_cost_per_kg", freight_per_kg, True),
        ("transit_time_hours", transit, True),
        ("turnaround_time_hours", turnaround, True),
        ("delivery_delay_days", delay_days, False),
        ("vehicle_utilization_pct", utilization, True),
        ("damage_pct", damage, True),
        ("on_time_flag", on_time, False),
        ("in_full_flag", in_full, False),
        ("otif_flag", otif, False),
        ("stockout_flag", stockout, False),
    )):
        current = work[column].copy()
        mismatch = _numeric_mismatch(current, expected) if numeric else _exact_mismatch(current, expected)
        for row in _selected_rows(mismatch):
            _emit(db, _DERIVED_PHASE, rule, _event(
                run_id, work, row, ReasonCode.DERIVED_VALUE_MISMATCH,
                Severity.WARNING, Action.FLAG, field=column,
                before=current.at[row], after=expected.at[row],
                message=f"{column} differs from deterministic base-field result",
            ))
            _emit(db, _DERIVED_PHASE, rule, _event(
                run_id, work, row, ReasonCode.SAFE_CORRECTION,
                Severity.INFO, Action.CORRECT, field=column,
                before=current.at[row], after=expected.at[row],
                message=f"{column} replaced from authoritative base fields",
            ))
        work[column] = expected

    placeholders = ", ".join(f"{_quoted(column)} = ?" for column in _DERIVED_COLUMNS)
    db.executemany(
        f"UPDATE dq_work SET {placeholders} WHERE source_row_number = ?",
        (tuple(_typed_scalar(column, work.at[row, column]) for column in _DERIVED_COLUMNS)
         + (int(row),) for row in work.index),
    )

    expected_shipment_status = pd.Series(pd.NA, index=work.index, dtype="string")
    known = in_full.notna() & on_time.notna()
    expected_shipment_status.loc[known & ~in_full] = "Partially Delivered"
    expected_shipment_status.loc[known & in_full & on_time] = "Delivered"
    expected_shipment_status.loc[known & in_full & ~on_time] = "Delivered Late"
    shipment_status_mismatch = (
        expected_shipment_status.notna() & work["shipment_status"].notna()
        & work["shipment_status"].ne(expected_shipment_status)
    )
    for row in _selected_rows(shipment_status_mismatch):
        _emit(db, _DERIVED_PHASE, 12, _event(
            run_id, work, row, ReasonCode.BUSINESS_RULE_VIOLATION,
            Severity.WARNING, Action.FLAG, field="shipment_status",
            before=work.at[row, "shipment_status"], after=expected_shipment_status.at[row],
            message="shipment_status is inconsistent with deterministic helpers; source preserved",
        ))

    late_bad_reason = (
        on_time.eq(False) & work["delay_reason"].notna()
        & work["delay_reason"].eq("No delay").fillna(False)
    )
    delay_reason_is_not_default = work["delay_reason"].ne("No delay").fillna(False)
    ontime_bad_reason = (
        on_time.eq(True) & work["delay_reason"].notna()
        & delay_reason_is_not_default
    )
    for row in sorted(set(_selected_rows(late_bad_reason)) | set(_selected_rows(ontime_bad_reason))):
        _emit(db, _DERIVED_PHASE, 14, _event(
            run_id, work, row, ReasonCode.DELAY_REASON_INCONSISTENT,
            Severity.WARNING, Action.FLAG, field="delay_reason",
            before=work.at[row, "delay_reason"],
            message="delay_reason is inconsistent with on-time result; source preserved",
        ))


def _apply_order_group(db, run_id: UUID, order_id: str, any_not_full: bool,
                       any_late: bool, all_known: bool) -> None:
    expected = (
        "Partially Fulfilled" if any_not_full else
        "Completed Late" if any_late else
        "Completed" if all_known else None
    )
    if expected is None:
        return
    members = db.execute(
        "SELECT w.source_row_number, w.order_status FROM dq_work AS w "
        "INDEXED BY dq_work_order_id JOIN dq_state AS s "
        "ON s.source_row_number = w.source_row_number "
        "WHERE w.order_id = ? AND s.disposition NOT IN "
        "('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') ORDER BY w.source_row_number",
        (order_id,),
    )
    for row, actual in members:
        if actual is not None and actual != expected:
            _emit(db, _DERIVED_PHASE, 13, _db_event(
                db, run_id, row, ReasonCode.BUSINESS_RULE_VIOLATION,
                Severity.WARNING, Action.FLAG, field="order_status",
                before=actual, after=expected,
                message="order_status is inconsistent with line rollup; source preserved",
            ))


def _order_rollups(run_id: UUID, workspace: ScratchWorkspace) -> None:
    with workspace.dq_session(write=True) as db:
        cursor = db.execute(
            "SELECT w.order_id, w.in_full_flag, w.on_time_flag "
            "FROM dq_work AS w INDEXED BY dq_work_order_id "
            "JOIN dq_state AS s ON s.source_row_number = w.source_row_number "
            "WHERE w.order_id IS NOT NULL AND s.disposition NOT IN "
            "('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') "
            "ORDER BY w.order_id, w.source_row_number"
        )
        previous: str | None = None
        any_not_full = any_late = False
        all_known = True
        for order_id, in_full, on_time in cursor:
            if order_id != previous:
                if previous is not None:
                    _apply_order_group(
                        db, run_id, previous, any_not_full, any_late, all_known,
                    )
                previous = order_id
                any_not_full = any_late = False
                all_known = True
            any_not_full |= in_full == 0
            any_late |= on_time == 0
            all_known &= in_full is not None and on_time is not None
        if previous is not None:
            _apply_order_group(
                db, run_id, previous, any_not_full, any_late, all_known,
            )


def _group_key(value: object) -> str:
    if value is None or bool(pd.isna(value)):
        return "N"
    if isinstance(value, (bool, np.bool_)):
        return f"V{int(value)}"
    if isinstance(value, (float, np.floating)) and float(value).is_integer():
        return f"V{int(value)}"
    return f"V{value}"


def _stage_peers(workspace: ScratchWorkspace) -> None:
    for raw, _ in workspace.iter_chunks():
        work = workspace.work_chunk(raw.index)
        distance_band = pd.cut(
            work["distance_km"],
            bins=[-np.inf, 250, 500, 1000, 1500, np.inf], labels=False,
        )
        with workspace.dq_session(write=True) as db:
            dispositions = dict(db.execute(
                "SELECT source_row_number, disposition FROM dq_state "
                "WHERE source_row_number BETWEEN ? AND ? ORDER BY source_row_number",
                (int(raw.index[0]), int(raw.index[-1])),
            ).fetchall())
            for row in work.index:
                source = int(row)
                if dispositions[source] != "ACTIVE":
                    continue
                groups = (
                    (work.at[row, "vehicle_type"], distance_band.at[row]),
                    (work.at[row, "plant_id"], None),
                    (work.at[row, "product_id"], None),
                    (distance_band.at[row], work.at[row, "on_time_flag"]),
                )
                for rule, (field, group) in enumerate(zip(_IQR_FIELDS, groups, strict=True)):
                    value = work.at[row, field]
                    if pd.isna(value):
                        continue
                    group_a, group_b = map(_group_key, group)
                    db.execute(
                        "INSERT INTO dq_peers VALUES (?, ?, ?, ?, ?)",
                        (rule, group_a, group_b, float(value), source),
                    )
                    db.execute(
                        "INSERT INTO dq_peer_counts VALUES (?, ?, ?, 1) "
                        "ON CONFLICT (rule, group_a, group_b) DO UPDATE "
                        "SET peer_count = peer_count + 1",
                        (rule, group_a, group_b),
                    )


def _rank_value(db, rule: int, group_a: str, group_b: str, rank: int) -> float:
    return float(db.execute(
        "SELECT value FROM dq_peers INDEXED BY dq_peer_order "
        "WHERE rule = ? AND group_a = ? AND group_b = ? "
        "ORDER BY value, source_row_number LIMIT 1 OFFSET ?",
        (rule, group_a, group_b, rank),
    ).fetchone()[0])


def _quantile(db, rule: int, group_a: str, group_b: str, count: int,
              fraction: float) -> float:
    rank = (count - 1) * fraction
    lower = math.floor(rank)
    upper = math.ceil(rank)
    left = _rank_value(db, rule, group_a, group_b, lower)
    if lower == upper:
        return left
    right = _rank_value(db, rule, group_a, group_b, upper)
    return float(np.quantile(np.array([left, right]), rank - lower, method="linear"))


def _iqr_flags(run_id: UUID, workspace: ScratchWorkspace) -> None:
    with workspace.dq_session(write=True) as db:
        groups = db.execute(
            "SELECT rule, group_a, group_b, peer_count FROM dq_peer_counts "
            "ORDER BY rule, group_a, group_b"
        )
        for rule, group_a, group_b, count in groups:
            if count < IQR_MINIMUM_GROUP_SIZE:
                continue
            q1 = _quantile(db, rule, group_a, group_b, count, 0.25)
            q3 = _quantile(db, rule, group_a, group_b, count, 0.75)
            spread = q3 - q1
            if not np.isfinite(spread) or spread <= 0:
                continue
            lower = q1 - IQR_MULTIPLIER * spread
            upper = q3 + IQR_MULTIPLIER * spread
            for comparison, bound in (("<", lower), (">", upper)):
                flagged = db.execute(
                    "SELECT source_row_number FROM dq_peers INDEXED BY dq_peer_order "
                    "WHERE rule = ? AND group_a = ? AND group_b = ? "
                    f"AND value {comparison} ? ORDER BY value, source_row_number",
                    (rule, group_a, group_b, bound),
                )
                for (row,) in flagged:
                    field = _IQR_FIELDS[rule]
                    _emit(db, 4, rule, _db_event(
                        db, run_id, row, ReasonCode.OUTLIER_FLAG,
                        Severity.WARNING, Action.FLAG, field=field,
                        before=_working_value(db, row, field),
                        message=(
                            "Transparent grouped IQR advisory flag "
                            f"({IQR_MULTIPLIER:.1f}x multiplier); row retained"
                        ),
                    ))

    # Utilization is an independent deterministic advisory, not a fifth IQR group.
    for raw, _ in workspace.iter_chunks():
        work = workspace.work_chunk(raw.index)
        with workspace.dq_session(write=True) as db:
            dispositions = dict(db.execute(
                "SELECT source_row_number, disposition FROM dq_state "
                "WHERE source_row_number BETWEEN ? AND ? ORDER BY source_row_number",
                (int(raw.index[0]), int(raw.index[-1])),
            ).fetchall())
            for row in _selected_rows(work["vehicle_utilization_pct"].gt(100)):
                if dispositions[row] == "ACTIVE":
                    _emit(db, 4, 4, _event(
                        run_id, work, row, ReasonCode.OUTLIER_FLAG,
                        Severity.WARNING, Action.FLAG,
                        field="vehicle_utilization_pct",
                        before=work.at[row, "vehicle_utilization_pct"],
                        message="Vehicle utilization exceeds 100%; row retained",
                    ))


def _batch_event(run_id: UUID, code: ReasonCode, message: str) -> DQEvent:
    return DQEvent(
        run_id, None, "batch", None, None, code, code.value,
        Severity.FATAL, Action.REJECT_BATCH, message=message,
    )


def _finalize(run_id: UUID, workspace: ScratchWorkspace,
              max_quarantine_ratio: float) -> None:
    with workspace.dq_session(write=True) as db:
        source_rows = workspace.row_count
        state_rows, accepted, quarantined, raw_exact, canonical = db.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(disposition = 'ACTIVE'), 0), "
            "COALESCE(SUM(disposition = 'QUARANTINED'), 0), "
            "COALESCE(SUM(disposition = 'RAW_DUPLICATE'), 0), "
            "COALESCE(SUM(disposition = 'CANONICAL_DUPLICATE'), 0) "
            "FROM dq_state"
        ).fetchone()
        missing = db.execute(
            "SELECT 1 FROM raw_rows AS r LEFT JOIN dq_state AS s "
            "ON s.source_row_number = r.source_row_number "
            "WHERE s.source_row_number IS NULL LIMIT 1"
        ).fetchone()
        balanced = (
            missing is None and state_rows == source_rows
            and source_rows == accepted + quarantined + raw_exact + canonical
        )
        rejected = False
        if not balanced:
            rejected = True
            _emit(db, 5, 0, _batch_event(
                run_id, ReasonCode.RECONCILIATION_FAILURE,
                "Source-row reconciliation did not balance",
            ))
        else:
            eligible = source_rows - raw_exact
            ratio = quarantined / eligible if eligible else 0.0
            if ratio > max_quarantine_ratio:
                rejected = True
                _emit(db, 5, 0, _batch_event(
                    run_id, ReasonCode.QUARANTINE_RATIO_EXCEEDED,
                    "Quarantine ratio exceeded configured maximum",
                ))
        warnings, errors, corrections, outliers = db.execute(
            "SELECT COALESCE(SUM(severity = 'WARNING'), 0), "
            "COALESCE(SUM(severity IN ('ERROR', 'FATAL')), 0), "
            "COALESCE(SUM(rule_code = 'SAFE_CORRECTION'), 0), "
            "COALESCE(SUM(rule_code = 'OUTLIER_FLAG'), 0) FROM dq_events"
        ).fetchone()
        db.execute(
            "UPDATE dq_meta SET state = 'COMPLETE', source_rows = ?, "
            "accepted_rows = ?, quarantined_rows = ?, duplicate_rows = ?, "
            "raw_exact_duplicates = ?, warning_count = ?, error_count = ?, "
            "correction_count = ?, outlier_count = ?, batch_status = ?",
            (source_rows, accepted, quarantined, raw_exact + canonical,
             raw_exact, warnings, errors, corrections, outliers,
             (BatchStatus.REJECTED if rejected else BatchStatus.READY_FOR_LOADING).value),
        )


def load_batch_quality_result(run_id: UUID, workspace: ScratchWorkspace) -> BatchQualityResult:
    """Reopen only a complete, run-matched batch result without materializing it."""
    with workspace.dq_session() as db:
        owner = db.execute("SELECT run_id FROM workspace_meta").fetchone()
        if owner is None or owner[0] != str(run_id):
            raise ValueError("Scratch DQ run identity differs")
        row = db.execute(
            "SELECT state, source_rows, accepted_rows, quarantined_rows, "
            "duplicate_rows, raw_exact_duplicates, warning_count, error_count, "
            "correction_count, outlier_count, batch_status FROM dq_meta"
        ).fetchone()
        if row is None or row[0] != "COMPLETE":
            raise ValueError("Scratch DQ result is incomplete")
    reconciliation = BatchReconciliation(*map(int, row[1:10]))
    return BatchQualityResult(run_id, workspace, reconciliation, BatchStatus(row[10]))


def evaluate_batch_quality(
    run_id: UUID, workspace: ScratchWorkspace, *, max_quarantine_ratio: float = 0.10,
) -> BatchQualityResult:
    """Evaluate one complete O2-A workspace, leaving production routing unchanged.

    On interruption the scratch result stays incomplete and must be discarded
    by its verified owner and rebuilt from the immutable archive.
    """
    if workspace.chunk_rows > 5_000:
        raise ValueError("O2-B source chunks may contain at most 5,000 rows")
    if not 0 <= max_quarantine_ratio <= 1:
        raise ValueError("Quarantine ratio limit must be between zero and one")
    with workspace.dq_session(write=True) as db:
        owner = db.execute("SELECT run_id FROM workspace_meta").fetchone()
        state = db.execute("SELECT state FROM dq_meta").fetchone()
        if owner is None or owner[0] != str(run_id):
            raise ValueError("Scratch DQ run identity differs")
        if state is None or state[0] != "EMPTY":
            raise ValueError("Scratch DQ result was already started")
        db.execute("UPDATE dq_meta SET state = 'PROCESSING'")

    _raw_duplicates(run_id, workspace)
    _canonical_duplicates(run_id, workspace)
    _business_conflicts(run_id, workspace)
    _master_mappings(run_id, workspace)
    _local_rules(run_id, workspace)
    _order_rollups(run_id, workspace)
    _stage_peers(workspace)
    _iqr_flags(run_id, workspace)
    _finalize(run_id, workspace, max_quarantine_ratio)
    return load_batch_quality_result(run_id, workspace)
