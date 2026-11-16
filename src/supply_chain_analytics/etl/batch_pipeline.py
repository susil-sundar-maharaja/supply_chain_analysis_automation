"""Inactive, bounded O3-A checkpoint preparation and archive reconstruction."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from uuid import UUID

import pandas as pd

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.batch_checkpoint import (
    BatchCheckpoint, EVENT_FIELDS, QUARANTINE_FIELDS, canonical_record,
    event_record, process_mask_order, quarantine_record, scratch_evidence_digest,
    settings_digest, stream_accepted_digest, transformation_version_v2,
    validate_mask_order,
)
from supply_chain_analytics.etl.batch_quality import (
    BatchQualityResult, BatchReconciliation, evaluate_batch_quality,
)
from supply_chain_analytics.etl.models import (
    BatchStatus, DQEvent, ETLBatchError, ETLRecoveryError, QuarantineRecord,
    ReasonCode,
)
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.contracts import ETLInput, BatchETLRepositoryProtocol
from supply_chain_analytics.etl.schemas import CoercionResult, normalize_and_coerce, validate_typed_dataframe
from supply_chain_analytics.etl.spool import (
    MAX_V2_RECORD_BYTES, ScratchWorkspace, iter_raw_csv,
    validate_v2_csv_record_bytes,
)


MAX_V2_INTERNAL_ROWS = 128


@dataclass(frozen=True)
class BatchHandoff:
    ingestion_run_id: UUID
    etl_input: ETLInput
    workspace: ScratchWorkspace
    reconciliation: BatchReconciliation
    batch_status: BatchStatus
    checkpoint: BatchCheckpoint
    quality: BatchQualityResult | None
    structural_event: DQEvent | None = None

    def iter_accepted_chunks(self) -> Iterator[pd.DataFrame]:
        if self.quality is not None:
            yield from self.quality.iter_accepted_chunks()

    def iter_events(self) -> Iterator[DQEvent]:
        if self.quality is not None:
            yield from self.quality.iter_events()
        elif self.structural_event is not None:
            yield self.structural_event

    def iter_event_evidence(self) -> Iterator[tuple[DQEvent, int | None]]:
        if self.quality is not None:
            yield from self.quality.iter_event_evidence()
        elif self.structural_event is not None:
            yield self.structural_event, None

    def iter_quarantines(self) -> Iterator[QuarantineRecord]:
        if self.quality is not None:
            yield from self.quality.iter_quarantines()

    def close(self) -> None:
        self.workspace.close()


class BatchETLPipeline:
    """Explicit O3-A API; neither M9 nor the legacy pipeline calls it."""

    def __init__(
        self, settings: Settings, repository: BatchETLRepositoryProtocol, *,
        max_record_bytes: int = MAX_V2_RECORD_BYTES,
        internal_chunk_rows: int = MAX_V2_INTERNAL_ROWS,
    ) -> None:
        self.settings = settings
        self.repository = repository
        # SQLite supplies its native policy. Retained PostgreSQL and test adapters
        # without this optional hook keep the explicit legacy v2 implementation.
        self.transformation_identity = getattr(repository, "transformation_identity", transformation_version_v2)
        if not 0 < settings.etl_source_chunk_rows <= 5_000:
            raise ValueError("O3-A source chunk size must be at most 5,000")
        if (
            isinstance(max_record_bytes, bool)
            or not isinstance(max_record_bytes, int)
            or not 0 < max_record_bytes <= MAX_V2_RECORD_BYTES
        ):
            raise ValueError("O3-A record limit must be between 1 and 65536 bytes")
        if (
            isinstance(internal_chunk_rows, bool)
            or not isinstance(internal_chunk_rows, int)
            or not 0 < internal_chunk_rows <= MAX_V2_INTERNAL_ROWS
        ):
            raise ValueError("O3-A internal chunk rows must be between 1 and 128")
        self.max_record_bytes = max_record_bytes
        self.read_chunk_rows = min(settings.etl_source_chunk_rows, internal_chunk_rows)

    def prepare(self, ingestion_run_id: UUID) -> BatchHandoff:
        etl_input = self.repository.load_input(ingestion_run_id)
        if etl_input.status in {"TRANSFORMING", "REJECTED"}:
            # A previous commit may have succeeded without an acknowledgement.
            return self.reconstruct(ingestion_run_id)
        if etl_input.status not in {"RECEIVED", "VALIDATING"}:
            raise ETLBatchError("INGESTION_RUN_NOT_RECEIVED", "M4 requires RECEIVED status")
        _, existing, current_run = self.repository.load_batch_checkpoint(ingestion_run_id)
        if existing is not None:
            if current_run["status"] in {"TRANSFORMING", "REJECTED"}:
                return self.reconstruct(ingestion_run_id)
            raise ETLRecoveryError("CHECKPOINT_CONFLICT", "A checkpoint exists in a nonterminal run state")
        legacy = ETLPipeline(self.settings, self.repository)
        archive = legacy._resolve_archive_path(etl_input.archived_path)
        legacy._verify_archive(archive, etl_input)
        validate_v2_csv_record_bytes(archive, max_record_bytes=self.max_record_bytes)
        if etl_input.status == "RECEIVED":
            current = self.repository.begin_batch_validation(ingestion_run_id)
            if current in {"TRANSFORMING", "REJECTED"}:
                return self.reconstruct(ingestion_run_id)
            if current != "VALIDATING":
                raise ETLRecoveryError("RUN_STATE_INVALID", "M4 run changed during validation claim")
        handoff = self._build(etl_input, archive, process_mask_order())
        legacy._verify_archive(archive, etl_input)
        self.repository.persist_batch_result(handoff)
        return handoff

    def reconstruct(self, ingestion_run_id: UUID) -> BatchHandoff:
        etl_input, stored, run = self.repository.load_batch_checkpoint(ingestion_run_id)
        if stored is None or not str(stored["transformation_version"]).startswith("m4-v2:"):
            raise ETLRecoveryError("CHECKPOINT_MISSING", "A v2 M4 checkpoint is required")
        valid_state = (
            (run["status"] == "TRANSFORMING" and stored["batch_status"] == BatchStatus.READY_FOR_LOADING.value)
            or (run["status"] == "REJECTED" and stored["batch_status"] == BatchStatus.REJECTED.value)
        )
        if not valid_state:
            raise ETLRecoveryError("RECOVERY_STATE_INVALID", "M4 run is not ready for loading")
        try:
            order = validate_mask_order(stored["invalid_mask_order"])
        except (TypeError, ValueError) as exc:
            raise ETLRecoveryError("MASK_ORDER_INVALID", "Persisted invalid-mask order is invalid") from exc
        expected_version = self.transformation_identity(ingestion_run_id, order)
        stored_parts = str(stored["transformation_version"]).split(":")
        expected_parts = expected_version.split(":")
        if len(stored_parts) != 3 or stored_parts[:2] != expected_parts[:2]:
            raise ETLRecoveryError("TRANSFORMATION_CHANGED", "M4 v2 logic identity changed")
        if stored_parts[2] != expected_parts[2]:
            raise ETLRecoveryError("MASK_ORDER_CHANGED", "M4 v2 run mask-order identity changed")
        if stored["settings_sha256"] != settings_digest(self.settings.etl_max_quarantine_ratio):
            raise ETLRecoveryError("SETTINGS_CHANGED", "M4 settings identity changed")
        legacy = ETLPipeline(self.settings, self.repository)
        archive = legacy._resolve_archive_path(etl_input.archived_path)
        legacy._verify_archive(archive, etl_input)
        validate_v2_csv_record_bytes(archive, max_record_bytes=self.max_record_bytes)
        try:
            replay = self._build(etl_input, archive, order)
            self.repository.verify_batch_recovery(replay)
            legacy._verify_archive(archive, etl_input)
            return replay
        except Exception as exc:
            if "replay" in locals():
                replay.close()
            if isinstance(exc, ETLRecoveryError):
                raise
            raise ETLRecoveryError("RECONSTRUCTION_FAILED", "M4 v2 replay could not be verified") from exc

    def _new_workspace(self, etl_input: ETLInput, order: tuple[str, ...]) -> ScratchWorkspace:
        workspace = ScratchWorkspace.create(
            root=self.settings.etl_scratch_folder,
            run_id=etl_input.ingestion_run_id,
            archive_identity=etl_input.archived_path,
            archive_sha256=etl_input.checksum_sha256,
            archive_size_bytes=etl_input.file_size_bytes,
            chunk_rows=self.read_chunk_rows,
        )
        workspace.set_mask_order(order)
        return workspace

    def _build(self, etl_input: ETLInput, archive: Path, order: tuple[str, ...]) -> BatchHandoff:
        run_id = etl_input.ingestion_run_id
        workspace = self._new_workspace(etl_input, order)
        quality: BatchQualityResult | None = None
        structural_event: DQEvent | None = None
        try:
            try:
                for raw in iter_raw_csv(archive, chunksize=self.read_chunk_rows):
                    normalized = normalize_and_coerce(raw)
                    if set(normalized.invalid_type_masks) != set(order):
                        raise ETLRecoveryError("MASK_ORDER_INVALID", "Coercion mask membership changed")
                    normalized = CoercionResult(
                        normalized.dataframe,
                        {column: normalized.invalid_type_masks[column] for column in order},
                    )
                    validate_typed_dataframe(normalized.dataframe)
                    workspace.append_chunk(raw, normalized)
                workspace.finish()
                quality = evaluate_batch_quality(
                    run_id, workspace, max_quarantine_ratio=self.settings.etl_max_quarantine_ratio,
                )
                reconciliation = quality.reconciliation
                status = quality.batch_status
            except ETLBatchError as error:
                # Legacy structural failure has zero source rows and one fatal event,
                # even if parsing failed after earlier chunks were read.
                workspace.discard_owned()
                workspace = self._new_workspace(etl_input, order)
                workspace.finish(allow_empty=True)
                structural_event = ETLPipeline._batch_event(
                    run_id, ReasonCode.BATCH_SCHEMA_REJECTED,
                    f"{error.code}: {error.safe_message}",
                )
                reconciliation = BatchReconciliation(0, 0, 0, 0, 0, 0, 1, 0, 0)
                status = BatchStatus.REJECTED
            handoff = BatchHandoff(
                run_id, etl_input, workspace, reconciliation, status,
                BatchCheckpoint("", "", "", "", order, 0), quality, structural_event,
            )
            accepted = stream_accepted_digest(handoff.iter_accepted_chunks())
            quarantine_count = workspace.stage_checkpoint_bytes(
                "quarantine", (
                    canonical_record(quarantine_record(record), QUARANTINE_FIELDS)
                    for record in handoff.iter_quarantines()
                ),
            )
            event_count = workspace.stage_checkpoint_bytes(
                "event", (
                    canonical_record(event_record(event, source), EVENT_FIELDS)
                    for event, source in handoff.iter_event_evidence()
                ),
            )
            if quarantine_count != reconciliation.quarantined_rows:
                raise ETLRecoveryError("RECONCILIATION_MISMATCH", "Quarantine evidence count differs")
            checkpoint = BatchCheckpoint(
                accepted,
                scratch_evidence_digest(workspace),
                self.transformation_identity(run_id, order),
                settings_digest(self.settings.etl_max_quarantine_ratio),
                order,
                event_count,
            )
            return BatchHandoff(
                run_id, etl_input, workspace, reconciliation, status, checkpoint, quality, structural_event,
            )
        except Exception:
            workspace.close()
            raise
