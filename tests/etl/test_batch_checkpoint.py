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
from supply_chain_analytics.database import tables
from supply_chain_analytics.etl.repository import ETLRepository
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


def test_v2_identity_is_run_and_complete_order_bound() -> None:
    order = process_mask_order()
    assert len(order) == 43 == len(MASK_COLUMNS)
    assert set(tables._V2_MASK_COLUMNS) == MASK_COLUMNS
    assert transformation_version().startswith("m4-v1:")
    run = uuid4()
    identity = transformation_version_v2(run, order)
    assert identity.startswith("m4-v2:") and len(identity.split(":")) == 3
    assert transformation_version_v2(run, order) == identity
    assert transformation_version_v2(uuid4(), order) != identity
    swapped = (order[1], order[0], *order[2:])
    assert transformation_version_v2(run, swapped) != identity
    for bad in ((), order[:-1], (*order[:-1], order[0]), (*order[:-1], "foreign")):
        with pytest.raises(ValueError):
            validate_mask_order(bad)


def test_recorded_mask_order_is_stable_across_hash_seeds() -> None:
    run = str(uuid4())
    order = process_mask_order()
    script = (
        "from uuid import UUID; import pandas as pd; "
        "from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS, normalize_and_coerce; "
        "from supply_chain_analytics.etl.batch_checkpoint import transformation_version_v2; "
        "frame=pd.DataFrame([{column:'' for column in CANONICAL_COLUMNS}], dtype='string', "
        "index=pd.Index([2],name='source_row_number')); "
        "masks=normalize_and_coerce(frame).invalid_type_masks; "
        f"recorded={order!r}; replayed={{column:masks[column] for column in recorded}}; "
        "assert tuple(replayed)==recorded; "
        f"print(transformation_version_v2(UUID({run!r}), recorded))"
    )
    observed = []
    for seed in ("1", "97"):
        output = subprocess.check_output(
            [sys.executable, "-c", script], text=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        observed.append(output.strip())
    assert observed == [transformation_version_v2(__import__("uuid").UUID(run), order)] * 2


def test_repository_insert_pages_are_row_and_byte_bounded() -> None:
    rows = ({"message": "x" * 9000, "source_row_number": number} for number in range(260))
    pages = list(ETLRepository._bounded_pages(rows))
    assert sum(map(len, pages)) == 260
    assert all(len(page) <= 128 for page in pages)
    assert all(sum(len(_json(item)) for item in page) <= 1024 * 1024 for page in pages)
    oversized_page = list(ETLRepository._bounded_pages(iter((
        {"message": "x" * (1024 * 1024 + 1)}, {"message": "next"},
    ))))
    assert [len(page) for page in oversized_page] == [1, 1]
    with pytest.raises(ETLTechnicalError) as caught:
        list(ETLRepository._bounded_pages(iter((
            {"message": "x" * (4 * 1024 * 1024 + 1)},
        ))))
    assert caught.value.code == "CHECKPOINT_RECORD_TOO_LARGE"


def test_v1_checkpoint_projection_excludes_v2_column() -> None:
    compiled = str(ETLRepository._v1_checkpoint_query(uuid4()))
    assert "invalid_mask_order" not in compiled
    assert "etl_checkpoints.created_at" in compiled
    assert "etl_checkpoints.accepted_sha256" in compiled


def test_v2_schema_readiness_fails_with_named_error() -> None:
    class MissingSchema:
        def scalar(self, statement):
            assert "invalid_mask_order" in str(statement)
            return False

    with pytest.raises(ETLTechnicalError) as caught:
        ETLRepository._require_batch_schema(MissingSchema())
    assert caught.value.code == "V2_SCHEMA_NOT_READY"
    assert "6b4e0f9d2a31" in caught.value.safe_message


def test_v2_canonical_record_refuses_oversized_payload() -> None:
    record = {field: None for field in EVENT_FIELDS}
    record["message"] = "x" * (4 * 1024 * 1024 + 1)
    with pytest.raises(ETLTechnicalError) as caught:
        canonical_record(record, EVENT_FIELDS)
    assert caught.value.code == "CHECKPOINT_RECORD_TOO_LARGE"
