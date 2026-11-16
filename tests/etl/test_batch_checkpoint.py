from __future__ import annotations

import os
import subprocess
import sys
from uuid import uuid4

import pandas as pd
import pytest

from supply_chain_analytics.etl.batch_checkpoint import (
    EVENT_FIELDS, MASK_COLUMNS, QUARANTINE_FIELDS, canonical_record,
    combine_evidence_hashes, hash_ordered_evidence, process_mask_order,
    stream_accepted_digest, transformation_version_v2, validate_mask_order,
)
from supply_chain_analytics.etl.checkpoint import _json, _scalar, accepted_digest, evidence_digest, transformation_version
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS, normalize_and_coerce
from supply_chain_analytics.etl.models import ETLTechnicalError


def test_streamed_accepted_bytes_match_v1_across_chunks(raw_factory) -> None:
    raw = raw_factory(7)
    typed = normalize_and_coerce(raw).dataframe
    assert stream_accepted_digest([typed.iloc[:3], typed.iloc[3:]]) == accepted_digest(typed)
    assert stream_accepted_digest([]) == accepted_digest(
        pd.DataFrame(columns=CANONICAL_COLUMNS).rename_axis("source_row_number")
    )
    with pytest.raises(ValueError, match="strictly increasing"):
        stream_accepted_digest([typed.iloc[3:], typed.iloc[:3]])
    with pytest.raises(ValueError, match="5,000"):
        stream_accepted_digest([pd.concat([typed] * 715, ignore_index=False)])


def test_canonical_dq_bytes_and_duplicate_hash_match_v1() -> None:
    event = {field: None for field in EVENT_FIELDS}
    event.update(source_row_number=2, record_type="line", rule_code="INVALID_TYPE", issue_type="INVALID_TYPE",
                 severity="ERROR", action="QUARANTINE", before_value={"x": 2.0}, message="é")
    quarantine = {field: None for field in QUARANTINE_FIELDS}
    quarantine.update(source_row_number=2, record_type="line", raw_record={"field": "é"},
                      reason_code="INVALID_TYPE", resolution_status="UNRESOLVED")
    e = canonical_record(event, EVENT_FIELDS)
    q = canonical_record(quarantine, QUARANTINE_FIELDS)
    assert e == _json({key: _scalar(value) for key, value in event.items()})
    assert q == _json({key: _scalar(value) for key, value in quarantine.items()})
    event_hash = hash_ordered_evidence([e, e], b"m4-events-v1\n")
    quarantine_hash = hash_ordered_evidence([q], b"m4-quarantines-v1\n")
    assert combine_evidence_hashes(event_hash, quarantine_hash) == evidence_digest(
        [event, event], [quarantine]
    )


def test_v2_canonical_record_refuses_oversized_payload() -> None:
    record = {field: None for field in EVENT_FIELDS}
    record["message"] = "x" * (4 * 1024 * 1024 + 1)
    with pytest.raises(ETLTechnicalError) as caught:
        canonical_record(record, EVENT_FIELDS)
    assert caught.value.code == "CHECKPOINT_RECORD_TOO_LARGE"
