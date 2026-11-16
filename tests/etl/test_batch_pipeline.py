from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest

from supply_chain_analytics.etl.batch_pipeline import BatchETLPipeline
from supply_chain_analytics.etl.models import ETLRecoveryError, ETLTechnicalError
from supply_chain_analytics.etl.models import ETLBatchError
from supply_chain_analytics.etl.contracts import ETLInput
from supply_chain_analytics.etl import batch_pipeline, spool


class _MemoryBatchRepository:
    from supply_chain_analytics.etl.native_identity import transformation_version_native
    transformation_identity = staticmethod(transformation_version_native)

    def __init__(self, etl_input: ETLInput) -> None:
        self.source = etl_input
        self.persisted = None
        self.status = etl_input.status

    def load_input(self, run_id):
        assert run_id == self.source.ingestion_run_id
        return replace(self.source, status=self.status)

    def set_status(self, run_id, status, **kwargs):
        assert run_id == self.source.ingestion_run_id
        self.status = status

    def begin_batch_validation(self, run_id):
        assert run_id == self.source.ingestion_run_id
        if self.status == "RECEIVED":
            self.status = "VALIDATING"
        return self.status

    def persist_batch_result(self, result):
        self.persisted = result
        self.status = "TRANSFORMING" if result.batch_status.value == "READY_FOR_LOADING" else "REJECTED"

    def load_batch_checkpoint(self, run_id):
        if self.persisted is None:
            return self.load_input(run_id), None, {"status": self.status}
        checkpoint = self.persisted.checkpoint
        return self.load_input(run_id), {
            "accepted_sha256": checkpoint.accepted_sha256,
            "dq_sha256": checkpoint.dq_sha256,
            "transformation_version": checkpoint.transformation_version,
            "settings_sha256": checkpoint.settings_sha256,
            "invalid_mask_order": list(checkpoint.invalid_mask_order),
            "batch_status": self.persisted.batch_status.value,
        }, {"status": self.status}

    def verify_batch_recovery(self, result):
        assert self.persisted is not None
        assert result.checkpoint == self.persisted.checkpoint
        assert result.reconciliation == self.persisted.reconciliation


def _case(tmp_path, monkeypatch, raw_factory, etl_settings, *, rows=2, **pipeline_options):
    monkeypatch.setattr(spool, "_prepare_root", lambda root: (Path(root).mkdir(exist_ok=True), Path(root))[1])
    monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
    monkeypatch.setattr(spool, "_verify_ntfs", lambda path: None)
    archive = etl_settings.archive_folder
    archive.mkdir(exist_ok=True)
    path = archive / "batch.csv"
    raw_factory(rows).to_csv(path, index=False)
    data = path.read_bytes()
    run_id = uuid4()
    source = ETLInput(
        run_id, uuid4(), "RECEIVED", "archive/batch.csv",
        hashlib.sha256(data).hexdigest(), len(data),
    )
    repository = _MemoryBatchRepository(source)
    settings = etl_settings.model_copy(update={"etl_scratch_folder": tmp_path / "scratch"})
    return BatchETLPipeline(settings, repository, **pipeline_options), repository, path


def _refresh_archive_identity(repository, archive: Path) -> None:
    payload = archive.read_bytes()
    repository.source = replace(
        repository.source,
        checksum_sha256=hashlib.sha256(payload).hexdigest(),
        file_size_bytes=len(payload),
    )


def test_v2_internal_rows_and_record_limit_are_independently_bounded(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, _ = _case(
        tmp_path, monkeypatch, raw_factory, etl_settings,
        internal_chunk_rows=2, max_record_bytes=64 * 1024,
    )
    assert pipeline.read_chunk_rows == 2
    assert pipeline.max_record_bytes == 64 * 1024
    with pytest.raises(ValueError, match="record limit"):
        BatchETLPipeline(pipeline.settings, repository, max_record_bytes=64 * 1024 + 1)
    with pytest.raises(ValueError, match="internal chunk"):
        BatchETLPipeline(pipeline.settings, repository, internal_chunk_rows=129)


def test_oversized_record_in_later_chunk_leaves_no_checkpoint_or_scratch(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, archive = _case(
        tmp_path, monkeypatch, raw_factory, etl_settings,
        rows=5, internal_chunk_rows=2,
    )
    raw = raw_factory(5)
    raw.at[6, "delay_reason"] = "x" * (64 * 1024)
    raw.to_csv(archive, index=False)
    _refresh_archive_identity(repository, archive)
    with pytest.raises(ETLTechnicalError) as caught:
        pipeline.prepare(repository.source.ingestion_run_id)
    assert caught.value.code == "CSV_RECORD_TOO_LARGE"
    assert repository.status == "RECEIVED"
    assert repository.persisted is None
    assert not (tmp_path / "scratch").exists()


def test_supported_multiline_unicode_record_preserves_raw_and_replay(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, archive = _case(
        tmp_path, monkeypatch, raw_factory, etl_settings,
        rows=3, internal_chunk_rows=2,
    )
    raw = raw_factory(3)
    raw.at[2, "delay_reason"] = 'Delay,\n"café"'
    raw.to_csv(archive, index=False)
    _refresh_archive_identity(repository, archive)
    first = pipeline.prepare(repository.source.ingestion_run_id)
    try:
        chunk, _ = next(first.workspace.iter_chunks())
        assert chunk.at[2, "delay_reason"] == raw.at[2, "delay_reason"]
        replay = pipeline.reconstruct(repository.source.ingestion_run_id)
        try:
            assert replay.checkpoint == first.checkpoint
            assert replay.reconciliation == first.reconciliation
        finally:
            replay.close()
    finally:
        first.close()


def test_prepare_and_reconstruct_rebuilds_missing_scratch(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, _ = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    first = pipeline.prepare(repository.source.ingestion_run_id)
    checkpoint = first.checkpoint
    try:
        assert checkpoint.invalid_mask_order == first.workspace.mask_order()
        assert checkpoint.transformation_version.startswith("m4-v2:")
        assert all(len(chunk) <= 5_000 for chunk in first.iter_accepted_chunks())
        first.workspace.discard_owned()
        rebuilt = pipeline.reconstruct(repository.source.ingestion_run_id)
        try:
            assert rebuilt.checkpoint == checkpoint
            assert rebuilt.workspace.path != first.workspace.path
        finally:
            rebuilt.close()
    finally:
        if not first.workspace._closed:
            first.close()


def test_reconstruction_rejects_archive_tampering(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, archive = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    result = pipeline.prepare(repository.source.ingestion_run_id)
    try:
        archive.write_bytes(archive.read_bytes() + b"\n")
        with pytest.raises(ETLRecoveryError, match="archive|Archive"):
            pipeline.reconstruct(repository.source.ingestion_run_id)
    finally:
        result.close()


def test_reconstruction_ignores_corrupt_abandoned_scratch(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, _ = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    first = pipeline.prepare(repository.source.ingestion_run_id)
    old_path = first.workspace.path
    first.close()
    with sqlite3.connect(old_path) as db:
        db.execute("UPDATE workspace_meta SET archive_sha256 = ?", ("0" * 64,))
    rebuilt = pipeline.reconstruct(repository.source.ingestion_run_id)
    try:
        assert rebuilt.workspace.path != old_path
        assert rebuilt.checkpoint == first.checkpoint
    finally:
        rebuilt.close()


def test_invalid_persisted_mask_metadata_fails_closed(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, _ = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    result = pipeline.prepare(repository.source.ingestion_run_id)
    original = repository.load_batch_checkpoint
    try:
        def invalid(run_id):
            source, checkpoint, run = original(run_id)
            checkpoint["invalid_mask_order"] = None
            return source, checkpoint, run
        monkeypatch.setattr(repository, "load_batch_checkpoint", invalid)
        with pytest.raises(ETLRecoveryError, match="mask order"):
            pipeline.reconstruct(repository.source.ingestion_run_id)
    finally:
        result.close()


def test_structural_rejection_preserves_zero_row_v1_evidence(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, archive = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    archive.write_text("wrong,header\n1,2\n", encoding="utf-8")
    payload = archive.read_bytes()
    repository.source = replace(
        repository.source,
        checksum_sha256=hashlib.sha256(payload).hexdigest(),
        file_size_bytes=len(payload),
    )
    result = pipeline.prepare(repository.source.ingestion_run_id)
    try:
        assert result.reconciliation.source_rows == 0
        assert result.reconciliation.error_count == 1
        assert result.checkpoint.dq_event_count == 1
        assert len(list(result.iter_events())) == 1
        assert list(result.iter_accepted_chunks()) == []
        replay = pipeline.reconstruct(repository.source.ingestion_run_id)
        try:
            assert replay.checkpoint == result.checkpoint
        finally:
            replay.close()
    finally:
        result.close()


def test_partial_csv_parse_failure_discards_prior_source_rows(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, _ = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    def interrupted(*args, **kwargs):
        yield raw_factory(1)
        raise ETLBatchError("CSV_PARSE_FAILED", "CSV body could not be parsed")
    monkeypatch.setattr(batch_pipeline, "iter_raw_csv", interrupted)
    result = pipeline.prepare(repository.source.ingestion_run_id)
    try:
        assert result.reconciliation.source_rows == 0
        assert result.checkpoint.dq_event_count == 1
    finally:
        result.close()


@pytest.mark.parametrize("stage", ["evaluate_batch_quality", "stream_accepted_digest"])
def test_interrupted_dq_or_hash_rebuilds_from_archive(
    tmp_path, monkeypatch, raw_factory, etl_settings, stage,
) -> None:
    pipeline, repository, _ = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    original = getattr(batch_pipeline, stage)
    def interrupted(*args, **kwargs):
        raise RuntimeError("simulated interruption")
    monkeypatch.setattr(batch_pipeline, stage, interrupted)
    with pytest.raises(RuntimeError, match="interruption"):
        pipeline.prepare(repository.source.ingestion_run_id)
    monkeypatch.setattr(batch_pipeline, stage, original)
    result = pipeline.prepare(repository.source.ingestion_run_id)
    result.close()


def test_s6_o1_identity_changes_and_old_checkpoint_is_rejected_before_rebuild(
    tmp_path, monkeypatch, raw_factory, etl_settings,
) -> None:
    pipeline, repository, _ = _case(tmp_path, monkeypatch, raw_factory, etl_settings)
    run = repository.source.ingestion_run_id
    handoff = pipeline.prepare(run)
    try:
        # A different logic hash; run/order hash stays intact.
        old_logic = "48af27af5d98df911b31dbb7e5187cb788448b6f25406a673c3c89b3371cfb86"
        current = pipeline.transformation_identity(run, handoff.checkpoint.invalid_mask_order)
        assert handoff.checkpoint.transformation_version == current
        assert current.split(":")[1] != old_logic
        old_identity = ":".join(("m4-v2", old_logic, current.split(":")[2]))
        repository.persisted = replace(handoff, checkpoint=replace(
            handoff.checkpoint, transformation_version=old_identity,
        ))
        def forbidden(*args, **kwargs):
            pytest.fail("Incompatible checkpoint must fail before archive rebuild")
        monkeypatch.setattr(pipeline, "_build", forbidden)
        with pytest.raises(ETLRecoveryError) as caught:
            pipeline.reconstruct(run)
        assert caught.value.code == "TRANSFORMATION_CHANGED"
        assert repository.persisted.checkpoint.transformation_version == old_identity
    finally:
        handoff.close()
