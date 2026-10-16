from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path

import pandas as pd
import pytest

from supply_chain_analytics.etl import pipeline as pipeline_module
from supply_chain_analytics.etl.checkpoint import accepted_digest, expected_evidence_digest, settings_digest, transformation_version
from supply_chain_analytics.etl.models import ETLRecoveryError
from supply_chain_analytics.etl.pipeline import ETLPipeline
from tests.etl.test_pipeline import write_archive


def _ready(etl_settings, raw_factory, fake_repository):
    identity = write_archive(etl_settings, raw_factory(3))
    repository = fake_repository(identity)
    path = etl_settings.archive_folder / "2026" / "10" / "input.csv"
    repository.etl_input = replace(
        repository.etl_input,
        checksum_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        file_size_bytes=path.stat().st_size,
    )
    pipeline = ETLPipeline(etl_settings, repository)
    result = pipeline.run(repository.etl_input.ingestion_run_id)
    assert result.checkpoint is not None
    return pipeline, repository, result, path


def _evidence(repository):
    result = repository.persisted
    metrics = result.reconciliation
    checkpoint = result.checkpoint
    stored = {
        "accepted_sha256": checkpoint.accepted_sha256,
        "dq_sha256": checkpoint.dq_sha256,
        "transformation_version": checkpoint.transformation_version,
        "settings_sha256": checkpoint.settings_sha256,
        "batch_status": result.batch_status.value,
        "source_row_count": metrics.source_rows,
        "accepted_row_count": metrics.accepted_rows,
        "quarantined_row_count": metrics.quarantined_rows,
        "duplicate_row_count": metrics.removed_duplicate_rows,
        "dq_event_count": len(result.dq_events),
    }
    run = {**{key: stored[key] for key in ("source_row_count", "accepted_row_count", "quarantined_row_count", "duplicate_row_count")},
           "status": "TRANSFORMING", "warning_count": metrics.warning_count, "error_count": metrics.error_count}
    return (repository.etl_input, stored, run, expected_evidence_digest(result), len(result.dq_events), len(result.quarantined_records))


def test_accepted_fingerprint_is_order_and_representation_stable(etl_settings, raw_factory, fake_repository):
    _, _, result, _ = _ready(etl_settings, raw_factory, fake_repository)
    frame = result.accepted_dataframe
    shuffled = frame.iloc[::-1].loc[:, list(reversed(frame.columns))]
    assert accepted_digest(shuffled) == accepted_digest(frame)
    converted = frame.copy()
    converted["ordered_quantity"] = converted["ordered_quantity"].astype(float)
    assert accepted_digest(converted) == accepted_digest(frame)
    changed = frame.copy()
    changed.iloc[0, changed.columns.get_loc("customer_name")] = "Different customer"
    assert accepted_digest(changed) != accepted_digest(frame)


def test_transformation_version_ignores_checkout_line_endings(monkeypatch):
    expected = transformation_version()
    original_read_bytes = Path.read_bytes

    def windows_checkout_bytes(path):
        data = original_read_bytes(path)
        return data.replace(b"\n", b"\r\n") if path.name in {
            "schemas.py", "quality.py", "pipeline.py", "models.py", "checkpoint.py"
        } else data

    monkeypatch.setattr(Path, "read_bytes", windows_checkout_bytes)
    assert transformation_version() == expected


def test_reconstruction_returns_same_handoff_without_persisting(etl_settings, raw_factory, fake_repository):
    pipeline, repository, original, _ = _ready(etl_settings, raw_factory, fake_repository)
    repository.load_recovery_evidence = lambda run_id: _evidence(repository)
    before_statuses = list(repository.statuses)
    recovered = pipeline.reconstruct(original.ingestion_run_id)
    pd.testing.assert_frame_equal(recovered.accepted_dataframe, original.accepted_dataframe)
    assert recovered.checkpoint == original.checkpoint
    assert repository.persisted is original
    assert repository.statuses == before_statuses


@pytest.mark.parametrize("change,code", [
    ("legacy", "CHECKPOINT_MISSING"),
    ("settings", "SETTINGS_CHANGED"),
    ("version", "TRANSFORMATION_CHANGED"),
    ("dq", "DQ_EVIDENCE_MISMATCH"),
    ("counts", "RUN_COUNTS_MISMATCH"),
])
def test_reconstruction_rejects_changed_identity_or_evidence(etl_settings, raw_factory, fake_repository, monkeypatch, change, code):
    pipeline, repository, original, _ = _ready(etl_settings, raw_factory, fake_repository)
    evidence = list(_evidence(repository))
    if change == "legacy":
        evidence[1] = None
    elif change == "settings":
        evidence[1] = {**evidence[1], "settings_sha256": settings_digest(0.5)}
    elif change == "version":
        evidence[1] = {**evidence[1], "transformation_version": transformation_version() + "-changed"}
    elif change == "dq":
        evidence[3] = "0" * 64
    else:
        evidence[2] = {**evidence[2], "accepted_row_count": 999}
    repository.load_recovery_evidence = lambda run_id: tuple(evidence)
    with pytest.raises(ETLRecoveryError) as caught:
        pipeline.reconstruct(original.ingestion_run_id)
    assert caught.value.code == code


def test_reconstruction_rejects_archive_corruption(etl_settings, raw_factory, fake_repository):
    pipeline, repository, original, path = _ready(etl_settings, raw_factory, fake_repository)
    repository.load_recovery_evidence = lambda run_id: _evidence(repository)
    path.write_bytes(path.read_bytes() + b"corruption")
    with pytest.raises(ETLRecoveryError) as caught:
        pipeline.reconstruct(original.ingestion_run_id)
    assert caught.value.code == "ARCHIVE_INTEGRITY_MISMATCH"


def test_reconstruction_detects_changed_accepted_rows(etl_settings, raw_factory, fake_repository, monkeypatch):
    pipeline, repository, original, _ = _ready(etl_settings, raw_factory, fake_repository)
    repository.load_recovery_evidence = lambda run_id: _evidence(repository)
    real_quality = pipeline_module.evaluate_quality
    def changed_quality(*args):
        outcome = real_quality(*args)
        changed = outcome.accepted_dataframe.copy()
        changed.iloc[0, changed.columns.get_loc("customer_name")] = "Changed"
        return replace(outcome, accepted_dataframe=changed)
    monkeypatch.setattr(pipeline_module, "evaluate_quality", changed_quality)
    with pytest.raises(ETLRecoveryError) as caught:
        pipeline.reconstruct(original.ingestion_run_id)
    assert caught.value.code == "ACCEPTED_DATA_MISMATCH"
