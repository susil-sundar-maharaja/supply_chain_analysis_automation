"""S3-A small-fixture comparison tools; importing this module performs no I/O.

No runner, ETL, migration, cleanup, environment lookup, or database creation is
provided. A separately approved verifier supplies completed M4 results and uses
``postgres_reader`` for read-only baseline capture. Snapshots are intentionally
in memory and limited to small fixtures, not the separately gated 100K run.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
import csv
from enum import Enum
import hashlib
from pathlib import Path
import sqlite3
from typing import Any, Iterator, Mapping
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from supply_chain_analytics.etl.batch_checkpoint import (
    event_record, quarantine_record, validate_mask_order,
)
from supply_chain_analytics.etl.checkpoint import (
    _json, _scalar, accepted_digest, evidence_digest, settings_digest,
)
from supply_chain_analytics.etl.models import Action
from supply_chain_analytics.etl.schemas import BOOLEAN_COLUMNS, CANONICAL_COLUMNS
from supply_chain_analytics.loading.mapper import (
    DATE_DESTINATIONS, NUMERIC_CONTRACTS, TIMESTAMP_DESTINATIONS,
)
from supply_chain_analytics.loading.repository import DATABASE_SPECS, FK_REQUIREMENTS
from supply_chain_analytics.kpi.models import BreakdownDimension, TrendInterval
from supply_chain_analytics.kpi.service import META
from supply_chain_analytics.sqlite_poc_schema import (
    decode_bool, decode_date, decode_scaled_decimal, decode_timestamp,
)
from supply_chain_analytics.etl import spool

MAX_ROWS = 5_000
class Missing(Enum):
    VALUE = "<missing>"


MISSING = Missing.VALUE


@dataclass(frozen=True)
class Difference:
    table: str
    key: str
    column: str
    postgresql: Any
    sqlite: Any
    delta: Decimal | None = None

    def __str__(self) -> str:
        return (f"{self.table}[{self.key}].{self.column}: "
                f"postgresql={self.postgresql!r}; sqlite={self.sqlite!r}"
                + (f"; sqlite-postgresql={self.delta}" if self.delta is not None else ""))


def _plain(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _plain(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    return value


def compare_values(table: str, key: str, pg: Any, sq: Any,
                   column: str = "") -> tuple[Difference, ...]:
    """Exact recursive comparison, including NULL versus zero; no tolerance."""
    pg, sq = _plain(pg), _plain(sq)
    if isinstance(pg, Mapping) and isinstance(sq, Mapping):
        return tuple(diff for name in sorted(pg.keys() | sq.keys())
                     for diff in compare_values(table, key, pg.get(name, MISSING),
                                                sq.get(name, MISSING),
                                                f"{column}.{name}".lstrip(".")))
    if isinstance(pg, list) and isinstance(sq, list):
        return tuple(diff for index in range(max(len(pg), len(sq)))
                     for diff in compare_values(table, key,
                                                pg[index] if index < len(pg) else MISSING,
                                                sq[index] if index < len(sq) else MISSING,
                                                f"{column}[{index}]"))
    # bool is not interchangeable with INTEGER; date is not a timestamp.
    equal = pg == sq and (type(pg) is type(sq) or (
        type(pg) in (int, Decimal) and type(sq) in (int, Decimal)))
    if equal:
        return ()
    delta = None
    if type(pg) in (int, Decimal) and type(sq) in (int, Decimal):
        with localcontext() as context:
            context.prec = 80
            delta = Decimal(sq) - Decimal(pg)
    return (Difference(table, key, column, pg, sq, delta),)


def _bounded(items, limit: int = MAX_ROWS) -> tuple:
    result = []
    for item in items:
        if len(result) >= limit:
            raise ValueError("S3-A small-fixture limit exceeded")
        result.append(item)
    return tuple(result)


@dataclass(frozen=True)
class DatasetIdentity:
    run_id: str
    archive_identity: str
    csv_sha256: str
    size_bytes: int
    source_rows: int
    settings_sha256: str
    settings: Mapping[str, Any]


def dataset_identity(path: Path, *, run_id: UUID, archive_identity: str,
                     settings: Mapping[str, Any]) -> DatasetIdentity:
    """Record exact bytes and CSV ordering without converting or writing input."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Expected a small regular CSV fixture")
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    with path.open(newline="", encoding="utf-8-sig") as stream:
        rows = csv.reader(stream)
        next(rows)  # Header is part of the byte hash.
        count = len(_bounded(rows))
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ):
        raise ValueError("Fixture changed during identity capture")
    recorded = _scalar(dict(settings))
    return DatasetIdentity(str(run_id), archive_identity, digest.hexdigest(),
                           after.st_size, count, hashlib.sha256(_json(recorded)).hexdigest(),
                           recorded)


@dataclass(frozen=True)
class PostgreSQLAuthorization:
    """Operator-supplied identity from separately authorized disposable setup.

    Both data directories and system identifiers must be obtained independently
    of the candidate URL. This helper never discovers the primary via .env.
    """
    url: str = field(repr=False)
    approval: str
    database: str
    port: int
    data_directory: Path
    system_identifier: str
    primary_data_directory: Path
    primary_system_identifier: str

    def validate(self) -> None:
        try:
            url = make_url(self.url)
        except Exception:
            raise ValueError("Invalid explicit PostgreSQL test URL") from None
        if (not self.approval.strip() or url.drivername != "postgresql+psycopg"
                or url.host not in {"127.0.0.1", "::1"}
                or not self.database.startswith("s3_parity_test_")
                or url.database != self.database or url.port != self.port
                or not 1024 <= self.port <= 65535 or self.port == 5432
                or url.query or not url.username
                or not self.system_identifier.isdigit()
                or not self.primary_system_identifier.isdigit()
                or self.system_identifier == self.primary_system_identifier):
            raise ValueError("Disposable PostgreSQL isolation is not proven")
        candidate, primary = self.data_directory, self.primary_data_directory
        if (not candidate.is_absolute() or not primary.is_absolute()
                or candidate.resolve() != candidate or primary.resolve() != primary
                or candidate == primary or candidate in primary.parents
                or primary in candidate.parents):
            raise ValueError("PostgreSQL data directories must be independently isolated")


@dataclass(frozen=True)
class IsolatedClusterAuthorization:
    """Explicit positive authorization for the independently verified S3 cluster.

    This alternative does not claim knowledge of an absent historical primary.
    It cannot select another database, role, host, directory, port or cluster.
    The legacy primary-exclusion authorization remains unchanged.
    """
    url: str = field(repr=False)
    approval: str
    database: str = field(default="s3_parity_test_small", init=False)
    port: int = field(default=5544, init=False)
    data_directory: Path = field(default=Path("/var/lib/postgresql/18/s3parity"), init=False)
    system_identifier: str = field(default="7701331013518725986", init=False)

    def validate(self) -> None:
        try:
            url = make_url(self.url)
            valid = (
                bool(self.approval.strip())
                and url.drivername == "postgresql+psycopg"
                and url.host == "127.0.0.1" and url.port == 5544
                and url.database == "s3_parity_test_small"
                and url.username == "s3_parity_loader" and not url.query
                and self.database == "s3_parity_test_small" and self.port == 5544
                and self.data_directory == Path("/var/lib/postgresql/18/s3parity")
                and self.data_directory.resolve() == self.data_directory
                and self.system_identifier == "7701331013518725986"
            )
        except Exception:
            valid = False
        if not valid:
            raise ValueError("Explicit S3 test-cluster authorization is invalid")


PostgresAuthorization = PostgreSQLAuthorization | IsolatedClusterAuthorization


def verify_postgres_identity(connection: Any, authorization: PostgresAuthorization,
                             *, require_read_only: bool = True) -> Mapping:
    """Read identity before exposing a connection; never change database objects."""
    authorization.validate()
    row = connection.execute(text("""SELECT current_database() AS database,
        current_setting('port')::integer AS port,
        current_setting('data_directory') AS directory,
        (SELECT system_identifier::text FROM pg_control_system()) AS system_id,
        current_setting('transaction_read_only') AS read_only,
        host(inet_server_addr()) AS address, inet_server_port() AS server_port,
        current_user AS role, session_user AS session_role,
        current_setting('server_version_num')::integer AS version
        """)).mappings().one()
    valid = (row["database"] == authorization.database
             and row["port"] == authorization.port
             and Path(row["directory"]) == authorization.data_directory
             and row["system_id"] == authorization.system_identifier
             and (not require_read_only or row["read_only"] == "on"))
    if isinstance(authorization, IsolatedClusterAuthorization):
        valid = (valid and row["address"] == "127.0.0.1"
                 and row["server_port"] == 5544
                 and row["role"] == row["session_role"] == "s3_parity_loader"
                 and 180000 <= row["version"] < 190000)
    if not valid:
        raise ValueError("PostgreSQL test-instance identity mismatch")
    return dict(row)


@contextmanager
def postgres_reader(authorization: PostgresAuthorization) -> Iterator[Any]:
    """Connect only after offline gates, then prove server identity before reads.

    Only read-only transactions are exposed. No database/schema creation or
    migration is possible here. Identity-query permission failures fail closed.
    Driver diagnostics (which may contain credentials) never escape this API.
    """
    authorization.validate()
    connect_args = {"connect_timeout": 5, "options": "-c default_transaction_read_only=on"}
    if isinstance(authorization, IsolatedClusterAuthorization):
        connect_args["hostaddr"] = "127.0.0.1"
    engine = create_engine(authorization.url, poolclass=NullPool, hide_parameters=True,
                           connect_args=connect_args)
    try:
        try:
            connection = engine.connect()
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            verify_postgres_identity(connection, authorization)
        except Exception:
            if "connection" in locals():
                connection.close()
            raise ValueError("PostgreSQL test-instance identity verification failed") from None
        connection.info["s3_parity_authorization"] = authorization
        try:
            yield connection
        finally:
            connection.info.pop("s3_parity_authorization", None)
            try:
                connection.rollback()
            finally:
                connection.close()
    finally:
        engine.dispose()


def read_postgres_tables(connection: Any) -> dict[str, tuple[dict, ...]]:
    """Use only the connection yielded by postgres_reader in approved verification."""
    authorization = connection.info.get("s3_parity_authorization")
    if not isinstance(authorization, (PostgreSQLAuthorization, IsolatedClusterAuthorization)) or not connection.in_transaction():
        raise ValueError("Use the active verified postgres_reader connection")
    authorization.validate()
    return {spec.name: _bounded(dict(row) for row in connection.execute(text(
        f"SELECT {', '.join(spec.columns)} FROM {spec.qualified_name} "
        f"ORDER BY {spec.key} LIMIT {MAX_ROWS + 1}"
    )).mappings()) for spec in DATABASE_SPECS}


def read_sqlite_tables(path: Path, *, root: Path, scratch_path: Path) -> dict:
    """Read an existing disposable business DB; retain real scratch ACL checks."""
    path, root, scratch_path = Path(path), Path(root), Path(scratch_path)
    for candidate in (root, path, scratch_path):
        spool._safe_component(candidate)
    resolved = path.resolve(strict=True)
    if (resolved.parent != root.resolve(strict=True)
            or resolved == scratch_path.resolve() or not resolved.is_file()):
        raise ValueError("SQLite business database must be separate and isolated")
    spool._acl(root)
    spool._acl(path)
    spool._verify_ntfs(root)
    spool._verify_workspace_files(path)
    security = spool._security_snapshot(path)
    db = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        result = {}
        for spec in DATABASE_SPECS:
            rows = _bounded(dict(row) for row in db.execute(
                f"SELECT {', '.join(spec.columns)} FROM {spec.name} "
                f"ORDER BY {spec.key} LIMIT {MAX_ROWS + 1}"))
            for row in rows:
                for column, value in row.items():
                    if (spec.name, column) in NUMERIC_CONTRACTS:
                        row[column] = decode_scaled_decimal(spec.name, column, value)
                    elif (spec.name, column) in DATE_DESTINATIONS:
                        row[column] = decode_date(value)
                    elif (spec.name, column) in TIMESTAMP_DESTINATIONS:
                        row[column] = decode_timestamp(value)
                    elif column in BOOLEAN_COLUMNS:
                        row[column] = decode_bool(value)
            result[spec.name] = rows
        spool._verify_workspace_files(path)
        if spool._security_snapshot(path) != security:
            raise ValueError("SQLite file identity changed while reading")
        return result
    finally:
        db.close()


def compare_tables(pg: Mapping, sq: Mapping, *, run_ids: tuple[UUID, ...]) -> tuple[Difference, ...]:
    """Compare all M5 columns, business keys, multiplicity, FKs and run lineage."""
    differences = list(compare_values("tables", "coverage", sorted(pg), sorted(sq)))
    expected = {spec.name for spec in DATABASE_SPECS}
    for side, data in (("postgresql", pg), ("sqlite", sq)):
        if set(data) != expected:
            raise ValueError(f"{side} snapshot must contain all twelve tables")
    indexes = {}
    for side, data in (("postgresql", pg), ("sqlite", sq)):
        index = {}
        for spec in DATABASE_SPECS:
            groups = {}
            for raw in _bounded(data[spec.name]):
                row = dict(raw)
                if spec.name == "inventory_fulfillment":
                    row.pop("inventory_record_id", None)
                if set(row) != set(spec.columns):
                    raise ValueError(f"{spec.name} snapshot columns differ from M5")
                row = _plain(row)
                groups.setdefault(str(row[spec.key]), []).append(row)
            for rows in groups.values():
                rows.sort(key=lambda row: repr(sorted(row.items())))
            index[spec.name] = groups
        indexes[side] = index
    for spec in DATABASE_SPECS:
        p, s = indexes["postgresql"][spec.name], indexes["sqlite"][spec.name]
        differences.extend(compare_values(spec.name, "*", sum(map(len, p.values())),
                                          sum(map(len, s.values())), "row_count"))
        for key in sorted(p.keys() | s.keys()):
            differences.extend(compare_values(spec.name, key, p.get(key, []), s.get(key, [])))
            for side, groups in (("postgresql", p), ("sqlite", s)):
                if len(groups.get(key, [])) > 1:
                    differences.append(Difference(spec.name, key, f"{side}.duplicate_key",
                                                  1, len(groups[key])))
    known_runs = {str(run) for run in run_ids}
    for side, index in indexes.items():
        for spec in DATABASE_SPECS:
            for key, rows in index[spec.name].items():
                for row in rows:
                    for column in ("first_seen_run_id", "last_seen_run_id", "ingestion_run_id"):
                        if column in row and row[column] not in known_runs:
                            differences.append(Difference(spec.name, key, f"{side}.{column}.orphan", "known run", row[column]))
                    for child, column, parent, _ in FK_REQUIREMENTS:
                        if child == spec.name and str(row[column]) not in index[parent]:
                            differences.append(Difference(child, key, f"{side}.{column}.orphan", parent, row[column]))
    return tuple(differences)


@dataclass(frozen=True)
class DQSnapshot:
    run_id: str
    status: str
    counts: Mapping[str, int]
    accepted: tuple[Mapping, ...]
    events: tuple[Mapping, ...]
    quarantines: tuple[Mapping, ...]
    duplicates: tuple[int, ...]
    accepted_sha256: str
    native_dq_sha256: str
    canonical_dq_sha256: str
    transformation_version: str
    settings_sha256: str
    mask_order: tuple[str, ...]


def capture_dq(result: Any, *, max_quarantine_ratio: float) -> DQSnapshot:
    """Capture legacy ETLResult or open BatchHandoff before scratch disposal.

    Recompute native fingerprints, then use the shared v1 canonical evidence
    digest across versions. Transformation hashes are recorded, never equated
    across v1/v2. All ordered event fields are still compared independently.
    This does not invoke ETL or weaken ScratchWorkspace's guarded readers.
    """
    import pandas as pd
    from supply_chain_analytics.etl.batch_checkpoint import (
        canonical_record, EVENT_FIELDS, QUARANTINE_FIELDS,
        hash_ordered_evidence, combine_evidence_hashes,
    )
    checkpoint = result.checkpoint
    if checkpoint is None:
        raise ValueError("DQ comparison requires a checkpoint")
    version = checkpoint.transformation_version
    if version.startswith("m4-v2:"):
        order = validate_mask_order(checkpoint.invalid_mask_order)
        chunks = []
        total = 0
        for chunk in result.iter_accepted_chunks():
            total += len(chunk)
            if total > MAX_ROWS:
                raise ValueError("S3-A small-fixture limit exceeded")
            chunks.append(chunk)
        events = _bounded(event_record(event, source) for event, source in result.iter_event_evidence())
        quarantines = _bounded(quarantine_record(row) for row in result.iter_quarantines())
        native = combine_evidence_hashes(
            hash_ordered_evidence(sorted(canonical_record(row, EVENT_FIELDS) for row in events), b"m4-events-v1\n"),
            hash_ordered_evidence(sorted(canonical_record(row, QUARANTINE_FIELDS) for row in quarantines), b"m4-quarantines-v1\n"))
        if checkpoint.dq_event_count != len(events):
            raise ValueError("Checkpoint event count differs")
    elif version.startswith("m4-v1:"):
        order = ()
        chunks = (result.accepted_dataframe,)
        quarantines = _bounded(quarantine_record(row) for row in result.quarantined_records)
        quarantine_rows = {row["source_row_number"] for row in quarantines}
        events = _bounded(event_record(event, event.source_row_number if event.source_row_number in quarantine_rows else None)
                          for event in result.dq_events)
        native = evidence_digest(events, quarantines)
    else:
        raise ValueError("Unsupported checkpoint identity version")
    if sum(len(chunk) for chunk in chunks) > MAX_ROWS:
        raise ValueError("S3-A small-fixture limit exceeded")
    frame = pd.concat(chunks) if chunks else pd.DataFrame(
        columns=CANONICAL_COLUMNS,
        index=pd.Index([], name="source_row_number"))
    accepted_hash = accepted_digest(frame)
    if (accepted_hash != checkpoint.accepted_sha256 or native != checkpoint.dq_sha256
            or checkpoint.settings_sha256 != settings_digest(max_quarantine_ratio)):
        raise ValueError("Checkpoint fingerprint or settings verification failed")
    accepted = tuple({"source_row_number": int(index), **{name: _scalar(value) for name, value in row.items()}}
                     for index, row in frame.sort_index().iterrows())
    names = ("source_rows", "accepted_rows", "quarantined_rows", "removed_duplicate_rows",
             "warning_count", "error_count", "correction_count", "outlier_flag_count")
    counts = {name: getattr(result.reconciliation, name) for name in names}
    counts["dq_event_count"] = len(events)
    duplicates = tuple(row["source_row_number"] for row in events
                       if row["action"] == Action.REMOVE_DUPLICATE)
    dispositions = ([row["source_row_number"] for row in accepted]
                    + [row["source_row_number"] for row in quarantines] + list(duplicates))
    if (not result.reconciliation.is_balanced
            or counts["accepted_rows"] != len(accepted)
            or counts["quarantined_rows"] != len(quarantines)
            or counts["removed_duplicate_rows"] != len(duplicates)
            or sorted(dispositions) != list(range(2, counts["source_rows"] + 2))):
        raise ValueError("DQ reconciliation or source dispositions are unbalanced")
    return DQSnapshot(str(result.ingestion_run_id), str(result.batch_status), counts,
                      accepted, tuple(_scalar(row) for row in events),
                      tuple(_scalar(row) for row in quarantines),
                      tuple(row["source_row_number"] for row in events if row["action"] == Action.REMOVE_DUPLICATE),
                      accepted_hash, native, evidence_digest(events, quarantines), version,
                      checkpoint.settings_sha256, order)


def compare_dq(pg: DQSnapshot, sq: DQSnapshot) -> tuple[Difference, ...]:
    p, s = asdict(pg), asdict(sq)
    # Native v1/v2 identities are independently verified by capture_dq.
    for data in (p, s):
        for name in ("native_dq_sha256", "transformation_version", "mask_order"):
            data.pop(name)
    differences = list(compare_values("dq", pg.run_id, p, s))
    if pg.transformation_version.split(":")[0] == sq.transformation_version.split(":")[0]:
        for name in ("native_dq_sha256", "transformation_version", "mask_order"):
            differences.extend(compare_values("checkpoint", pg.run_id, getattr(pg, name), getattr(sq, name), name))
    return tuple(differences)


def capture_kpis(service: Any, cases: Mapping[str, Any]) -> dict:
    """All 20 results, previous components, supported breakdowns and both trends.

    Caller supplies named unfiltered, date, business-filter and empty scopes.
    A case may be filters (executive) or (domain, filters), allowing plant,
    warehouse and carrier filters only within their supported M6 domains.
    Unsupported dimensions are determined by the existing M6 query builder;
    unexpected service errors propagate instead of being treated as equality.
    """
    from dataclasses import replace
    from datetime import timedelta
    from supply_chain_analytics.kpi.queries import breakdown_statement
    from supply_chain_analytics.kpi.models import KPIContractError
    snapshots = {}
    for name, case in sorted(cases.items()):
        domain, filters = case if isinstance(case, tuple) else ("executive", case)
        methods = {"executive": "get_executive_kpis", "manufacturing": "get_manufacturing_kpis",
                   "inventory": "get_inventory_kpis", "delivery_freight": "get_delivery_freight_kpis"}
        if domain not in methods:
            raise ValueError("Unsupported KPI domain")
        query = getattr(service, methods[domain])
        bundle = query(filters)
        keys = {row.key for row in bundle.results}
        if domain == "executive" and (len(bundle.results) != 20 or keys != set(META)):
            raise ValueError("Expected all twenty canonical KPIs")
        previous = None
        if filters.start_date:
            end = filters.start_date - timedelta(days=1)
            previous = query(replace(
                filters, start_date=end - (filters.end_date - filters.start_date), end_date=end))
        breakdowns = {}
        for key in sorted(keys):
            for dimension in BreakdownDimension:
                try:
                    breakdown_statement(key, dimension, filters)
                except KPIContractError:
                    continue
                breakdowns[f"{key}/{dimension}"] = service.get_kpi_breakdown(key, dimension, filters)
        snapshots[name] = {"bundle": bundle, "previous": previous, "breakdowns": breakdowns,
                           "trends": {str(interval): {
                               key: getattr(service, method)(filters, interval)
                               for key, method in (("otif_pct", "get_otif_trend"),
                                                   ("production_attainment_pct", "get_production_trend"))
                               if key in keys} for interval in TrendInterval}}
    return _plain(snapshots)


def compare_behavior(pg: Mapping, sq: Mapping) -> tuple[Difference, ...]:
    """Compare caller-observed replay/enrichment/conflict/rollback evidence.

    Each named operation records error_code, per-table inserted/updated/existing
    counts and before/after table snapshots. Operations themselves belong to the
    separately approved verifier, never to this read-only comparison module.
    """
    required = {"same_run_replay", "master_enrichment", "immutable_fact_conflict",
                "duplicate_key", "foreign_key_failure", "rollback"}
    if set(pg) != required or set(sq) != required:
        raise ValueError("Incomplete behavioral comparison evidence")
    for side, evidence in (("postgresql", pg), ("sqlite", sq)):
        for name, operation in evidence.items():
            if set(operation) != {"error_code", "table_results", "before", "after"}:
                raise ValueError(f"{side}.{name}: incomplete operation evidence")
            if {row["table_name"].removeprefix("analytics.") for row in operation["table_results"]} != {
                spec.name for spec in DATABASE_SPECS
            }:
                raise ValueError(f"{side}.{name}: all twelve table outcomes are required")
            for state in ("before", "after"):
                tables = operation[state]
                if compare_tables(tables, tables, run_ids=_observed_runs(tables)):
                    raise ValueError(f"{side}.{name}: invalid relational {state} snapshot")
            if name in {"immutable_fact_conflict", "duplicate_key", "foreign_key_failure", "rollback"}:
                if not operation["error_code"] or operation["before"] != operation["after"]:
                    raise ValueError(f"{side}.{name}: failure must preserve the before snapshot")
            elif operation["error_code"] is not None:
                raise ValueError(f"{side}.{name}: expected a successful operation")
            if name == "same_run_replay":
                if operation["before"] != operation["after"] or any(
                    row["inserted"] or row["updated"] for row in operation["table_results"]
                ):
                    raise ValueError(f"{side}.{name}: replay mutated records")
            if name == "master_enrichment":
                enriched = False
                for spec in DATABASE_SPECS:
                    if not spec.master:
                        continue
                    before = {row[spec.key]: row for row in operation["before"][spec.name]}
                    for row in operation["after"][spec.name]:
                        old = before.get(row[spec.key])
                        if old is None:
                            continue
                        if old["first_seen_run_id"] != row["first_seen_run_id"]:
                            raise ValueError(f"{side}.{name}: first-seen lineage changed")
                        for column in spec.business_columns:
                            if old[column] is not None and old[column] != row[column]:
                                raise ValueError(f"{side}.{name}: existing master value changed")
                            enriched |= old[column] is None and row[column] is not None
                if not enriched:
                    raise ValueError(f"{side}.{name}: no null-to-value enrichment observed")
    def normalized(evidence):
        return {name: {**operation, "table_results": sorted(
            ({**row, "table_name": row["table_name"].removeprefix("analytics.")}
             for row in operation["table_results"]), key=lambda row: row["table_name"])}
                for name, operation in evidence.items()}
    return compare_values("behavior", "operations", normalized(pg), normalized(sq))


def _observed_runs(tables: Mapping) -> tuple[UUID, ...]:
    return tuple(UUID(str(row[column])) for rows in tables.values() for row in rows
                 for column in ("ingestion_run_id", "first_seen_run_id", "last_seen_run_id")
                 if column in row)


KPI_COMPARISON_QUANTUM = Decimal("0.000001")
# Existing M6 acceptance basis: tests/integration/test_m6_sample_kpis.py,
# NUMERIC_TOLERANCE and its material-difference regression. This is a test-only
# comparison resolution, not a claim that M6 rounds its returned Decimals.
_EXACT_KPI_KEYS = frozenset({"downtime_total", "reorder_breach_count", "total_freight_cost"})
_CALCULATED_FIELDS = frozenset({"value", "comparison_value", "absolute_change", "percentage_change"})


def _kpi_precision_paths(pg: Any, sq: Any, path: str = "") -> set[str]:
    """Authorize rounding only inside identified KPI result/trend records.

    Components and all record metadata must already match exactly. Totals and
    counts retain exact values/absolute changes; only their percentage change
    is a division result. NULL, zero/nonzero and sign changes never normalize.
    Unknown mappings and fields retain the generic exact comparator contract.
    """
    paths: set[str] = set()
    if isinstance(pg, Mapping) and isinstance(sq, Mapping):
        key = pg.get("key", pg.get("kpi_key"))
        other_key = sq.get("key", sq.get("kpi_key"))
        components = {"numerator", "denominator", "eligible_rows", "excluded_rows"}
        if isinstance(key, str) and key in META and key == other_key and components <= pg.keys() and components <= sq.keys():
            left = {name: value for name, value in pg.items() if name not in _CALCULATED_FIELDS}
            right = {name: value for name, value in sq.items() if name not in _CALCULATED_FIELDS}
            if not compare_values("kpi", str(key), left, right):
                allowed = {"percentage_change"} if key in _EXACT_KPI_KEYS else _CALCULATED_FIELDS
                for name in sorted(allowed & pg.keys() & sq.keys()):
                    first, second = pg[name], sq[name]
                    if type(first) not in (Decimal, int) or type(second) not in (Decimal, int):
                        continue
                    first, second = Decimal(first), Decimal(second)
                    if (not first.is_finite() or not second.is_finite()
                            or (first == 0) != (second == 0)
                            or (first != 0 and first.is_signed() != second.is_signed())):
                        continue
                    with localcontext() as context:
                        context.prec = max(80, first.adjusted() + 8, second.adjusted() + 8)
                        if first.quantize(KPI_COMPARISON_QUANTUM, rounding=ROUND_HALF_EVEN) == second.quantize(
                            KPI_COMPARISON_QUANTUM, rounding=ROUND_HALF_EVEN
                        ):
                            paths.add(f"{path}.{name}".lstrip("."))
        for name in sorted(pg.keys() & sq.keys()):
            paths.update(_kpi_precision_paths(pg[name], sq[name], f"{path}.{name}".lstrip(".")))
    elif isinstance(pg, list) and isinstance(sq, list):
        for index, (first, second) in enumerate(zip(pg, sq)):
            paths.update(_kpi_precision_paths(first, second, f"{path}[{index}]"))
    return paths


def kpi_precision_equivalences(pg: Mapping, sq: Mapping) -> tuple[Difference, ...]:
    """Retain original values/deltas for every accepted rounding-only difference."""
    paths = _kpi_precision_paths(_plain(pg), _plain(sq))
    return tuple(item for item in compare_values("kpi", "cases", pg, sq) if item.column in paths)


def compare_kpis(pg: Mapping, sq: Mapping) -> tuple[Difference, ...]:
    """Compare calculated KPI fields at M6's six-decimal acceptance resolution.

    Generic comparisons, stored data, components and counts remain exact.
    Genuine failures retain their original values and unrounded delta.
    """
    if not pg or not sq:
        raise ValueError("KPI cases cannot be empty")
    paths = _kpi_precision_paths(_plain(pg), _plain(sq))
    return tuple(item for item in compare_values("kpi", "cases", pg, sq) if item.column not in paths)


def compare_identity(pg: DatasetIdentity, sq: DatasetIdentity) -> tuple[Difference, ...]:
    """CSV byte hash preserves source order; archive names and run IDs are exact."""
    return compare_values("dataset", "identity", pg, sq)


@dataclass(frozen=True)
class RunSnapshot:
    identity: DatasetIdentity
    tables: Mapping
    dq: DQSnapshot
    kpis: Mapping


def compare_run(pg: RunSnapshot, sq: RunSnapshot, *, run_ids: tuple[UUID, ...]) -> tuple[Difference, ...]:
    """Compare a completed small-fixture run; callers retain snapshots as evidence.

    Behavior across multiple runs is compared separately with compare_behavior.
    This entry point performs no database or filesystem I/O.
    """
    differences = list(compare_identity(pg.identity, sq.identity))
    for side, snapshot in (("postgresql", pg), ("sqlite", sq)):
        if snapshot.identity.run_id != snapshot.dq.run_id:
            raise ValueError(f"{side}: dataset and DQ run identity differ")
        if snapshot.identity.source_rows != snapshot.dq.counts["source_rows"]:
            raise ValueError(f"{side}: CSV and checkpoint source counts differ")
    differences.extend(compare_tables(pg.tables, sq.tables, run_ids=run_ids))
    differences.extend(compare_dq(pg.dq, sq.dq))
    differences.extend(compare_kpis(pg.kpis, sq.kpis))
    return tuple(differences)
