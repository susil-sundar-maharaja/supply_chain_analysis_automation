"""Isolated, bounded CSV-to-SQLite proof-of-concept loader.

The immutable archive and protected DQ scratch are separate from the S2-A
business database. This module is not called by the PostgreSQL worker.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import UUID

import pandas as pd

from supply_chain_analytics.etl.batch_checkpoint import (
    BatchCheckpoint, EVENT_FIELDS, QUARANTINE_FIELDS, canonical_record,
    event_record, process_mask_order, quarantine_record, scratch_evidence_digest,
    settings_digest, stream_accepted_digest,
    validate_mask_order,
)
from supply_chain_analytics.etl.batch_quality import (
    BatchReconciliation, evaluate_batch_quality,
)
from supply_chain_analytics.etl.models import BatchStatus, ETLBatchError
from supply_chain_analytics.etl.native_identity import transformation_version_native
from supply_chain_analytics.etl.schemas import (
    BOOLEAN_COLUMNS, CANONICAL_COLUMNS, CoercionResult,
    normalize_and_coerce, validate_typed_dataframe,
)
from supply_chain_analytics.etl.spool import (
    MAX_V2_RECORD_BYTES, ScratchWorkspace, iter_raw_csv,
    validate_v2_csv_record_bytes,
)
from supply_chain_analytics.loading.mapper import (
    DATE_DESTINATIONS, FRAME_SPECS, NUMERIC_CONTRACTS,
    TIMESTAMP_DESTINATIONS, encode_database_value, mapped_source_columns,
)
from supply_chain_analytics.loading.models import LoadConflictError, LoadContractError
from supply_chain_analytics.loading.contracts import DATABASE_SPECS, FK_REQUIREMENTS
from supply_chain_analytics.sqlite_poc_schema import (
    connect_prototype, encode_bool, encode_date, encode_id,
    encode_scaled_decimal, encode_timestamp, encode_uuid,
)


MAX_SOURCE_ROWS = 5_000
_ARCHIVE_READ_BYTES = 1024 * 1024


@dataclass(frozen=True)
class PrototypeSource:
    """M3-style immutable archive identity supplied by the caller."""

    archive_identity: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class PrototypeTableResult:
    table_name: str
    candidate_rows: int
    unique_rows: int
    inserted: int
    updated: int
    existing: int


@dataclass(frozen=True)
class PrototypeLoadResult:
    ingestion_run_id: UUID
    checkpoint: BatchCheckpoint
    reconciliation: BatchReconciliation
    tables: tuple[PrototypeTableResult, ...]
    replay: bool


def _one(db: sqlite3.Connection, statement: str, parameters: tuple = ()) -> int:
    return int(db.execute(statement, parameters).fetchone()[0])


def _sql_columns(columns: tuple[str, ...], alias: str = "") -> str:
    return ", ".join(f"{alias}{column}" for column in columns)


def _encoded_cell(table: str, column: str, value: object) -> object:
    if isinstance(value, pd.Timestamp):
        if (table, column) in TIMESTAMP_DESTINATIONS and value.nanosecond:
            raise ValueError(f"{table}.{column} exceeds microsecond timestamp precision")
        if (table, column) in DATE_DESTINATIONS and value != value.normalize():
            raise ValueError(f"{table}.{column} contains a time component")
    value = encode_database_value(table, column, value)
    if value is None:
        return None
    if (table, column) in NUMERIC_CONTRACTS:
        return encode_scaled_decimal(table, column, value)
    if (table, column) in DATE_DESTINATIONS:
        return encode_date(value)
    if (table, column) in TIMESTAMP_DESTINATIONS:
        return encode_timestamp(value)
    if column in BOOLEAN_COLUMNS:
        return encode_bool(value)
    if column.endswith("_id"):
        return encode_id(value)
    return value


def _source_row_values(frame: pd.DataFrame, table: str, run_id: str):
    spec = next(spec for spec in FRAME_SPECS if spec.table_name == table)
    positions = tuple(CANONICAL_COLUMNS.index(column) for column in spec.source_columns)
    destinations = spec.destination_columns
    lineage = (run_id, run_id) if spec.master else (run_id,)
    for source_row, values in zip(frame.index, frame.itertuples(index=False, name=None), strict=True):
        converted = tuple(
            _encoded_cell(table, destination, values[position])
            for destination, position in zip(destinations, positions, strict=True)
        )
        if converted[destinations.index(spec.key)] is None:
            raise LoadContractError("MAPPING_KEY_MISSING", f"{table} has a missing business key")
        yield (int(source_row), *converted, *lineage)


def _create_stage(db: sqlite3.Connection) -> None:
    for spec in DATABASE_SPECS:
        # Names and columns come only from the checked-in M5 specifications.
        columns = ", ".join(f"{column} BLOB" for column in spec.columns)
        db.execute(f"CREATE TEMP TABLE stage_{spec.name} (source_row_number INTEGER NOT NULL, {columns})")
        db.execute(
            f"CREATE TEMP TABLE unique_{spec.name} "
            f"(source_row_number INTEGER NOT NULL, {columns}, PRIMARY KEY ({spec.key}))"
        )
        db.execute(f"CREATE INDEX stage_{spec.name}_key ON stage_{spec.name} ({spec.key})")


def _stage_chunks(db: sqlite3.Connection, chunks, run_id: str) -> int:
    accepted = 0
    for frame in chunks:
        if not 0 < len(frame) <= MAX_SOURCE_ROWS:
            raise LoadContractError("CHUNK_BOUND_EXCEEDED", "Accepted chunk exceeds 5,000 rows")
        if tuple(frame.columns) != CANONICAL_COLUMNS or frame.index.name != "source_row_number":
            raise LoadContractError("CANONICAL_COLUMNS_INVALID", "Accepted chunk columns or source index changed")
        accepted += len(frame)
        for spec in DATABASE_SPECS:
            columns = ("source_row_number", *spec.columns)
            placeholders = ", ".join("?" for _ in columns)
            db.executemany(
                f"INSERT INTO stage_{spec.name} ({_sql_columns(columns)}) VALUES ({placeholders})",
                _source_row_values(frame, spec.name, run_id),
            )
    return accepted


def _deduplicate_and_validate(db: sqlite3.Connection, accepted: int) -> dict[str, int]:
    uniques: dict[str, int] = {}
    for spec in DATABASE_SPECS:
        columns = ("source_row_number", *spec.columns)
        names = _sql_columns(columns)
        db.execute(
            f"INSERT OR IGNORE INTO unique_{spec.name} ({names}) "
            f"SELECT {names} FROM stage_{spec.name} ORDER BY source_row_number"
        )
        staged = _one(db, f"SELECT COUNT(*) FROM stage_{spec.name}")
        unique = _one(db, f"SELECT COUNT(*) FROM unique_{spec.name}")
        if staged != accepted or (next(
            frame.source_grain for frame in FRAME_SPECS if frame.table_name == spec.name
        ) and unique != accepted):
            raise LoadContractError("SOURCE_GRAIN_COLLAPSE", f"{spec.name} source-grain count differs")
        mismatch = " OR ".join(
            f"s.{column} IS NOT u.{column}" for column in spec.business_columns
        )
        if mismatch and db.execute(
            f"SELECT 1 FROM stage_{spec.name} AS s JOIN unique_{spec.name} AS u "
            f"ON s.{spec.key} = u.{spec.key} WHERE {mismatch} LIMIT 1"
        ).fetchone():
            raise LoadConflictError("RELATIONAL_MAPPING_CONFLICT", f"{spec.name} has conflicting source keys")
        uniques[spec.name] = unique

    for child, column, parent, parent_column in FK_REQUIREMENTS:
        missing = db.execute(
            f"SELECT 1 FROM unique_{child} AS c "
            f"LEFT JOIN unique_{parent} AS s ON s.{parent_column} = c.{column} "
            f"LEFT JOIN {parent} AS p ON p.{parent_column} = c.{column} "
            f"WHERE s.{parent_column} IS NULL AND p.{parent_column} IS NULL LIMIT 1"
        ).fetchone()
        if missing:
            raise LoadContractError("FOREIGN_KEY_REFERENCE_MISSING", f"{child}.{column} has no parent")
    return uniques


def _classify(db: sqlite3.Connection, spec) -> tuple[int, int, int]:
    if spec.master:
        conflict = " OR ".join(
            f"(t.{column} IS NOT NULL AND s.{column} IS NOT NULL "
            f"AND t.{column} IS NOT s.{column})" for column in spec.business_columns
        ) or "0"
        enrichment = " OR ".join(
            f"(t.{column} IS NULL AND s.{column} IS NOT NULL)"
            for column in spec.business_columns
        ) or "0"
    else:
        conflict = " OR ".join(
            f"t.{column} IS NOT s.{column}" for column in spec.business_columns
        ) or "0"
        enrichment = "0"
    row = db.execute(
        f"SELECT COALESCE(SUM(t.{spec.key} IS NULL), 0), "
        f"COALESCE(SUM(t.{spec.key} IS NOT NULL AND NOT ({conflict}) AND ({enrichment})), 0), "
        f"COALESCE(SUM(t.{spec.key} IS NOT NULL AND NOT ({conflict}) AND NOT ({enrichment})), 0), "
        f"COALESCE(SUM(t.{spec.key} IS NOT NULL AND ({conflict})), 0) "
        f"FROM unique_{spec.name} AS s LEFT JOIN {spec.name} AS t ON t.{spec.key} = s.{spec.key}"
    ).fetchone()
    inserted, updated, existing, conflicts = map(int, row)
    if conflicts:
        raise LoadConflictError("DATABASE_RECORD_CONFLICT", f"{spec.name} has {conflicts} immutable conflict(s)")
    return inserted, updated, existing


def _merge(db: sqlite3.Connection, spec) -> None:
    columns = _sql_columns(spec.columns)
    values = _sql_columns(spec.columns, "s.")
    if spec.master:
        updates = ", ".join(
            f"{column} = COALESCE({spec.name}.{column}, excluded.{column})"
            for column in spec.business_columns
        )
        updates += ", last_seen_run_id = excluded.last_seen_run_id"
        clause = f"DO UPDATE SET {updates}"
    else:
        clause = "DO NOTHING"
    db.execute(
        f"INSERT INTO {spec.name} ({columns}) SELECT {values} "
        f"FROM unique_{spec.name} AS s WHERE 1 "
        f"ON CONFLICT ({spec.key}) {clause}"
    )


def _reconcile(db: sqlite3.Connection, spec, result: PrototypeTableResult, before: int) -> None:
    if result.inserted + result.updated + result.existing != result.unique_rows:
        raise LoadContractError("LOAD_RECONCILIATION_FAILED", f"{spec.name} classification differs")
    if _one(db, f"SELECT COUNT(*) FROM {spec.name}") != before + result.inserted:
        raise LoadContractError("LOAD_RECONCILIATION_FAILED", f"{spec.name} persisted count differs")
    if spec.master:
        compatible = " AND ".join(
            f"(s.{column} IS NULL OR t.{column} IS s.{column})"
            for column in spec.business_columns
        ) or "1"
    else:
        compatible = " AND ".join(
            f"t.{column} IS s.{column}" for column in spec.business_columns
        ) or "1"
    matched = _one(
        db, f"SELECT COUNT(*) FROM unique_{spec.name} AS s "
        f"JOIN {spec.name} AS t ON t.{spec.key} = s.{spec.key} WHERE {compatible}",
    )
    if matched != result.unique_rows:
        raise LoadContractError("LOAD_RECONCILIATION_FAILED", f"{spec.name} candidate rows differ")


def _drop_stage(db: sqlite3.Connection) -> None:
    for spec in DATABASE_SPECS:
        db.execute(f"DROP TABLE unique_{spec.name}")
        db.execute(f"DROP TABLE stage_{spec.name}")


class SQLitePOCLoader:
    """One-run atomic loader; only immutable archive metadata enters from M3."""

    def __init__(
        self, database_path: Path, archive_root: Path, scratch_root: Path, *,
        source_chunk_rows: int = MAX_SOURCE_ROWS,
        max_quarantine_ratio: float = 0.10,
        max_record_bytes: int = MAX_V2_RECORD_BYTES,
    ) -> None:
        if type(source_chunk_rows) is not int or not 0 < source_chunk_rows <= MAX_SOURCE_ROWS:
            raise ValueError("source_chunk_rows must be between 1 and 5,000")
        if not 0 <= max_quarantine_ratio <= 1:
            raise ValueError("max_quarantine_ratio must be between zero and one")
        if type(max_record_bytes) is not int or not 0 < max_record_bytes <= MAX_V2_RECORD_BYTES:
            raise ValueError("max_record_bytes must be between 1 and 65,536")
        if (
            tuple(frame.table_name for frame in FRAME_SPECS)
            != tuple(spec.name for spec in DATABASE_SPECS)
            or mapped_source_columns() != frozenset(CANONICAL_COLUMNS)
        ):
            raise LoadContractError("SOURCE_MAPPING_INCOMPLETE", "M5 table or source mapping changed")
        for frame, spec in zip(FRAME_SPECS, DATABASE_SPECS, strict=True):
            lineage = ("first_seen_run_id", "last_seen_run_id") if spec.master else ("ingestion_run_id",)
            if (*frame.destination_columns, *lineage) != spec.columns:
                raise LoadContractError("STAGING_COLUMNS_INVALID", f"{spec.name} mapping columns changed")
        self.database_path = Path(database_path)
        self.archive_root = Path(archive_root).resolve(strict=True)
        self.scratch_root = Path(scratch_root)
        self.source_chunk_rows = source_chunk_rows
        self.max_quarantine_ratio = max_quarantine_ratio
        self.max_record_bytes = max_record_bytes

    def _archive(self, source: PrototypeSource) -> Path:
        identity = Path(source.archive_identity)
        if identity.is_absolute() or not source.archive_identity.strip():
            raise ValueError("archive identity must be a nonblank relative path")
        archive = (self.archive_root / identity).resolve(strict=True)
        if not archive.is_relative_to(self.archive_root) or not archive.is_file():
            raise ValueError("archive must be a file within the archive root")
        return archive

    @staticmethod
    def _verify_archive(path: Path, source: PrototypeSource) -> None:
        if type(source.size_bytes) is not int or source.size_bytes < 0:
            raise ValueError("archive size is invalid")
        if len(source.sha256) != 64 or any(c not in "0123456789abcdef" for c in source.sha256):
            raise ValueError("archive SHA-256 is invalid")
        digest = hashlib.sha256()
        total = 0
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(_ARCHIVE_READ_BYTES), b""):
                total += len(chunk)
                digest.update(chunk)
        if total != source.size_bytes or digest.hexdigest() != source.sha256:
            raise ValueError("archive identity differs from the immutable source")

    def _quality(self, run_id: UUID, archive: Path, source: PrototypeSource,
                 order: tuple[str, ...]):
        workspace = ScratchWorkspace.create(
            root=self.scratch_root, run_id=run_id,
            archive_identity=source.archive_identity,
            archive_sha256=source.sha256,
            archive_size_bytes=source.size_bytes,
            chunk_rows=self.source_chunk_rows,
        )
        try:
            workspace.set_mask_order(order)
            for raw in iter_raw_csv(archive, chunksize=self.source_chunk_rows):
                normalized = normalize_and_coerce(raw)
                if set(normalized.invalid_type_masks) != set(order):
                    raise ValueError("invalid-type mask membership changed")
                normalized = CoercionResult(
                    normalized.dataframe,
                    {column: normalized.invalid_type_masks[column] for column in order},
                )
                validate_typed_dataframe(normalized.dataframe)
                workspace.append_chunk(raw, normalized)
            workspace.finish()
            quality = evaluate_batch_quality(
                run_id, workspace, max_quarantine_ratio=self.max_quarantine_ratio,
            )
            reconciliation = quality.reconciliation
            if not reconciliation.is_balanced or quality.batch_status is not BatchStatus.READY_FOR_LOADING:
                raise ETLBatchError("BATCH_REJECTED", "global data quality rejected the archive")
            accepted_hash = stream_accepted_digest(quality.iter_accepted_chunks())
            quarantines = workspace.stage_checkpoint_bytes(
                "quarantine", (
                    canonical_record(quarantine_record(record), QUARANTINE_FIELDS)
                    for record in quality.iter_quarantines()
                ),
            )
            events = workspace.stage_checkpoint_bytes(
                "event", (
                    canonical_record(event_record(event, row), EVENT_FIELDS)
                    for event, row in quality.iter_event_evidence()
                ),
            )
            if quarantines != reconciliation.quarantined_rows:
                raise ValueError("quarantine evidence count differs")
            checkpoint = BatchCheckpoint(
                accepted_hash, scratch_evidence_digest(workspace),
                transformation_version_native(run_id, order),
                settings_digest(self.max_quarantine_ratio), order, events,
            )
            return workspace, quality, checkpoint
        except Exception:
            workspace.discard_owned()
            raise

    @staticmethod
    def _metadata(source: PrototypeSource, run_id: str, checkpoint: BatchCheckpoint,
                  reconciliation: BatchReconciliation) -> tuple:
        return (
            run_id, source.archive_identity, source.size_bytes, source.sha256,
            checkpoint.transformation_version, checkpoint.settings_sha256,
            checkpoint.accepted_sha256, checkpoint.dq_sha256,
            json.dumps(checkpoint.invalid_mask_order, separators=(",", ":")),
            reconciliation.source_rows, reconciliation.accepted_rows,
            reconciliation.quarantined_rows, reconciliation.removed_duplicate_rows,
            checkpoint.dq_event_count,
        )

    def load(
        self, run_id: UUID, source: PrototypeSource, *,
        expected_checkpoint: BatchCheckpoint | None = None,
    ) -> PrototypeLoadResult:
        """Verify, stage, globally validate and merge in one SQLite transaction."""
        encoded_run = encode_uuid(run_id)
        archive = self._archive(source)
        self._verify_archive(archive, source)
        validate_v2_csv_record_bytes(archive, max_record_bytes=self.max_record_bytes)
        lookup = connect_prototype(self.database_path)
        try:
            saved_order = lookup.execute(
                "SELECT invalid_mask_order_json FROM prototype_runs WHERE ingestion_run_id = ?",
                (encoded_run,),
            ).fetchone()
        finally:
            lookup.close()
        order = (validate_mask_order(json.loads(saved_order[0]))
                 if saved_order is not None else process_mask_order())
        workspace, quality, checkpoint = self._quality(run_id, archive, source, order)
        try:
            if expected_checkpoint is not None and checkpoint != expected_checkpoint:
                raise ValueError("accepted or DQ checkpoint identity differs")
            self._verify_archive(archive, source)
            metadata = self._metadata(source, encoded_run, checkpoint, quality.reconciliation)
            db = connect_prototype(self.database_path)
            try:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT * FROM prototype_runs WHERE ingestion_run_id = ?", (encoded_run,),
                ).fetchone()
                if existing is not None and tuple(existing) != metadata:
                    raise ValueError("prototype run identity or checkpoint changed")
                _create_stage(db)
                staged = _stage_chunks(db, quality.iter_accepted_chunks(), encoded_run)
                if staged != quality.reconciliation.accepted_rows:
                    raise LoadContractError("LOAD_RECONCILIATION_FAILED", "accepted source count differs")
                uniques = _deduplicate_and_validate(db, staged)
                classifications = {spec.name: _classify(db, spec) for spec in DATABASE_SPECS}
                if existing is None:
                    db.execute(
                        "INSERT INTO prototype_runs VALUES (" + ", ".join("?" for _ in metadata) + ")",
                        metadata,
                    )
                before = {spec.name: _one(db, f"SELECT COUNT(*) FROM {spec.name}") for spec in DATABASE_SPECS}
                results = tuple(
                    PrototypeTableResult(spec.name, staged, uniques[spec.name], *classifications[spec.name])
                    for spec in DATABASE_SPECS
                )
                if existing is not None and any(result.inserted or result.updated for result in results):
                    raise LoadContractError(
                        "REPLAY_RECORD_MISSING", "completed run no longer matches persisted business rows"
                    )
                for spec, result in zip(DATABASE_SPECS, results, strict=True):
                    if existing is None:
                        _merge(db, spec)
                    _reconcile(db, spec, result, before[spec.name])
                if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise LoadContractError("FOREIGN_KEY_REFERENCE_MISSING", "persisted foreign keys failed")
                self._verify_archive(archive, source)
                _drop_stage(db)
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                db.close()
            return PrototypeLoadResult(run_id, checkpoint, quality.reconciliation, results, existing is not None)
        finally:
            workspace.discard_owned()
