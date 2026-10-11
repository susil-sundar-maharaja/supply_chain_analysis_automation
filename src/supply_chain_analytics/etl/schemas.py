"""M4 CSV structure, normalization, coercion, and Pandera contracts."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Mapping

import pandas as pd
import pandera.pandas as pa
from pandera.errors import SchemaErrors

from supply_chain_analytics.etl.models import ETLBatchError


CANONICAL_COLUMNS = (
    "order_id", "order_line_id", "order_date", "customer_id", "customer_name",
    "customer_type", "order_status", "product_id", "product_name",
    "product_category", "ordered_quantity", "unit_price", "order_value",
    "unit_weight_kg", "total_weight_kg", "supplier_id", "supplier_name",
    "supplier_city", "supplier_lead_time_days", "supplier_rating", "plant_id",
    "plant_city", "production_order_id", "planned_production_qty",
    "actual_production_qty", "planned_start_date", "actual_start_date",
    "planned_completion_date", "actual_completion_date", "defective_quantity",
    "downtime_minutes", "warehouse_id", "warehouse_city", "opening_stock",
    "received_quantity", "available_stock", "dispatched_quantity", "closing_stock",
    "reorder_level", "stockout_flag", "shipment_id", "carrier_id", "carrier_name",
    "vehicle_id", "vehicle_type", "vehicle_capacity_kg", "origin", "destination",
    "distance_km", "pickup_date", "promised_delivery_date", "actual_delivery_date",
    "shipped_quantity", "delivered_quantity", "damaged_quantity", "shipment_status",
    "freight_cost", "freight_cost_per_kg", "pickup_timestamp", "delivered_timestamp",
    "transit_time_hours", "turnaround_time_hours", "on_time_flag", "in_full_flag",
    "otif_flag", "vehicle_utilization_pct", "delivery_delay_days", "damage_pct",
    "delay_reason",
)

INTEGER_COLUMNS = frozenset(
    {
        "ordered_quantity", "supplier_lead_time_days", "planned_production_qty",
        "actual_production_qty", "defective_quantity", "downtime_minutes",
        "opening_stock", "received_quantity", "available_stock", "dispatched_quantity",
        "closing_stock", "reorder_level", "shipped_quantity", "delivered_quantity",
        "damaged_quantity", "delivery_delay_days",
    }
)
NUMERIC_COLUMNS = frozenset(
    {
        "unit_price", "order_value", "unit_weight_kg", "total_weight_kg",
        "supplier_rating", "vehicle_capacity_kg", "distance_km", "freight_cost",
        "freight_cost_per_kg", "transit_time_hours", "turnaround_time_hours",
        "vehicle_utilization_pct", "damage_pct",
    }
)
BOOLEAN_COLUMNS = frozenset({"stockout_flag", "on_time_flag", "in_full_flag", "otif_flag"})
DATE_COLUMNS = frozenset(
    {
        "order_date", "planned_start_date", "actual_start_date",
        "planned_completion_date", "actual_completion_date", "pickup_date",
        "promised_delivery_date", "actual_delivery_date",
    }
)
TIMESTAMP_COLUMNS = frozenset({"pickup_timestamp", "delivered_timestamp"})

HUMAN_TEXT_COLUMNS = frozenset(
    {
        "customer_name", "customer_type", "order_status", "product_name",
        "product_category", "supplier_name", "supplier_city", "plant_city",
        "warehouse_city", "carrier_name", "vehicle_type", "origin", "destination",
        "shipment_status", "delay_reason",
    }
)

ID_GRAMMARS: Mapping[str, re.Pattern[str]] = {
    "order_id": re.compile(r"ORD\d{7}", re.IGNORECASE),
    "order_line_id": re.compile(r"ORD\d{7}-\d{2}", re.IGNORECASE),
    "customer_id": re.compile(r"CUS\d{4}", re.IGNORECASE),
    "product_id": re.compile(r"PRD\d{4}", re.IGNORECASE),
    "supplier_id": re.compile(r"SUP\d{3}", re.IGNORECASE),
    "plant_id": re.compile(r"PLT\d{3}", re.IGNORECASE),
    "production_order_id": re.compile(r"PROD\d{7}", re.IGNORECASE),
    "warehouse_id": re.compile(r"WH\d{3}", re.IGNORECASE),
    "shipment_id": re.compile(r"SHP\d{7}", re.IGNORECASE),
    "carrier_id": re.compile(r"CAR\d{3}", re.IGNORECASE),
    "vehicle_id": re.compile(r"VEH\d{4}", re.IGNORECASE),
}

CATEGORY_VALUES = {
    "customer_type": ("Industrial Buyer", "OEM", "Institutional Buyer", "Distributor", "Retail Chain"),
    "order_status": ("Completed", "Completed Late", "Partially Fulfilled"),
    "product_category": (
        "Packaging Materials", "Industrial Components", "Auto Components",
        "Electrical Components", "Chemical Products", "Consumer Goods",
    ),
    "vehicle_type": ("Mini Truck", "Light Commercial Vehicle", "Medium Truck", "Heavy Truck"),
    "shipment_status": ("Delivered", "Delivered Late", "Partially Delivered"),
    "delay_reason": (
        "No delay", "Inventory shortage", "Production delay", "Carrier delay",
        "Weather disruption", "Customer receiving delay", "Traffic / route disruption",
    ),
}


@dataclass(frozen=True)
class CoercionResult:
    dataframe: pd.DataFrame
    invalid_type_masks: Mapping[str, pd.Series]


def validate_csv_header(path: Path) -> tuple[str, ...]:
    """Validate the raw CSV header without invoking pandas inference."""
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = next(reader, None)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise ETLBatchError("CSV_STRUCTURE_INVALID", "CSV header could not be parsed") from exc
    if header is None:
        raise ETLBatchError("CSV_EMPTY", "CSV contains no header")
    if len(header) != len(set(header)):
        raise ETLBatchError("DUPLICATE_HEADERS", "CSV contains duplicate headers")
    missing = sorted(set(CANONICAL_COLUMNS) - set(header))
    unexpected = sorted(set(header) - set(CANONICAL_COLUMNS))
    if missing or unexpected or len(header) != len(CANONICAL_COLUMNS):
        detail = f"missing={missing}; unexpected={unexpected}"
        raise ETLBatchError("CSV_HEADER_MISMATCH", detail)
    return tuple(header)


def read_raw_csv(path: Path) -> pd.DataFrame:
    """Read source values conservatively and attach immutable CSV row identity."""
    validate_csv_header(path)
    try:
        frame = pd.read_csv(
            path,
            dtype="string",
            keep_default_na=False,
            na_filter=False,
            encoding="utf-8-sig",
            on_bad_lines="error",
        )
    except (OSError, UnicodeError, pd.errors.ParserError) as exc:
        raise ETLBatchError("CSV_PARSE_FAILED", "CSV body could not be parsed") from exc
    if frame.empty:
        raise ETLBatchError("CSV_ZERO_BUSINESS_ROWS", "CSV contains no business rows")
    frame = frame.loc[:, CANONICAL_COLUMNS]
    frame.index = pd.Index(range(2, len(frame) + 2), name="source_row_number")
    return frame


def normalize_and_coerce(raw: pd.DataFrame) -> CoercionResult:
    """Normalize strings and explicitly convert all typed business columns."""
    frame = raw.copy(deep=True)
    invalid: dict[str, pd.Series] = {}

    for column in CANONICAL_COLUMNS:
        series = frame[column].astype("string").str.strip()
        if column in HUMAN_TEXT_COLUMNS:
            series = series.str.replace(r"\s+", " ", regex=True)
        series = series.mask(series.eq(""), pd.NA)
        grammar = ID_GRAMMARS.get(column)
        if grammar is not None:
            match = series.fillna("").str.fullmatch(grammar)
            series = series.mask(match, series.str.upper())
        categories = CATEGORY_VALUES.get(column)
        if categories:
            mapping = {value.casefold(): value for value in categories}
            series = series.map(
                lambda value: mapping.get(value.casefold(), value)
                if isinstance(value, str)
                else value,
                na_action="ignore",
            ).astype("string")
        frame[column] = series

    for column in INTEGER_COLUMNS:
        source = frame[column]
        numeric = pd.to_numeric(source, errors="coerce")
        whole = numeric.isna() | numeric.mod(1).eq(0)
        invalid[column] = source.notna() & (numeric.isna() | ~whole)
        frame[column] = numeric.where(whole).astype("Int64")

    for column in NUMERIC_COLUMNS:
        source = frame[column]
        numeric = pd.to_numeric(source, errors="coerce")
        invalid[column] = source.notna() & numeric.isna()
        frame[column] = numeric.astype("Float64")

    bool_map = {"0": False, "1": True, "true": True, "false": False}
    for column in BOOLEAN_COLUMNS:
        source = frame[column]
        lowered = source.str.casefold()
        converted = lowered.map(bool_map)
        invalid[column] = source.notna() & converted.isna()
        frame[column] = converted.astype("boolean")

    for column in DATE_COLUMNS:
        source = frame[column]
        converted = pd.to_datetime(source, format="%Y-%m-%d", errors="coerce")
        invalid[column] = source.notna() & converted.isna()
        frame[column] = converted

    for column in TIMESTAMP_COLUMNS:
        source = frame[column]
        converted = pd.to_datetime(
            source, format="%Y-%m-%d %H:%M:%S", errors="coerce"
        )
        invalid[column] = source.notna() & converted.isna()
        frame[column] = converted

    return CoercionResult(frame, invalid)


def _typed_schema() -> pa.DataFrameSchema:
    columns: dict[str, pa.Column] = {}
    for name in CANONICAL_COLUMNS:
        if name in INTEGER_COLUMNS:
            dtype = "Int64"
        elif name in NUMERIC_COLUMNS:
            dtype = "Float64"
        elif name in BOOLEAN_COLUMNS:
            dtype = "boolean"
        elif name in DATE_COLUMNS or name in TIMESTAMP_COLUMNS:
            dtype = pa.DateTime
        else:
            dtype = "string"
        columns[name] = pa.Column(dtype, nullable=True)
    return pa.DataFrameSchema(columns, strict=True, ordered=True, coerce=False)


TYPED_SCHEMA = _typed_schema()


def validate_typed_dataframe(frame: pd.DataFrame) -> None:
    """Run the strict typed Pandera contract and collect all schema failures."""
    try:
        TYPED_SCHEMA.validate(frame, lazy=True)
    except SchemaErrors as exc:
        failures = exc.failure_cases[["column", "check"]].drop_duplicates()
        detail = failures.astype(str).to_dict(orient="records")
        raise ETLBatchError("TYPED_SCHEMA_INVALID", f"Typed schema failed: {detail}") from exc

