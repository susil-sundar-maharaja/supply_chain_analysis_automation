from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

import pandas as pd
import pytest

from supply_chain_analytics.etl.quality import evaluate_quality
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS, normalize_and_coerce
from supply_chain_analytics.loading.mapper import (
    FRAME_SPECS,
    encode_database_value,
    map_accepted_dataframe,
    mapped_source_columns,
)
from supply_chain_analytics.loading.models import LoadContractError


from pathlib import Path

SAMPLE = "data/sample/manufacturing_supply_chain_100k.csv"


@pytest.fixture
def accepted_frame() -> pd.DataFrame:
    sample_path = Path(SAMPLE)
    if not sample_path.exists():
        fallback = Path("/home/susil/Projects/supply_chain_analysis_automation") / SAMPLE
        if fallback.exists():
            sample_path = fallback
        else:
            from tests.sqlite_fixture_rows import fixture_rows
            raw = pd.DataFrame(list(fixture_rows()[:3])).loc[:, CANONICAL_COLUMNS]
            raw.index = pd.Index(range(2, 5), name="source_row_number")
            run_id = uuid4()
            coerced = normalize_and_coerce(raw)
            return evaluate_quality(
                run_id, raw, coerced.dataframe, coerced.invalid_type_masks
            ).accepted_dataframe

    raw = pd.read_csv(
        sample_path,
        nrows=3,
        dtype="string",
        keep_default_na=False,
        na_filter=False,
    ).loc[:, CANONICAL_COLUMNS]
    raw.index = pd.Index(range(2, 5), name="source_row_number")
    run_id = uuid4()
    coerced = normalize_and_coerce(raw)
    return evaluate_quality(
        run_id, raw, coerced.dataframe, coerced.invalid_type_masks
    ).accepted_dataframe


def test_all_69_columns_are_intentionally_mapped() -> None:
    assert len(CANONICAL_COLUMNS) == 69
    assert mapped_source_columns() == frozenset(CANONICAL_COLUMNS)
    assert len(FRAME_SPECS) == 12


def test_every_destination_frame_and_source_grain(accepted_frame: pd.DataFrame) -> None:
    batch = map_accepted_dataframe(accepted_frame, uuid4())
    assert set(batch.tables) == {spec.table_name for spec in FRAME_SPECS}
    for name in (
        "order_lines",
        "production_records",
        "inventory_fulfillment",
        "shipments",
    ):
        assert len(batch.tables[name].dataframe) == len(accepted_frame)
    assert tuple(batch.tables["products"].dataframe.columns) == (
        "product_id",
        "product_name",
        "product_category",
        "default_unit_weight_kg",
        "first_seen_run_id",
        "last_seen_run_id",
    )


@pytest.mark.parametrize(
    ("key", "field", "replacement", "table"),
    [
        ("customer_id", "customer_type", "OEM", "customers"),
        ("order_id", "order_date", pd.Timestamp("2030-01-01"), "orders"),
        ("product_id", "product_name", "Conflicting Product", "products"),
    ],
)
def test_relational_attribute_conflicts_fail_closed(
    accepted_frame: pd.DataFrame,
    key: str,
    field: str,
    replacement: object,
    table: str,
) -> None:
    frame = accepted_frame.copy()
    frame.loc[frame.index[1], key] = frame.loc[frame.index[0], key]
    frame.loc[frame.index[1], field] = replacement
    with pytest.raises(LoadContractError, match=table) as caught:
        map_accepted_dataframe(frame, uuid4())
    assert caught.value.code == "RELATIONAL_MAPPING_CONFLICT"


def test_identical_source_grain_key_cannot_be_collapsed(
    accepted_frame: pd.DataFrame,
) -> None:
    frame = accepted_frame.copy()
    frame.loc[frame.index[1], :] = frame.loc[frame.index[0], :]
    with pytest.raises(LoadContractError) as caught:
        map_accepted_dataframe(frame, uuid4())
    assert caught.value.code == "SOURCE_GRAIN_COLLAPSE"


def test_database_scalar_encoding_preserves_meaning() -> None:
    assert encode_database_value("order_lines", "unit_price", 12.5) == Decimal("12.50")
    assert encode_database_value("shipments", "pickup_date", pd.Timestamp("2026-01-02")) == date(2026, 1, 2)
    timestamp = encode_database_value(
        "shipments", "pickup_timestamp", pd.Timestamp("2026-01-02 03:04:05")
    )
    assert timestamp == datetime(2026, 1, 2, 3, 4, 5)
    assert timestamp.tzinfo is None
    assert encode_database_value("orders", "order_status", pd.NA) is None
    assert encode_database_value("orders", "order_status", float("nan")) is None


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("1.234", "NUMERIC_SCALE_EXCEEDED"),
        ("10000000000000000.00", "NUMERIC_PRECISION_EXCEEDED"),
    ],
)
def test_decimal_contract_rejects_scale_and_precision(value: str, code: str) -> None:
    with pytest.raises(LoadContractError) as caught:
        encode_database_value("order_lines", "unit_price", value)
    assert caught.value.code == code


def test_timezone_aware_timestamp_is_rejected() -> None:
    with pytest.raises(LoadContractError) as caught:
        encode_database_value(
            "shipments",
            "pickup_timestamp",
            pd.Timestamp("2026-01-02 03:04:05", tz="UTC"),
        )
    assert caught.value.code == "TIMESTAMP_TIMEZONE_FORBIDDEN"


def test_mapping_order_is_deterministic(accepted_frame: pd.DataFrame) -> None:
    reversed_frame = accepted_frame.iloc[::-1]
    batch = map_accepted_dataframe(reversed_frame, uuid4())
    for mapped in batch.tables.values():
        values = mapped.dataframe[mapped.spec.key].tolist()
        assert values == sorted(values)
