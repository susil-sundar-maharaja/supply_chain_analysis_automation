from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from supply_chain_analytics.etl.models import ETLBatchError
from supply_chain_analytics.etl.schemas import (
    CANONICAL_COLUMNS,
    normalize_and_coerce,
    read_raw_csv,
    validate_typed_dataframe,
)


def test_exact_69_columns_and_reordered_input_are_accepted(
    tmp_path: Path, raw_rows: pd.DataFrame
) -> None:
    assert len(CANONICAL_COLUMNS) == 69
    path = tmp_path / "reordered.csv"
    raw_rows.loc[:, list(reversed(CANONICAL_COLUMNS))].to_csv(path, index=False)

    result = read_raw_csv(path)

    assert tuple(result.columns) == CANONICAL_COLUMNS
    assert result.index.tolist() == [2, 3, 4]


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        (lambda frame: frame.drop(columns=["delay_reason"]), "CSV_HEADER_MISMATCH"),
        (lambda frame: frame.assign(unexpected="x"), "CSV_HEADER_MISMATCH"),
    ],
)
def test_missing_or_extra_header_rejects_batch(
    tmp_path: Path, raw_rows: pd.DataFrame, mutation: object, code: str
) -> None:
    path = tmp_path / "bad.csv"
    mutation(raw_rows).to_csv(path, index=False)  # type: ignore[operator]
    with pytest.raises(ETLBatchError) as caught:
        read_raw_csv(path)
    assert caught.value.code == code


def test_duplicate_header_is_rejected(tmp_path: Path, raw_rows: pd.DataFrame) -> None:
    path = tmp_path / "duplicate-header.csv"
    text = raw_rows.to_csv(index=False)
    header, body = text.split("\n", 1)
    names = header.split(",")
    names[-1] = names[0]
    path.write_text(",".join(names) + "\n" + body, encoding="utf-8")
    with pytest.raises(ETLBatchError) as caught:
        read_raw_csv(path)
    assert caught.value.code == "DUPLICATE_HEADERS"


def test_malformed_csv_is_rejected(tmp_path: Path, raw_rows: pd.DataFrame) -> None:
    path = tmp_path / "malformed.csv"
    path.write_text(",".join(CANONICAL_COLUMNS) + '\n"unterminated', encoding="utf-8")
    with pytest.raises(ETLBatchError):
        read_raw_csv(path)


def test_explicit_coercion_preserves_invalid_masks_and_normalizes(
    raw_rows: pd.DataFrame,
) -> None:
    raw_rows.loc[2, "ordered_quantity"] = "bad"
    raw_rows.loc[3, "order_date"] = "01/02/2026"
    raw_rows.loc[4, "pickup_timestamp"] = "bad-time"
    raw_rows.loc[2, "otif_flag"] = "yes"
    raw_rows.loc[3, "customer_name"] = "  Example   Company  "
    raw_rows.loc[4, "carrier_name"] = "   "

    result = normalize_and_coerce(raw_rows)

    assert result.invalid_type_masks["ordered_quantity"].at[2]
    assert result.invalid_type_masks["order_date"].at[3]
    assert result.invalid_type_masks["pickup_timestamp"].at[4]
    assert result.invalid_type_masks["otif_flag"].at[2]
    assert result.dataframe.at[3, "customer_name"] == "Example Company"
    assert pd.isna(result.dataframe.at[4, "carrier_name"])
    validate_typed_dataframe(result.dataframe)

