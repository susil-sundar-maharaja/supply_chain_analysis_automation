"""Streaming v2 M4 identities; v1 canonical byte formats remain unchanged."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import sqlite3
import sys
from typing import Iterable, Mapping
from uuid import UUID

import numpy as np
import pandas as pd
import pandera

from supply_chain_analytics.etl.checkpoint import _json, _scalar, settings_digest
from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.etl.schemas import (
    BOOLEAN_COLUMNS, CANONICAL_COLUMNS, DATE_COLUMNS, INTEGER_COLUMNS,
    NUMERIC_COLUMNS, TIMESTAMP_COLUMNS,
)


MAX_CHUNK_ROWS = 5_000
# One source value can appear more than once in canonical event metadata and
# JSON escaping can expand it. This remains a fixed upper bound per v2 record.
MAX_CANONICAL_RECORD_BYTES = 4 * 1024 * 1024
MASK_COLUMNS = INTEGER_COLUMNS | NUMERIC_COLUMNS | BOOLEAN_COLUMNS | DATE_COLUMNS | TIMESTAMP_COLUMNS
# This manifest is deliberately independent of the v1 manifest. Every module whose
# source controls the v2 result or its identity must be listed here.
LOGIC_FILES = (
    "schemas.py", "quality.py", "pipeline.py", "models.py", "checkpoint.py",
    "spool.py", "batch_quality.py", "batch_checkpoint.py", "batch_pipeline.py",
    "repository.py", "../database/tables.py",
)
EVENT_FIELDS = (
    "source_row_number", "record_type", "business_key", "field_name", "rule_code",
    "issue_type", "severity", "action", "before_value", "after_value", "message",
    "quarantine_source_row",
)
QUARANTINE_FIELDS = (
    "source_row_number", "record_type", "business_key", "raw_record", "reason_code",
    "reason_message", "resolution_status",
)


@dataclass(frozen=True)
class BatchCheckpoint:
    accepted_sha256: str
    dq_sha256: str
    transformation_version: str
    settings_sha256: str
    invalid_mask_order: tuple[str, ...]
    dq_event_count: int


def validate_mask_order(order: Iterable[str]) -> tuple[str, ...]:
    if isinstance(order, (str, bytes)):
        raise ValueError("Invalid-mask order must be a sequence")
    sequence = tuple(order)
    if len(sequence) != len(MASK_COLUMNS) or len(set(sequence)) != len(sequence) or set(sequence) != MASK_COLUMNS:
        raise ValueError("Invalid-mask order must contain each typed column exactly once")
    return sequence


def process_mask_order() -> tuple[str, ...]:
    """Capture this process's coercion iteration order before the first chunk."""
    return validate_mask_order((
        *INTEGER_COLUMNS, *NUMERIC_COLUMNS, *BOOLEAN_COLUMNS,
        *DATE_COLUMNS, *TIMESTAMP_COLUMNS,
    ))


def transformation_version_v2(run_id: UUID, mask_order: Iterable[str]) -> str:
    # Legacy identity only; native serialization imports need no PostgreSQL packages.
    import sqlalchemy
    import psycopg

    order = validate_mask_order(mask_order)
    root = Path(__file__).resolve().parent
    logic = hashlib.sha256(b"m4-transform-v2\n")
    for filename in LOGIC_FILES:
        logic.update(filename.encode("ascii") + b"\0")
        logic.update((root / filename).read_bytes().replace(b"\r\n", b"\n"))
    logic.update(_json({
        "pandas": pd.__version__, "numpy": np.__version__,
        "pandera": pandera.__version__, "sqlite": sqlite3.sqlite_version,
        "sqlalchemy": sqlalchemy.__version__, "psycopg": psycopg.__version__,
        "python": tuple(sys.version_info[:3]),
    }))
    order_hash = hashlib.sha256(b"m4-mask-order-v2\n" + _json([str(run_id), order]))
    return f"m4-v2:{logic.hexdigest()}:{order_hash.hexdigest()}"


def stream_accepted_digest(chunks: Iterable[pd.DataFrame]) -> str:
    """Emit exactly the v1 accepted bytes with a bounded, monotonic source stream."""
    digest = hashlib.sha256(b"m4-accepted-v1\n")
    digest.update(_json(CANONICAL_COLUMNS) + b"\n")
    previous = 1
    for frame in chunks:
        if not 0 < len(frame) <= MAX_CHUNK_ROWS:
            raise ValueError("Accepted chunk exceeds the 5,000-row bound")
        if tuple(frame.columns) != CANONICAL_COLUMNS or frame.index.name != "source_row_number":
            raise ValueError("Accepted columns or source-row index differ")
        for source_row, values in frame.iterrows():
            if isinstance(source_row, bool) or not isinstance(source_row, (int, np.integer)) or source_row <= previous:
                raise ValueError("Accepted source rows must be strictly increasing integers")
            previous = int(source_row)
            row: list[object] = [previous]
            for column, value in zip(CANONICAL_COLUMNS, values, strict=True):
                if value is None or value is pd.NA or value is pd.NaT or bool(pd.isna(value)):
                    row.append(None)
                elif column in INTEGER_COLUMNS:
                    row.append(int(value))
                elif column in NUMERIC_COLUMNS:
                    row.append(_scalar(value))
                elif column in BOOLEAN_COLUMNS:
                    row.append(bool(value))
                elif column in DATE_COLUMNS:
                    row.append(pd.Timestamp(value).date().isoformat())
                elif column in TIMESTAMP_COLUMNS:
                    row.append(pd.Timestamp(value).isoformat(timespec="microseconds"))
                else:
                    row.append(str(value))
            digest.update(_bounded_v2_json(row) + b"\n")
    return digest.hexdigest()


def _text_chars(value: object) -> int:
    """Reject a giant supplied value before JSON creates an escaped copy."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, Mapping):
        return sum(_text_chars(key) + _text_chars(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return sum(_text_chars(item) for item in value)
    return 0


def _bounded_v2_json(value: object) -> bytes:
    if _text_chars(value) > MAX_CANONICAL_RECORD_BYTES:
        raise ETLTechnicalError(
            "CHECKPOINT_RECORD_TOO_LARGE", "V2 checkpoint record exceeds the safe serialization limit"
        )
    encoded = _json(value)
    if len(encoded) > MAX_CANONICAL_RECORD_BYTES:
        raise ETLTechnicalError(
            "CHECKPOINT_RECORD_TOO_LARGE", "V2 checkpoint record exceeds the safe serialization limit"
        )
    return encoded


def canonical_record(record: Mapping[str, object], fields: tuple[str, ...]) -> bytes:
    if set(record) != set(fields):
        raise ValueError("Canonical DQ record has missing or foreign fields")
    if _text_chars(record) > MAX_CANONICAL_RECORD_BYTES:
        raise ETLTechnicalError(
            "CHECKPOINT_RECORD_TOO_LARGE", "V2 checkpoint record exceeds the safe serialization limit"
        )
    return _bounded_v2_json({key: _scalar(record[key]) for key in fields})


def event_record(event: object, quarantine_source_row: int | None) -> dict[str, object]:
    return {
        **{key: getattr(event, key) for key in EVENT_FIELDS if key != "quarantine_source_row"},
        "quarantine_source_row": quarantine_source_row,
    }


def quarantine_record(record: object) -> dict[str, object]:
    return {key: getattr(record, key) for key in QUARANTINE_FIELDS}


def hash_ordered_evidence(rows: Iterable[bytes], prefix: bytes) -> str:
    digest = hashlib.sha256(prefix)
    for row in rows:
        digest.update(row + b"\n")
    return digest.hexdigest()


def combine_evidence_hashes(event_hash: str, quarantine_hash: str) -> str:
    return hashlib.sha256(_json([event_hash, quarantine_hash])).hexdigest()


def scratch_evidence_digest(workspace: object) -> str:
    return combine_evidence_hashes(
        hash_ordered_evidence(workspace.iter_checkpoint_bytes("event"), b"m4-events-v1\n"),
        hash_ordered_evidence(workspace.iter_checkpoint_bytes("quarantine"), b"m4-quarantines-v1\n"),
    )


__all__ = (
    "EVENT_FIELDS", "QUARANTINE_FIELDS", "MASK_COLUMNS", "MAX_CHUNK_ROWS",
    "validate_mask_order", "process_mask_order", "transformation_version_v2",
    "stream_accepted_digest", "canonical_record", "event_record",
    "quarantine_record", "scratch_evidence_digest", "settings_digest",
)
