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
from supply_chain_analytics.etl.spool import iter_raw_csv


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


@pytest.mark.parametrize(
    ("count", "expected_chunks"),
    [(1, 1), (4_999, 1), (5_000, 1), (5_001, 2), (10_001, 3)],
)
def test_chunk_reader_matches_legacy_rows_and_numbering(
    tmp_path: Path, raw_factory, count: int, expected_chunks: int
) -> None:
    path = tmp_path / "rows.csv"
    raw_factory(count).loc[:, list(reversed(CANONICAL_COLUMNS))].to_csv(path, index=False)
    legacy = read_raw_csv(path)
    chunks = list(iter_raw_csv(path))

    assert len(chunks) == expected_chunks
    assert all(0 < len(chunk) <= 5_000 for chunk in chunks)
    assert [int(chunk.index[0]) for chunk in chunks] == [2 + 5_000 * i for i in range(expected_chunks)]
    pd.testing.assert_frame_equal(pd.concat(chunks), legacy)


def test_chunk_coercion_and_masks_match_legacy_across_boundary(
    tmp_path: Path, raw_factory
) -> None:
    rows = raw_factory(5_001)
    rows.at[5_001, "ordered_quantity"] = "bad"
    rows.at[5_002, "order_date"] = "01/02/2026"
    rows.at[5_002, "otif_flag"] = "yes"
    rows.at[5_001, "customer_name"] = "  Example   Company  "
    rows.at[5_002, "delay_reason"] = ""
    path = tmp_path / "mixed.csv"
    rows.to_csv(path, index=False)

    expected = normalize_and_coerce(read_raw_csv(path))
    parts = [normalize_and_coerce(chunk) for chunk in iter_raw_csv(path)]
    pd.testing.assert_frame_equal(pd.concat([part.dataframe for part in parts]), expected.dataframe)
    for column, mask in expected.invalid_type_masks.items():
        pd.testing.assert_series_equal(
            pd.concat([part.invalid_type_masks[column] for part in parts]), mask
        )


def test_chunk_reader_preserves_bom_blank_records_and_quoted_newlines(
    tmp_path: Path, raw_rows: pd.DataFrame
) -> None:
    path = tmp_path / "multiline.csv"
    raw_rows.at[2, "customer_name"] = "First\nSecond"
    text = raw_rows.to_csv(index=False)
    path.write_text("\ufeff" + text.split("\n", 1)[0] + "\n\n" + text.split("\n", 1)[1], encoding="utf-8")
    pd.testing.assert_frame_equal(pd.concat(iter_raw_csv(path, chunksize=2)), read_raw_csv(path))


def test_chunk_reader_rejects_header_only_and_late_malformed_rows(
    tmp_path: Path, raw_factory
) -> None:
    header = tmp_path / "header.csv"
    header.write_text(",".join(CANONICAL_COLUMNS) + "\n", encoding="utf-8")
    with pytest.raises(ETLBatchError) as empty:
        list(iter_raw_csv(header))
    assert empty.value.code == "CSV_ZERO_BUSINESS_ROWS"

    malformed = tmp_path / "late.csv"
    malformed.write_text(raw_factory(5_000).to_csv(index=False) + '"unterminated', encoding="utf-8")
    with pytest.raises(ETLBatchError) as late:
        list(iter_raw_csv(malformed))
    assert late.value.code == "CSV_PARSE_FAILED"


def test_chunk_reader_preserves_header_error_codes(tmp_path: Path, raw_rows: pd.DataFrame) -> None:
    missing = tmp_path / "missing.csv"
    raw_rows.drop(columns=["delay_reason"]).to_csv(missing, index=False)
    with pytest.raises(ETLBatchError) as mismatch:
        list(iter_raw_csv(missing))
    assert mismatch.value.code == "CSV_HEADER_MISMATCH"

    duplicate = tmp_path / "duplicate.csv"
    text = raw_rows.to_csv(index=False)
    header, body = text.split("\n", 1)
    names = header.split(",")
    names[-1] = names[0]
    duplicate.write_text(",".join(names) + "\n" + body, encoding="utf-8")
    with pytest.raises(ETLBatchError) as repeated:
        list(iter_raw_csv(duplicate))
    assert repeated.value.code == "DUPLICATE_HEADERS"


@pytest.mark.parametrize("chunksize", [0, -1, True, 1.5])
def test_chunk_reader_rejects_invalid_size(chunksize: object, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        list(iter_raw_csv(tmp_path / "unused.csv", chunksize=chunksize))  # type: ignore[arg-type]

