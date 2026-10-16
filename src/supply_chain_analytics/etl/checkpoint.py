"""Stable M4 data and operational-evidence identities for restart recovery."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
import pandas as pd
import pandera

from supply_chain_analytics.etl.models import ETLResult
from supply_chain_analytics.etl.schemas import (
    BOOLEAN_COLUMNS, CANONICAL_COLUMNS, DATE_COLUMNS, INTEGER_COLUMNS,
    NUMERIC_COLUMNS, TIMESTAMP_COLUMNS,
)


_LOGIC_FILES = ("schemas.py", "quality.py", "pipeline.py", "models.py", "checkpoint.py")
_EVIDENCE_FIELDS = (
    "source_row_number", "record_type", "business_key", "field_name", "rule_code",
    "issue_type", "severity", "action", "before_value", "after_value", "message",
    "quarantine_source_row",
)
_QUARANTINE_FIELDS = (
    "source_row_number", "record_type", "business_key", "raw_record", "reason_code",
    "reason_message", "resolution_status",
)


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _scalar(value: Any) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (float, Decimal)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Non-finite M4 value cannot be checkpointed")
        number = Decimal(str(value))
        return "0" if number == 0 else format(number.normalize(), "f")
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _scalar(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_scalar(item) for item in value]
    if bool(pd.isna(value)):
        return None
    raise TypeError("Unsupported M4 checkpoint value")


def accepted_digest(frame: pd.DataFrame) -> str:
    """Hash typed values in canonical column and source-row order."""
    if set(frame.columns) != set(CANONICAL_COLUMNS) or len(frame.columns) != len(CANONICAL_COLUMNS):
        raise ValueError("Accepted M4 columns do not match the canonical contract")
    if frame.index.name != "source_row_number" or not frame.index.is_unique:
        raise ValueError("Accepted M4 source-row index is invalid")
    digest = hashlib.sha256(b"m4-accepted-v1\n")
    digest.update(_json(CANONICAL_COLUMNS) + b"\n")
    ordered = frame.loc[:, CANONICAL_COLUMNS].sort_index()
    for source_row, values in ordered.iterrows():
        row: list[Any] = [int(source_row)]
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
        digest.update(_json(row) + b"\n")
    return digest.hexdigest()


def _digest_records(prefix: bytes, records: Iterable[Mapping[str, Any]]) -> str:
    digest = hashlib.sha256(prefix)
    for record in sorted(_json({key: _scalar(value) for key, value in record.items()}) for record in records):
        digest.update(record + b"\n")
    return digest.hexdigest()


def evidence_digest(events: Iterable[Mapping[str, Any]], quarantines: Iterable[Mapping[str, Any]]) -> str:
    event_hash = _digest_records(b"m4-events-v1\n", events)
    quarantine_hash = _digest_records(b"m4-quarantines-v1\n", quarantines)
    return hashlib.sha256(_json([event_hash, quarantine_hash])).hexdigest()


def expected_evidence_digest(result: ETLResult) -> str:
    quarantine_rows = {record.source_row_number for record in result.quarantined_records}
    events = (
        {
            **{key: getattr(event, key) for key in _EVIDENCE_FIELDS if key != "quarantine_source_row"},
            "quarantine_source_row": event.source_row_number if event.source_row_number in quarantine_rows else None,
        }
        for event in result.dq_events
    )
    quarantines = (
        {key: getattr(record, key) for key in _QUARANTINE_FIELDS}
        for record in result.quarantined_records
    )
    return evidence_digest(events, quarantines)


def transformation_version() -> str:
    """Pin logic source and dependency versions; any change requires a new checkpoint."""
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256(b"m4-transform-v1\n")
    for filename in _LOGIC_FILES:
        digest.update(filename.encode("ascii") + b"\0")
        digest.update((root / filename).read_bytes().replace(b"\r\n", b"\n"))
    digest.update(_json({"pandas": pd.__version__, "numpy": np.__version__, "pandera": pandera.__version__}))
    return "m4-v1:" + digest.hexdigest()


def settings_digest(max_quarantine_ratio: float) -> str:
    return hashlib.sha256(_json({"etl_max_quarantine_ratio": _scalar(max_quarantine_ratio)})).hexdigest()
