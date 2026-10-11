"""Vectorized relational mapping and PostgreSQL scalar encoding for M5."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from time import perf_counter
from typing import Mapping
from uuid import UUID

import numpy as np
import pandas as pd

from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.loading.models import LoadContractError


@dataclass(frozen=True)
class FrameSpec:
    table_name: str
    key: str
    source_columns: tuple[str, ...]
    rename: Mapping[str, str]
    source_grain: bool = False
    master: bool = False

    @property
    def destination_columns(self) -> tuple[str, ...]:
        return tuple(self.rename.get(column, column) for column in self.source_columns)


FRAME_SPECS = (
    FrameSpec("customers", "customer_id", ("customer_id", "customer_name", "customer_type"), {}, master=True),
    FrameSpec("products", "product_id", ("product_id", "product_name", "product_category", "unit_weight_kg"), {"unit_weight_kg": "default_unit_weight_kg"}, master=True),
    FrameSpec("suppliers", "supplier_id", ("supplier_id", "supplier_name", "supplier_city", "supplier_lead_time_days", "supplier_rating"), {}, master=True),
    FrameSpec("plants", "plant_id", ("plant_id", "plant_city"), {}, master=True),
    FrameSpec("warehouses", "warehouse_id", ("warehouse_id", "warehouse_city"), {}, master=True),
    FrameSpec("carriers", "carrier_id", ("carrier_id", "carrier_name"), {}, master=True),
    FrameSpec("vehicles", "vehicle_id", ("vehicle_id", "vehicle_type", "vehicle_capacity_kg"), {}, master=True),
    FrameSpec("orders", "order_id", ("order_id", "customer_id", "order_date", "order_status"), {}),
    FrameSpec("order_lines", "order_line_id", ("order_line_id", "order_id", "product_id", "supplier_id", "ordered_quantity", "unit_price", "order_value", "unit_weight_kg", "total_weight_kg"), {}, source_grain=True),
    FrameSpec("production_records", "production_order_id", ("production_order_id", "order_line_id", "plant_id", "planned_production_qty", "actual_production_qty", "planned_start_date", "actual_start_date", "planned_completion_date", "actual_completion_date", "defective_quantity", "downtime_minutes"), {}, source_grain=True),
    FrameSpec("inventory_fulfillment", "order_line_id", ("order_line_id", "warehouse_id", "opening_stock", "received_quantity", "available_stock", "dispatched_quantity", "closing_stock", "reorder_level", "stockout_flag"), {}, source_grain=True),
    FrameSpec("shipments", "shipment_id", ("shipment_id", "order_line_id", "carrier_id", "vehicle_id", "origin", "destination", "distance_km", "pickup_date", "promised_delivery_date", "actual_delivery_date", "shipped_quantity", "delivered_quantity", "damaged_quantity", "shipment_status", "freight_cost", "freight_cost_per_kg", "pickup_timestamp", "delivered_timestamp", "transit_time_hours", "turnaround_time_hours", "on_time_flag", "in_full_flag", "otif_flag", "vehicle_utilization_pct", "delivery_delay_days", "damage_pct", "delay_reason"), {}, source_grain=True),
)

SPEC_BY_TABLE = {spec.table_name: spec for spec in FRAME_SPECS}

NUMERIC_CONTRACTS: Mapping[tuple[str, str], tuple[int, int]] = {
    ("products", "default_unit_weight_kg"): (14, 3),
    ("suppliers", "supplier_rating"): (3, 2),
    ("vehicles", "vehicle_capacity_kg"): (14, 3),
    ("order_lines", "unit_price"): (18, 2),
    ("order_lines", "order_value"): (18, 2),
    ("order_lines", "unit_weight_kg"): (14, 3),
    ("order_lines", "total_weight_kg"): (14, 3),
    ("shipments", "distance_km"): (14, 2),
    ("shipments", "freight_cost"): (18, 2),
    ("shipments", "freight_cost_per_kg"): (18, 4),
    ("shipments", "transit_time_hours"): (14, 2),
    ("shipments", "turnaround_time_hours"): (14, 2),
    ("shipments", "vehicle_utilization_pct"): (7, 3),
    ("shipments", "damage_pct"): (7, 3),
}

DATE_DESTINATIONS = {
    ("orders", "order_date"),
    ("production_records", "planned_start_date"),
    ("production_records", "actual_start_date"),
    ("production_records", "planned_completion_date"),
    ("production_records", "actual_completion_date"),
    ("shipments", "pickup_date"),
    ("shipments", "promised_delivery_date"),
    ("shipments", "actual_delivery_date"),
}

TIMESTAMP_DESTINATIONS = {
    ("shipments", "pickup_timestamp"),
    ("shipments", "delivered_timestamp"),
}


@dataclass(frozen=True)
class MappedTable:
    spec: FrameSpec
    candidate_rows: int
    dataframe: pd.DataFrame


@dataclass(frozen=True)
class MappedBatch:
    ingestion_run_id: UUID
    source_accepted_rows: int
    tables: Mapping[str, MappedTable]
    mapping_seconds: float


def mapped_source_columns() -> frozenset[str]:
    return frozenset(column for spec in FRAME_SPECS for column in spec.source_columns)


def _is_missing(value: object) -> bool:
    if value is None or value is pd.NA or value is pd.NaT:
        return True
    result = pd.isna(value)
    return bool(result) if isinstance(result, (bool, np.bool_)) else False


def _decimal_value(value: object, precision: int, scale: int, label: str) -> Decimal:
    try:
        decimal_value = Decimal(str(value))
        quantum = Decimal(1).scaleb(-scale)
        encoded = decimal_value.quantize(quantum)
    except (InvalidOperation, ValueError) as exc:
        raise LoadContractError("NUMERIC_CONTRACT_INVALID", f"{label} is not a valid NUMERIC value") from exc
    if not decimal_value.is_finite() or encoded != decimal_value:
        raise LoadContractError("NUMERIC_SCALE_EXCEEDED", f"{label} exceeds NUMERIC({precision},{scale}) scale")
    if abs(encoded) >= Decimal(10) ** (precision - scale):
        raise LoadContractError("NUMERIC_PRECISION_EXCEEDED", f"{label} exceeds NUMERIC({precision},{scale}) precision")
    return encoded


def encode_database_value(table_name: str, column_name: str, value: object) -> object:
    """Convert one canonical pandas scalar without changing its business meaning."""
    if _is_missing(value):
        return None
    numeric = NUMERIC_CONTRACTS.get((table_name, column_name))
    if numeric is not None:
        return _decimal_value(value, *numeric, f"{table_name}.{column_name}")
    if (table_name, column_name) in DATE_DESTINATIONS:
        if isinstance(value, pd.Timestamp):
            return value.date()
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        raise LoadContractError("DATE_CONTRACT_INVALID", f"{table_name}.{column_name} is not a date")
    if (table_name, column_name) in TIMESTAMP_DESTINATIONS:
        if isinstance(value, pd.Timestamp):
            value = value.to_pydatetime()
        if not isinstance(value, datetime):
            raise LoadContractError("TIMESTAMP_CONTRACT_INVALID", f"{table_name}.{column_name} is not a timestamp")
        if value.tzinfo is not None:
            raise LoadContractError("TIMESTAMP_TIMEZONE_FORBIDDEN", f"{table_name}.{column_name} must remain timezone-naive")
        return value
    if isinstance(value, np.generic):
        return value.item()
    return value


def _assert_consistent(frame: pd.DataFrame, spec: FrameSpec) -> None:
    attributes = [column for column in spec.destination_columns if column != spec.key]
    if not attributes:
        return
    conflicts = frame.groupby(spec.key, dropna=False, sort=False)[attributes].nunique(dropna=False).gt(1).any(axis=1)
    count = int(conflicts.sum())
    if count:
        raise LoadContractError(
            "RELATIONAL_MAPPING_CONFLICT",
            f"{spec.table_name} contains {count} key(s) with conflicting attribute tuples",
        )


def map_accepted_dataframe(frame: pd.DataFrame, ingestion_run_id: UUID) -> MappedBatch:
    """Map the canonical accepted frame into deterministic table-specific frames."""
    started = perf_counter()
    if tuple(frame.columns) != tuple(CANONICAL_COLUMNS):
        raise LoadContractError("CANONICAL_COLUMNS_INVALID", "M5 requires the exact ordered 69-column canonical frame")
    if frame.index.name != "source_row_number" or not frame.index.is_unique:
        raise LoadContractError("SOURCE_ROW_INDEX_INVALID", "M5 requires a unique source_row_number index")
    if mapped_source_columns() != frozenset(CANONICAL_COLUMNS):
        raise LoadContractError("SOURCE_MAPPING_INCOMPLETE", "M5 source-column mapping is incomplete")

    mapped: dict[str, MappedTable] = {}
    accepted_rows = len(frame)
    for spec in FRAME_SPECS:
        table_frame = frame.loc[:, spec.source_columns].rename(columns=spec.rename).copy()
        _assert_consistent(table_frame, spec)
        table_frame = table_frame.sort_values(spec.key, kind="stable").drop_duplicates(spec.key, keep="first")
        if spec.source_grain and len(table_frame) != accepted_rows:
            raise LoadContractError(
                "SOURCE_GRAIN_COLLAPSE",
                f"{spec.table_name} unique key count does not equal M4 accepted rows",
            )
        for column in table_frame.columns:
            table_frame[column] = pd.Series(
                [
                    encode_database_value(spec.table_name, column, value)
                    for value in table_frame[column]
                ],
                index=table_frame.index,
                dtype="object",
            )
        if spec.master:
            table_frame["first_seen_run_id"] = ingestion_run_id
            table_frame["last_seen_run_id"] = ingestion_run_id
        else:
            table_frame["ingestion_run_id"] = ingestion_run_id
        table_frame = table_frame.reset_index(drop=True)
        mapped[spec.table_name] = MappedTable(spec, accepted_rows, table_frame)

    return MappedBatch(
        ingestion_run_id=ingestion_run_id,
        source_accepted_rows=accepted_rows,
        tables=mapped,
        mapping_seconds=perf_counter() - started,
    )
