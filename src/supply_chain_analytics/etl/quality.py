"""Vectorized M4 data-quality, correction, anomaly, and reconciliation logic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from time import perf_counter
from typing import Any, Iterable, Mapping
from uuid import UUID

import numpy as np
import pandas as pd

from supply_chain_analytics.etl.models import (
    Action,
    DQEvent,
    QuarantineRecord,
    ReasonCode,
    Reconciliation,
    Severity,
)
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS


RECORD_TYPE = "order_line_shipment"
BUSINESS_KEYS = ("order_line_id", "production_order_id", "shipment_id")
IQR_MULTIPLIER = 3.0
IQR_MINIMUM_GROUP_SIZE = 50
CRITICAL_COLUMNS = (
    "order_id", "order_line_id", "order_date", "customer_id", "product_id",
    "supplier_id", "plant_id", "production_order_id", "warehouse_id", "shipment_id",
    "carrier_id", "vehicle_id", "ordered_quantity", "planned_production_qty",
    "actual_production_qty", "defective_quantity", "downtime_minutes", "opening_stock",
    "received_quantity", "available_stock", "dispatched_quantity", "closing_stock",
    "reorder_level", "origin", "destination", "distance_km", "shipped_quantity",
    "delivered_quantity", "damaged_quantity",
)
KPI_CRITICAL_COLUMNS = (
    "unit_price", "unit_weight_kg", "supplier_rating", "supplier_lead_time_days",
    "vehicle_capacity_kg", "planned_start_date", "actual_start_date",
    "planned_completion_date", "actual_completion_date", "pickup_date",
    "promised_delivery_date", "actual_delivery_date", "freight_cost",
    "pickup_timestamp", "delivered_timestamp",
)
MASTER_MAPPINGS = (
    ("customer_id", "customer_name"),
    ("carrier_id", "carrier_name"),
    ("supplier_id", "supplier_name"),
    ("supplier_id", "supplier_city"),
    ("supplier_id", "supplier_rating"),
    ("supplier_id", "supplier_lead_time_days"),
    ("plant_id", "plant_city"),
    ("warehouse_id", "warehouse_city"),
    ("product_id", "product_name"),
    ("product_id", "product_category"),
    ("product_id", "unit_weight_kg"),
    ("vehicle_id", "vehicle_type"),
    ("vehicle_id", "vehicle_capacity_kg"),
)


@dataclass(frozen=True)
class QualityOutcome:
    accepted_dataframe: pd.DataFrame
    quarantined_records: tuple[QuarantineRecord, ...]
    dq_events: tuple[DQEvent, ...]
    reconciliation: Reconciliation
    stage_timings_seconds: Mapping[str, float]


def _safe_scalar(value: Any) -> Any:
    if value is None or value is pd.NA:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.isoformat(sep=" ")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _business_key(frame: pd.DataFrame, row: int) -> str | None:
    parts = []
    for column in BUSINESS_KEYS:
        value = _safe_scalar(frame.at[row, column])
        if value is not None:
            parts.append(f"{column}={value}")
    return ";".join(parts) or None


def _event(
    run_id: UUID,
    frame: pd.DataFrame,
    row: int | None,
    code: ReasonCode,
    severity: Severity,
    action: Action,
    *,
    field: str | None = None,
    before: Any = None,
    after: Any = None,
    message: str | None = None,
) -> DQEvent:
    return DQEvent(
        ingestion_run_id=run_id,
        source_row_number=row,
        record_type=RECORD_TYPE if row is not None else "batch",
        business_key=_business_key(frame, row) if row is not None else None,
        field_name=field,
        rule_code=code,
        issue_type=code.value,
        severity=severity,
        action=action,
        before_value=_safe_scalar(before),
        after_value=_safe_scalar(after),
        message=message,
    )


def _rows(mask: pd.Series) -> list[int]:
    return [int(value) for value in mask.index[mask.fillna(False)]]


def _numeric_mismatch(current: pd.Series, expected: pd.Series) -> pd.Series:
    both = current.notna() & expected.notna()
    result = current.isna() ^ expected.isna()
    result.loc[both] = ~np.isclose(
        current.loc[both].astype(float),
        expected.loc[both].astype(float),
        atol=0.01,
        rtol=1e-12,
    )
    return result


def _exact_mismatch(current: pd.Series, expected: pd.Series) -> pd.Series:
    both = current.notna() & expected.notna()
    result = current.isna() ^ expected.isna()
    result.loc[both] = current.loc[both].ne(expected.loc[both])
    return result


def _apply_derived(
    work: pd.DataFrame,
    run_id: UUID,
    events: list[DQEvent],
    column: str,
    expected: pd.Series,
    *,
    numeric: bool,
) -> None:
    current = work[column].copy()
    mismatch = (
        _numeric_mismatch(current, expected)
        if numeric
        else _exact_mismatch(current, expected)
    )
    for row in _rows(mismatch):
        events.append(
            _event(
                run_id, work, row, ReasonCode.DERIVED_VALUE_MISMATCH,
                Severity.WARNING, Action.FLAG, field=column,
                before=current.at[row], after=expected.at[row],
                message=f"{column} differs from deterministic base-field result",
            )
        )
        events.append(
            _event(
                run_id, work, row, ReasonCode.SAFE_CORRECTION,
                Severity.INFO, Action.CORRECT, field=column,
                before=current.at[row], after=expected.at[row],
                message=f"{column} replaced from authoritative base fields",
            )
        )
    work[column] = expected


def _iqr_events(
    frame: pd.DataFrame,
    run_id: UUID,
    events: list[DQEvent],
    column: str,
    groups: Iterable[pd.Series],
    *,
    multiplier: float = IQR_MULTIPLIER,
    minimum_group_size: int = IQR_MINIMUM_GROUP_SIZE,
) -> None:
    helper = pd.DataFrame({"value": frame[column]}, index=frame.index)
    group_names = []
    for number, group in enumerate(groups):
        name = f"group_{number}"
        helper[name] = group.reindex(frame.index)
        group_names.append(name)
    flagged: set[int] = set()
    for _, subset in helper.dropna(subset=["value"]).groupby(group_names, dropna=False):
        values = subset["value"].astype(float)
        if len(values) < minimum_group_size:
            continue
        q1, q3 = values.quantile([0.25, 0.75])
        spread = q3 - q1
        if not np.isfinite(spread) or spread <= 0:
            continue
        mask = (values < q1 - multiplier * spread) | (
            values > q3 + multiplier * spread
        )
        flagged.update(int(row) for row in values.index[mask])
    for row in sorted(flagged):
        events.append(
            _event(
                run_id, frame, row, ReasonCode.OUTLIER_FLAG,
                Severity.WARNING, Action.FLAG, field=column,
                before=frame.at[row, column],
                message=(
                    f"Transparent grouped IQR advisory flag "
                    f"({multiplier:.1f}x multiplier); row retained"
                ),
            )
        )


def evaluate_quality(
    run_id: UUID,
    raw: pd.DataFrame,
    typed: pd.DataFrame,
    invalid_type_masks: Mapping[str, pd.Series],
) -> QualityOutcome:
    """Apply approved M4 rules without writing analytics business tables."""
    timings: dict[str, float] = {}
    events: list[DQEvent] = []
    quarantine_reasons: dict[int, tuple[ReasonCode, str]] = {}

    def quarantine(row: int, code: ReasonCode, message: str) -> None:
        quarantine_reasons.setdefault(row, (code, message))

    started = perf_counter()
    exact_mask = raw.duplicated(subset=list(CANONICAL_COLUMNS), keep="first")
    removed_duplicates = set(_rows(exact_mask))
    for row in sorted(removed_duplicates):
        events.append(
            _event(
                run_id, typed, row, ReasonCode.EXACT_DUPLICATE,
                Severity.INFO, Action.REMOVE_DUPLICATE,
                message="Later exact source-row copy removed",
            )
        )
    work = typed.drop(index=sorted(removed_duplicates)).copy()

    canonical_duplicate_mask = work.duplicated(
        subset=list(CANONICAL_COLUMNS), keep="first"
    )
    canonical_duplicates = set(_rows(canonical_duplicate_mask))
    removed_duplicates.update(canonical_duplicates)
    for row in sorted(canonical_duplicates):
        events.append(
            _event(
                run_id, work, row, ReasonCode.DUPLICATE_BUSINESS_KEY,
                Severity.INFO, Action.REMOVE_DUPLICATE,
                message="Canonically identical business-key row removed",
            )
        )
    work = work.drop(index=sorted(canonical_duplicates))

    for key in BUSINESS_KEYS:
        duplicate_key = work[key].notna() & work[key].duplicated(keep=False)
        for row in _rows(duplicate_key):
            message = f"Conflicting rows share {key}"
            quarantine(row, ReasonCode.CONFLICTING_BUSINESS_KEY, message)
            events.append(
                _event(
                    run_id, work, row, ReasonCode.CONFLICTING_BUSINESS_KEY,
                    Severity.ERROR, Action.QUARANTINE, field=key,
                    before=work.at[row, key], message=message,
                )
            )
    timings["duplicate_detection"] = perf_counter() - started

    started = perf_counter()
    for identifier, field in MASTER_MAPPINGS:
        nonnull = work.loc[work[identifier].notna() & work[field].notna(), [identifier, field]]
        conflicting_ids = nonnull.groupby(identifier, dropna=False)[field].nunique(dropna=True)
        conflicting_ids = conflicting_ids[conflicting_ids > 1].index
        conflict_mask = work[identifier].isin(conflicting_ids)
        for row in _rows(conflict_mask):
            message = f"{identifier} maps to conflicting {field} values"
            quarantine(row, ReasonCode.CONFLICTING_BUSINESS_KEY, message)
            events.append(
                _event(
                    run_id, work, row, ReasonCode.CONFLICTING_BUSINESS_KEY,
                    Severity.ERROR, Action.QUARANTINE, field=field,
                    before=work.at[row, field], message=message,
                )
            )

        trusted = nonnull.loc[~nonnull[identifier].isin(conflicting_ids)]
        mapping = trusted.drop_duplicates(identifier).set_index(identifier)[field]
        recoverable = work[field].isna() & work[identifier].isin(mapping.index)
        for row in _rows(recoverable):
            replacement = mapping.at[work.at[row, identifier]]
            events.append(
                _event(
                    run_id, work, row, ReasonCode.SAFE_CORRECTION,
                    Severity.INFO, Action.CORRECT, field=field,
                    before=None, after=replacement,
                    message=f"Recovered {field} from unambiguous {identifier} mapping",
                )
            )
            work.at[row, field] = replacement

    for column, mask in invalid_type_masks.items():
        for row in _rows(mask.reindex(work.index, fill_value=False)):
            message = f"Nonblank {column} value could not be converted"
            quarantine(row, ReasonCode.INVALID_TYPE, message)
            events.append(
                _event(
                    run_id, work, row, ReasonCode.INVALID_TYPE,
                    Severity.ERROR, Action.QUARANTINE, field=column,
                    before=raw.at[row, column], message=message,
                )
            )

    for column in CRITICAL_COLUMNS:
        for row in _rows(work[column].isna()):
            message = f"Required field {column} is missing"
            quarantine(row, ReasonCode.MISSING_CRITICAL_FIELD, message)
            events.append(
                _event(
                    run_id, work, row, ReasonCode.MISSING_CRITICAL_FIELD,
                    Severity.ERROR, Action.QUARANTINE, field=column, message=message,
                )
            )

    for column in KPI_CRITICAL_COLUMNS:
        for row in _rows(work[column].isna()):
            events.append(
                _event(
                    run_id, work, row, ReasonCode.KPI_FIELD_MISSING,
                    Severity.WARNING, Action.EXCLUDE_KPI, field=column,
                    message=f"Missing {column}; affected future KPI must exclude row",
                )
            )

    def invalid(mask: pd.Series, field: str, message: str, code: ReasonCode = ReasonCode.INVALID_RANGE) -> None:
        for row in _rows(mask):
            quarantine(row, code, message)
            events.append(
                _event(
                    run_id, work, row, code, Severity.ERROR, Action.QUARANTINE,
                    field=field, before=work.at[row, field], message=message,
                )
            )

    invalid(work["ordered_quantity"].notna() & work["ordered_quantity"].le(0), "ordered_quantity", "ordered_quantity must be positive")
    nonnegative = (
        "planned_production_qty", "actual_production_qty", "defective_quantity",
        "downtime_minutes", "opening_stock", "received_quantity", "available_stock",
        "dispatched_quantity", "closing_stock", "reorder_level", "shipped_quantity",
        "delivered_quantity", "damaged_quantity", "freight_cost", "distance_km",
        "unit_weight_kg", "total_weight_kg", "vehicle_capacity_kg",
        "supplier_lead_time_days",
    )
    for column in nonnegative:
        invalid(work[column].notna() & work[column].lt(0), column, f"{column} must be nonnegative")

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
        (
            work["received_quantity"].notna()
            & work["actual_production_qty"].notna()
            & work["defective_quantity"].notna()
            & work["received_quantity"].ne(
                work["actual_production_qty"] - work["defective_quantity"]
            ),
            "received_quantity",
            "received_quantity differs from actual production less defects",
        ),
        (
            work["dispatched_quantity"].notna()
            & work["shipped_quantity"].notna()
            & work["dispatched_quantity"].ne(work["shipped_quantity"]),
            "dispatched_quantity",
            "dispatched_quantity differs from shipped_quantity",
        ),
    )
    for mask, field, message in warning_rules:
        for row in _rows(mask):
            events.append(
                _event(
                    run_id, work, row, ReasonCode.BUSINESS_RULE_VIOLATION,
                    Severity.WARNING, Action.FLAG, field=field,
                    before=work.at[row, field], message=message,
                )
            )
    timings["dq_validation"] = perf_counter() - started

    started = perf_counter()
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

    for column, expected, numeric in (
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
    ):
        _apply_derived(work, run_id, events, column, expected, numeric=numeric)

    expected_shipment_status = pd.Series(pd.NA, index=work.index, dtype="string")
    known = in_full.notna() & on_time.notna()
    expected_shipment_status.loc[known & ~in_full] = "Partially Delivered"
    expected_shipment_status.loc[known & in_full & on_time] = "Delivered"
    expected_shipment_status.loc[known & in_full & ~on_time] = "Delivered Late"
    shipment_status_mismatch = (
        expected_shipment_status.notna()
        & work["shipment_status"].notna()
        & work["shipment_status"].ne(expected_shipment_status)
    )
    for row in _rows(shipment_status_mismatch):
        events.append(
            _event(
                run_id, work, row, ReasonCode.BUSINESS_RULE_VIOLATION,
                Severity.WARNING, Action.FLAG, field="shipment_status",
                before=work.at[row, "shipment_status"], after=expected_shipment_status.at[row],
                message="shipment_status is inconsistent with deterministic helpers; source preserved",
            )
        )

    any_not_full = work["in_full_flag"].eq(False).groupby(work["order_id"], dropna=False).transform("any")
    any_late = work["on_time_flag"].eq(False).groupby(work["order_id"], dropna=False).transform("any")
    all_known = (
        work["in_full_flag"].notna().groupby(work["order_id"], dropna=False).transform("all")
        & work["on_time_flag"].notna().groupby(work["order_id"], dropna=False).transform("all")
    )
    expected_order_status = pd.Series(pd.NA, index=work.index, dtype="string")
    expected_order_status.loc[any_not_full] = "Partially Fulfilled"
    expected_order_status.loc[~any_not_full & any_late] = "Completed Late"
    expected_order_status.loc[~any_not_full & ~any_late & all_known] = "Completed"
    expected_order_status.loc[work["order_id"].isna()] = pd.NA
    order_status_mismatch = (
        expected_order_status.notna()
        & work["order_status"].notna()
        & work["order_status"].ne(expected_order_status)
    )
    for row in _rows(order_status_mismatch):
        events.append(
            _event(
                run_id, work, row, ReasonCode.BUSINESS_RULE_VIOLATION,
                Severity.WARNING, Action.FLAG, field="order_status",
                before=work.at[row, "order_status"], after=expected_order_status.at[row],
                message="order_status is inconsistent with line rollup; source preserved",
            )
        )

    late_bad_reason = (
        on_time.eq(False)
        & work["delay_reason"].notna()
        & work["delay_reason"].eq("No delay").fillna(False)
    )
    delay_reason_is_not_default = work["delay_reason"].ne("No delay").fillna(False)
    ontime_bad_reason = (
        on_time.eq(True)
        & work["delay_reason"].notna()
        & delay_reason_is_not_default
    )
    for row in sorted(set(_rows(late_bad_reason)) | set(_rows(ontime_bad_reason))):
        events.append(
            _event(
                run_id, work, row, ReasonCode.DELAY_REASON_INCONSISTENT,
                Severity.WARNING, Action.FLAG, field="delay_reason",
                before=work.at[row, "delay_reason"],
                message="delay_reason is inconsistent with on-time result; source preserved",
            )
        )
    timings["safe_correction"] = perf_counter() - started

    started = perf_counter()
    candidate = work.drop(index=sorted(quarantine_reasons), errors="ignore")
    distance_band = pd.cut(
        candidate["distance_km"],
        bins=[-np.inf, 250, 500, 1000, 1500, np.inf],
        labels=False,
    )
    _iqr_events(candidate, run_id, events, "freight_cost", [candidate["vehicle_type"], distance_band])
    _iqr_events(candidate, run_id, events, "downtime_minutes", [candidate["plant_id"]])
    _iqr_events(candidate, run_id, events, "ordered_quantity", [candidate["product_id"]])
    _iqr_events(
        candidate,
        run_id,
        events,
        "transit_time_hours",
        [distance_band, on_time.reindex(candidate.index)],
    )
    already_utilization = {
        event.source_row_number
        for event in events
        if event.rule_code == ReasonCode.OUTLIER_FLAG
        and event.field_name == "vehicle_utilization_pct"
    }
    for row in _rows(candidate["vehicle_utilization_pct"].gt(100)):
        if row not in already_utilization:
            events.append(
                _event(
                    run_id, candidate, row, ReasonCode.OUTLIER_FLAG,
                    Severity.WARNING, Action.FLAG, field="vehicle_utilization_pct",
                    before=candidate.at[row, "vehicle_utilization_pct"],
                    message="Vehicle utilization exceeds 100%; row retained",
                )
            )
    timings["anomaly_detection"] = perf_counter() - started

    started = perf_counter()
    quarantined: list[QuarantineRecord] = []
    for row in sorted(quarantine_reasons):
        code, message = quarantine_reasons[row]
        raw_record = {column: _safe_scalar(raw.at[row, column]) for column in CANONICAL_COLUMNS}
        quarantined.append(
            QuarantineRecord(
                ingestion_run_id=run_id,
                source_row_number=row,
                record_type=RECORD_TYPE,
                business_key=_business_key(work, row),
                raw_record=raw_record,
                reason_code=code,
                reason_message=message,
            )
        )
    accepted = work.drop(index=sorted(quarantine_reasons), errors="ignore").loc[:, CANONICAL_COLUMNS]
    accepted.index.name = "source_row_number"
    timings["quarantine_preparation"] = perf_counter() - started

    started = perf_counter()
    accepted_rows = frozenset(int(row) for row in accepted.index)
    quarantined_rows = frozenset(quarantine_reasons)
    removed_rows = frozenset(removed_duplicates)
    warning_count = sum(event.severity == Severity.WARNING for event in events)
    error_count = sum(event.severity in {Severity.ERROR, Severity.FATAL} for event in events)
    correction_count = sum(event.rule_code == ReasonCode.SAFE_CORRECTION for event in events)
    outlier_count = sum(event.rule_code == ReasonCode.OUTLIER_FLAG for event in events)
    reconciliation = Reconciliation(
        source_rows=len(raw),
        accepted_rows=len(accepted),
        quarantined_rows=len(quarantined),
        removed_duplicate_rows=len(removed_rows),
        accepted_source_rows=accepted_rows,
        quarantined_source_rows=quarantined_rows,
        removed_duplicate_source_rows=removed_rows,
        warning_count=warning_count,
        error_count=error_count,
        correction_count=correction_count,
        outlier_flag_count=outlier_count,
    )
    timings["reconciliation"] = perf_counter() - started
    return QualityOutcome(
        accepted_dataframe=accepted,
        quarantined_records=tuple(quarantined),
        dq_events=tuple(events),
        reconciliation=reconciliation,
        stage_timings_seconds=timings,
    )

