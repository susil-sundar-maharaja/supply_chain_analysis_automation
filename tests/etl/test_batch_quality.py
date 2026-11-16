"""O2-B differential contracts; intentionally not part of production routing."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pandas as pd
import pytest

from supply_chain_analytics.etl import batch_quality, spool
from supply_chain_analytics.etl.batch_quality import (
    evaluate_batch_quality, load_batch_quality_result,
)
from supply_chain_analytics.etl.models import (
    Action, BatchStatus, DQEvent, ReasonCode, Severity,
)
from supply_chain_analytics.etl.quality import evaluate_quality
from supply_chain_analytics.etl.schemas import normalize_and_coerce
from supply_chain_analytics.etl.spool import ScratchWorkspace


@pytest.fixture
def private_scratch(monkeypatch: pytest.MonkeyPatch) -> None:
    # Functional fixtures are disposable; the real ACL checks live in test_spool.
    monkeypatch.setattr(spool, "_prepare_root", lambda root: Path(root))
    monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
    monkeypatch.setattr(spool, "_verify_ntfs", lambda path: None)


def _workspace(root: Path, raw: pd.DataFrame, *, chunk_rows: int = 2):
    run_id = uuid4()
    workspace = ScratchWorkspace.create(
        root=root, run_id=run_id, archive_identity="archive/differential.csv",
        archive_sha256="a" * 64, archive_size_bytes=10,
        chunk_rows=chunk_rows,
    )
    for start in range(0, len(raw), chunk_rows):
        chunk = raw.iloc[start:start + chunk_rows]
        workspace.append_chunk(chunk, normalize_and_coerce(chunk))
    workspace.finish()
    return workspace, run_id


def _compare(raw: pd.DataFrame, workspace: ScratchWorkspace, run_id) -> None:
    normalized = normalize_and_coerce(raw)
    legacy = evaluate_quality(run_id, raw, normalized.dataframe, normalized.invalid_type_masks)
    batch = evaluate_batch_quality(run_id, workspace)
    accepted = list(batch.iter_accepted_chunks())
    actual = pd.concat(accepted) if accepted else legacy.accepted_dataframe.iloc[:0]
    pd.testing.assert_frame_equal(actual, legacy.accepted_dataframe)
    expected_events = list(legacy.dq_events)
    raw_exact = sum(event.rule_code is ReasonCode.EXACT_DUPLICATE for event in expected_events)
    assert batch.reconciliation.raw_exact_duplicate_rows == raw_exact
    eligible = len(raw) - raw_exact
    rejected = legacy.reconciliation.quarantined_rows / eligible > 0.10 if eligible else False
    if rejected:
        expected_events.append(DQEvent(
            run_id, None, "batch", None, None, ReasonCode.QUARANTINE_RATIO_EXCEEDED,
            ReasonCode.QUARANTINE_RATIO_EXCEEDED.value, Severity.FATAL,
            Action.REJECT_BATCH,
            message="Quarantine ratio exceeded configured maximum",
        ))
    assert batch.batch_status is (BatchStatus.REJECTED if rejected else BatchStatus.READY_FOR_LOADING)
    assert tuple(batch.iter_events()) == tuple(expected_events)
    assert tuple(batch.iter_quarantines()) == legacy.quarantined_records
    metrics = batch.reconciliation
    expected = legacy.reconciliation
    assert (metrics.source_rows, metrics.accepted_rows, metrics.quarantined_rows,
            metrics.removed_duplicate_rows, metrics.warning_count,
            metrics.error_count, metrics.correction_count, metrics.outlier_flag_count) == (
                expected.source_rows, expected.accepted_rows,
                expected.quarantined_rows, expected.removed_duplicate_rows,
                expected.warning_count, expected.error_count + int(rejected),
                expected.correction_count, expected.outlier_flag_count,
            )
    dispositions = tuple(batch.iter_dispositions())
    assert len(dispositions) == len(raw)
    assert {item.source_row_number for item in dispositions} == set(raw.index)
    assert {item.source_row_number for item in dispositions if item.kind == "ACCEPTED"} == expected.accepted_source_rows
    assert {item.source_row_number for item in dispositions if item.kind == "QUARANTINED"} == expected.quarantined_source_rows
    assert {item.source_row_number for item in dispositions if item.kind.endswith("DUPLICATE")} == expected.removed_duplicate_source_rows
    assert metrics.is_balanced


def test_cross_chunk_duplicates_conflicts_and_first_reason(
    private_scratch, tmp_path: Path, raw_factory,
) -> None:
    raw = raw_factory(8)
    raw.loc[4] = raw.loc[2]  # raw duplicate across a two-row boundary
    raw.loc[5] = raw.loc[3]
    raw.at[5, "customer_name"] = f"  {raw.at[3, 'customer_name']}  "  # typed duplicate
    raw.at[7, "order_line_id"] = raw.at[6, "order_line_id"]
    raw.at[8, "ordered_quantity"] = "0"
    raw.at[8, "vehicle_capacity_kg"] = "bad"
    workspace, run_id = _workspace(tmp_path, raw)
    try:
        _compare(raw, workspace, run_id)
        result = load_batch_quality_result(run_id, workspace)
        first = next(item for item in result.iter_quarantines() if item.source_row_number == 8)
        assert first.reason_code is ReasonCode.INVALID_TYPE
        assert first.raw_record["vehicle_capacity_kg"] == "bad"
    finally:
        workspace.close()


def test_global_master_correction_and_conflict(
    private_scratch, tmp_path: Path, raw_factory,
) -> None:
    raw = raw_factory(7)
    raw.at[2, "customer_name"] = ""
    raw.at[7, "supplier_city"] = "Different City"
    workspace, run_id = _workspace(tmp_path, raw, chunk_rows=3)
    try:
        _compare(raw, workspace, run_id)
    finally:
        workspace.close()


def test_order_rollup_uses_lines_across_chunks_even_when_quarantined(
    private_scratch, tmp_path: Path, raw_factory,
) -> None:
    raw = raw_factory(6)
    raw.at[7, "order_id"] = raw.at[2, "order_id"]
    raw.at[7, "delivered_quantity"] = "0"
    raw.at[7, "product_id"] = ""  # quarantine, but still participates in rollup
    workspace, run_id = _workspace(tmp_path, raw)
    try:
        _compare(raw, workspace, run_id)
    finally:
        workspace.close()


@pytest.mark.parametrize("peer_count", [49, 50, 51, 5_001])
def test_global_iqr_group_size_ties_and_chunk_boundary(
    private_scratch, tmp_path: Path, raw_factory, peer_count: int,
) -> None:
    raw = raw_factory(peer_count)
    for offset, row in enumerate(raw.index):
        raw.at[row, "downtime_minutes"] = str(10 + offset % 7)
    raw.at[raw.index[-1], "downtime_minutes"] = "10000"
    workspace, run_id = _workspace(tmp_path, raw, chunk_rows=5_000)
    try:
        _compare(raw, workspace, run_id)
    finally:
        workspace.close()


def test_null_peer_keys_missing_values_and_raw_quarantine_payload(
    private_scratch, tmp_path: Path, raw_factory,
) -> None:
    raw = raw_factory(51)
    raw.loc[:, "vehicle_type"] = ""
    for offset, row in enumerate(raw.index):
        raw.at[row, "freight_cost"] = str(10 + offset % 7)
    raw.at[raw.index[-1], "freight_cost"] = "10000"
    raw.at[2, "promised_delivery_date"] = ""
    raw.at[3, "order_id"] = ""
    raw.at[3, "ordered_quantity"] = "bad"
    workspace, run_id = _workspace(tmp_path, raw, chunk_rows=10)
    try:
        _compare(raw, workspace, run_id)
        result = load_batch_quality_result(run_id, workspace)
        record = next(item for item in result.iter_quarantines() if item.source_row_number == 3)
        assert record.raw_record["order_id"] == ""
        assert record.raw_record["ordered_quantity"] == "bad"
    finally:
        workspace.close()


@pytest.mark.parametrize(("invalid", "expected"), [
    (1, BatchStatus.READY_FOR_LOADING),
    (2, BatchStatus.REJECTED),
])
def test_quarantine_ratio_strict_boundary(
    private_scratch, tmp_path: Path, raw_factory, invalid: int, expected: BatchStatus,
) -> None:
    raw = raw_factory(10)
    for row in raw.index[:invalid]:
        raw.at[row, "order_id"] = ""
    workspace, run_id = _workspace(tmp_path, raw, chunk_rows=3)
    try:
        _compare(raw, workspace, run_id)
        result = load_batch_quality_result(run_id, workspace)
        assert result.batch_status is expected
    finally:
        workspace.close()


def test_ratio_excludes_raw_exact_but_not_canonical_duplicate(
    private_scratch, tmp_path: Path, raw_factory,
) -> None:
    raw = raw_factory(10)
    raw.loc[3] = raw.loc[2]
    raw.at[3, "customer_name"] = f"  {raw.at[2, 'customer_name']}  "
    raw.at[4, "order_id"] = ""
    workspace, run_id = _workspace(tmp_path, raw, chunk_rows=2)
    try:
        _compare(raw, workspace, run_id)
        result = load_batch_quality_result(run_id, workspace)
        assert result.reconciliation.removed_duplicate_rows == 1
        assert result.reconciliation.raw_exact_duplicate_rows == 0
        assert result.batch_status is BatchStatus.READY_FOR_LOADING
    finally:
        workspace.close()


def test_completed_workspace_reopens_and_incomplete_dq_fails_closed(
    private_scratch, tmp_path: Path, raw_factory, monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = raw_factory(3)
    workspace, run_id = _workspace(tmp_path, raw)
    path = workspace.path
    try:
        first = evaluate_batch_quality(run_id, workspace)
        first_events = tuple(first.iter_events())
    finally:
        workspace.close()
    reopened = ScratchWorkspace.open_existing(
        path, root=tmp_path, run_id=run_id,
        archive_identity="archive/differential.csv",
        archive_sha256="a" * 64, archive_size_bytes=10, chunk_rows=2,
    )
    try:
        assert tuple(load_batch_quality_result(run_id, reopened).iter_events()) == first_events
    finally:
        reopened.close()

    second, second_id = _workspace(tmp_path, raw)
    def interrupt(*args):
        raise RuntimeError("simulated interruption")
    monkeypatch.setattr(batch_quality, "_raw_duplicates", interrupt)
    try:
        with pytest.raises(RuntimeError, match="simulated interruption"):
            evaluate_batch_quality(second_id, second)
        with pytest.raises(ValueError, match="incomplete"):
            load_batch_quality_result(second_id, second)
    finally:
        second.close()


def test_global_query_plans_use_persistent_indexes(
    private_scratch, tmp_path: Path, raw_factory,
) -> None:
    workspace, _ = _workspace(tmp_path, raw_factory(3))
    try:
        with workspace.dq_session() as db:
            statements = (
                "SELECT w.order_line_id, w.source_row_number FROM dq_work AS w "
                "INDEXED BY dq_work_order_line_id JOIN dq_state AS s "
                "ON s.source_row_number = w.source_row_number "
                "WHERE w.order_line_id IS NOT NULL "
                "AND s.disposition NOT IN ('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') "
                "ORDER BY w.order_line_id, w.source_row_number",
                "SELECT w.supplier_id, w.supplier_city FROM dq_work AS w "
                "INDEXED BY dq_work_supplier_id JOIN dq_state AS s "
                "ON s.source_row_number = w.source_row_number "
                "WHERE w.supplier_id IS NOT NULL "
                "AND s.disposition NOT IN ('RAW_DUPLICATE', 'CANONICAL_DUPLICATE') "
                "ORDER BY w.supplier_id, w.source_row_number",
                "SELECT w.order_id FROM dq_work AS w INDEXED BY dq_work_order_id "
                "ORDER BY w.order_id, w.source_row_number",
                "SELECT value FROM dq_peers INDEXED BY dq_peer_order "
                "WHERE rule = 0 AND group_a = 'N' AND group_b = 'N' "
                "ORDER BY value, source_row_number",
                "SELECT payload FROM dq_events INDEXED BY dq_event_order "
                "ORDER BY phase, rule, source_row_number, event_id",
                "SELECT source_row_number FROM dq_peers INDEXED BY dq_peer_order "
                "WHERE rule = 0 AND group_a = 'N' AND group_b = 'N' "
                "AND value > 100 ORDER BY value, source_row_number",
            )
            for statement in statements:
                plan = db.execute("EXPLAIN QUERY PLAN " + statement).fetchall()
                assert not any("USE TEMP B-TREE" in detail.upper() for *_, detail in plan)
    finally:
        workspace.close()


@pytest.mark.parametrize("hash_seed", ["1", "2"])
def test_legacy_event_order_matches_in_each_hash_seed(hash_seed: str) -> None:
    # A fresh interpreter can choose a different frozenset iteration order.
    # Equivalence is required within that interpreter, not between seed runs.
    probe = r'''
from pathlib import Path
import tempfile
from uuid import uuid4
import pandas as pd
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.batch_quality import evaluate_batch_quality
from supply_chain_analytics.etl.models import Action, DQEvent, ReasonCode, Severity
from supply_chain_analytics.etl.quality import evaluate_quality
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS, normalize_and_coerce
from supply_chain_analytics.etl.spool import ScratchWorkspace
spool._prepare_root = lambda root: Path(root)
spool._acl = lambda *args, **kwargs: None
spool._verify_ntfs = lambda path: None
sample_path = Path('data/sample/manufacturing_supply_chain_100k.csv')
if not sample_path.exists():
    fallback = Path('/home/susil/Projects/supply_chain_analysis_automation/data/sample/manufacturing_supply_chain_100k.csv')
    if fallback.exists():
        sample_path = fallback
source = pd.read_csv(sample_path, nrows=1,
                     dtype='string', keep_default_na=False, na_filter=False)
raw = pd.concat([source] * 3, ignore_index=True).loc[:, CANONICAL_COLUMNS]
for index in raw.index:
    number = index + 1
    raw.loc[index, 'order_id'] = f'ORD{number:07d}'
    raw.loc[index, 'order_line_id'] = f'ORD{number:07d}-01'
    raw.loc[index, 'production_order_id'] = f'PROD{number:07d}'
    raw.loc[index, 'shipment_id'] = f'SHP{number:07d}'
raw.index = pd.Index(range(2, 5), name='source_row_number')
raw.at[2, 'ordered_quantity'] = 'bad'
raw.at[3, 'order_date'] = 'bad-date'
run_id = uuid4()
with tempfile.TemporaryDirectory() as temp:
    workspace = ScratchWorkspace.create(root=Path(temp), run_id=run_id,
        archive_identity='archive/hash-seed.csv', archive_sha256='a' * 64,
        archive_size_bytes=10, chunk_rows=2)
    try:
        for start in (0, 2):
            chunk = raw.iloc[start:start + 2]
            workspace.append_chunk(chunk, normalize_and_coerce(chunk))
        workspace.finish()
        normalized = normalize_and_coerce(raw)
        expected = evaluate_quality(run_id, raw, normalized.dataframe,
                                    normalized.invalid_type_masks)
        actual = evaluate_batch_quality(run_id, workspace)
        expected_events = list(expected.dq_events)
        raw_exact = sum(e.rule_code is ReasonCode.EXACT_DUPLICATE for e in expected_events)
        eligible = len(raw) - raw_exact
        if eligible and expected.reconciliation.quarantined_rows / eligible > 0.10:
            expected_events.append(DQEvent(
                run_id, None, 'batch', None, None, ReasonCode.QUARANTINE_RATIO_EXCEEDED,
                ReasonCode.QUARANTINE_RATIO_EXCEEDED.value, Severity.FATAL,
                Action.REJECT_BATCH,
                message='Quarantine ratio exceeded configured maximum'))
        assert tuple(actual.iter_events()) == tuple(expected_events)
        assert tuple(actual.iter_quarantines()) == expected.quarantined_records
    finally:
        workspace.close()
'''
    result = subprocess.run(
        [sys.executable, "-c", probe],
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_selective_work_reader_equivalence_and_bounded_reconstruction(
    private_scratch, tmp_path, raw_factory, monkeypatch,
) -> None:
    """Every materialized page is bounded; unused raw/typed/mask data is not read."""
    import weakref

    raw = raw_factory(273)
    raw.at[2, "freight_cost"] = ""
    raw.at[3, "pickup_timestamp"] = ""
    raw.at[4, "ordered_quantity"] = "bad"
    raw.loc[132] = raw.loc[2]
    workspace, run_id = _workspace(tmp_path, raw, chunk_rows=128)
    try:
        _compare(raw, workspace, run_id)
        expected = [workspace.work_chunk(frame.index) for frame, _ in workspace.iter_chunks()]
        for columns in (tuple(expected[0].columns), ("shipment_id", "ordered_quantity", "pickup_timestamp", "otif_flag")):
            statements = []
            workspace._connection.set_trace_callback(statements.append)
            observed_sizes = []
            references = []
            original_frame = spool.pd.DataFrame
            def bounded_frame(*args, **kwargs):
                frame = original_frame(*args, **kwargs)
                assert len(frame) <= 128
                observed_sizes.append(len(frame))
                return frame
            with monkeypatch.context() as patch:
                patch.setattr(spool.pd, "DataFrame", bounded_frame)
                for ordinal, actual in enumerate(workspace.iter_work_chunks(columns=columns)):
                    assert all(reference() is None for reference in references)
                    pd.testing.assert_frame_equal(actual, expected[ordinal].loc[:, list(columns)])
                    references.append(weakref.ref(actual))
                    del actual
            assert observed_sizes == [128, 128, 17]
            selects = [query for query in statements if query.startswith("SELECT")]
            assert not any("FROM typed_rows" in query or "FROM invalid_types" in query for query in selects)
            assert all(query.startswith("SELECT source_row_number FROM raw_rows") or query.startswith("SELECT 1 FROM raw_rows")
                       for query in selects if "FROM raw_rows" in query)
        workspace._connection.set_trace_callback(None)
        for columns in ((), ("shipment_id", "shipment_id"), ("unknown",)):
            with pytest.raises(ValueError, match="canonical columns"):
                next(workspace.iter_work_chunks(columns=columns))
    finally:
        workspace.close()


def test_work_reader_rechecks_security_on_each_page(
    private_scratch, tmp_path, raw_factory, monkeypatch,
) -> None:
    from supply_chain_analytics.etl.models import ETLTechnicalError
    workspace, run_id = _workspace(tmp_path, raw_factory(5), chunk_rows=2)
    try:
        evaluate_batch_quality(run_id, workspace)
        reader = workspace.iter_work_chunks()
        assert len(next(reader)) == 2
        def fail():
            raise ETLTechnicalError("SCRATCH_IDENTITY_CHANGED", "Test replacement")
        with monkeypatch.context() as patch:
            patch.setattr(workspace, "_verify_files", fail)
            with pytest.raises(ETLTechnicalError, match="Test replacement"):
                next(reader)
    finally:
        workspace.close()


@pytest.mark.parametrize("table", ["dq_work", "raw_rows", "mask_chunks"])
def test_work_reader_fails_closed_on_missing_source_or_layout(
    private_scratch, tmp_path, raw_factory, table,
) -> None:
    from supply_chain_analytics.etl.models import ETLTechnicalError
    workspace, run_id = _workspace(tmp_path, raw_factory(5), chunk_rows=2)
    try:
        evaluate_batch_quality(run_id, workspace)
        workspace._connection.execute("PRAGMA foreign_keys = OFF")
        with workspace.dq_session(write=True) as db:
            if table == "mask_chunks":
                db.execute("DELETE FROM mask_chunks WHERE first_source_row = 2")
            else:
                db.execute(f"DELETE FROM {table} WHERE source_row_number = 2")
        with pytest.raises(ETLTechnicalError) as caught:
            next(workspace.iter_work_chunks())
        assert caught.value.code == "SCRATCH_CORRUPT"
    finally:
        workspace.close()
