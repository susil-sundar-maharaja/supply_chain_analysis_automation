"""Opt-in first real S3 comparison; no I/O, connections or ETL on import.

Run only after separate verification approval. The PostgreSQL schema must
already be migrated. All PostgreSQL test rows are rolled back; sequence values
can advance. Private local CSV/SQLite/report artifacts are retained for review.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from dataclasses import asdict
from datetime import date
import getpass
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from uuid import uuid5, NAMESPACE_URL
import warnings

from sqlalchemy import URL, create_engine, insert, select, text
from sqlalchemy.pool import NullPool

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.etl.batch_checkpoint import EVENT_FIELDS, QUARANTINE_FIELDS
from supply_chain_analytics.etl.checkpoint import _json, _scalar
from supply_chain_analytics.etl.models import BatchStatus
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.etl import spool
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.kpi.service import KPIService
from supply_chain_analytics.loading.loader import DataLoader
from supply_chain_analytics.loading.repository import DATABASE_SPECS
from supply_chain_analytics.sqlite_poc_kpi import SQLitePoCKPIService
from supply_chain_analytics.sqlite_poc_loader import SQLitePOCLoader, PrototypeSource
from supply_chain_analytics.sqlite_poc_schema import create_prototype_database
from tests.sqlite_poc.parity import (
    IsolatedClusterAuthorization, RunSnapshot, capture_dq, capture_kpis,
    compare_run, compare_values, dataset_identity, read_postgres_tables,
    read_sqlite_tables, verify_postgres_identity, kpi_precision_equivalences,
)

REVISION = "6b4e0f9d2a31"
HEAD = "b599605fc0c32ae093097603ccc8634f75baf983"
APPROVAL = "EXECUTE S3 SMALL PARITY ON 7701331013518725986"
RUN_ID = uuid5(NAMESPACE_URL, "s3-parity-small-fixture-v1")
SOURCE_NAME = "small.csv"
RATIO = 0.10
CHUNK_ROWS = 2
OPS_TABLES = ("ingestion_files", "ingestion_runs", "data_quality_events",
              "quarantined_records", "etl_checkpoints", "ai_insight_generations")


class PreparationError(RuntimeError):
    """Safe diagnostic containing no supplied credentials."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise PreparationError(message)


def fixture_rows() -> tuple[dict[str, str], ...]:
    """Fifteen handcrafted rows, independent of all protected sample assets.

    Twelve unique candidates, one exact and one canonical duplicate, and one
    missing-critical-key quarantine. Dates span January/February; missing KPI
    fields, a zero production denominator, enrichment and decimals are explicit.
    These are intended dispositions, to be verified rather than assumed.
    """
    rows = []
    for offset in range(12):
        serial = 8_700_001 + offset
        month = 1 if offset < 6 else 2
        day = date(2026, month, 4)
        start = day.replace(day=1)
        pickup = day.replace(day=3)
        actual = 0 if offset == 2 else (20 if offset == 0 else 24)
        row = dict.fromkeys(CANONICAL_COLUMNS, "")
        row.update({
            "order_id": f"ORD{serial:07}", "order_line_id": f"ORD{serial:07}-01",
            "production_order_id": f"PROD{serial:07}", "shipment_id": f"SHP{serial:07}",
            "order_date": start.isoformat(), "customer_id": f"CUS{9001 + offset % 2}",
            "customer_name": f"Parity Customer {offset % 2}", "customer_type": "OEM",
            "order_status": "Completed", "product_id": "PRD9001",
            "product_name": "Parity Product", "product_category": "Industrial Components",
            "ordered_quantity": "24", "unit_price": "12.50", "unit_weight_kg": "1.25",
            "supplier_id": "SUP901", "supplier_name": "Parity Supplier",
            "supplier_city": "Pune", "supplier_lead_time_days": "2", "supplier_rating": "4.25",
            "plant_id": "PLT901", "plant_city": "Pune",
            "planned_production_qty": "0" if offset == 2 else "24",
            "actual_production_qty": str(actual), "defective_quantity": "0",
            "downtime_minutes": "0" if offset == 2 else "6",
            "planned_start_date": start.isoformat(), "actual_start_date": start.isoformat(),
            "planned_completion_date": pickup.isoformat(), "actual_completion_date": pickup.isoformat(),
            "warehouse_id": "WH901", "warehouse_city": "Pune",
            "opening_stock": "24", "received_quantity": str(actual),
            "available_stock": str(24 + actual), "dispatched_quantity": "24",
            "closing_stock": str(actual), "reorder_level": "25",
            "carrier_id": "CAR901", "carrier_name": "Parity Carrier",
            "vehicle_id": "VEH9001", "vehicle_type": "Mini Truck", "vehicle_capacity_kg": "120.00",
            "origin": "Pune", "destination": "Mumbai", "distance_km": "150.25",
            "pickup_date": pickup.isoformat(), "promised_delivery_date": day.isoformat(),
            "actual_delivery_date": day.isoformat(), "shipped_quantity": "24",
            "delivered_quantity": "24", "damaged_quantity": "0", "shipment_status": "Delivered",
            "freight_cost": "30.01" if offset % 2 == 0 else "30.02",
            # M4's CSV contract is second-resolution text with a space separator.
            # Fractional timestamp precision is exercised separately by codec tests.
            "pickup_timestamp": f"{pickup.isoformat()} 09:00:00",
            "delivered_timestamp": f"{day.isoformat()} 09:00:00",
            "delay_reason": "No delay",
        })
        if offset == 1:
            row["customer_name"] = ""  # Recovered from other CUS9002 rows.
        if offset == 3:
            row["freight_cost"] = ""
        if offset == 4:
            row["unit_price"] = ""
        if offset == 5:
            for name in ("planned_start_date", "actual_start_date", "planned_completion_date",
                         "actual_completion_date", "pickup_date", "promised_delivery_date",
                         "actual_delivery_date", "pickup_timestamp", "delivered_timestamp"):
                row[name] = ""
        require(set(row) == set(CANONICAL_COLUMNS), "Fixture columns differ")
        rows.append(row)
    exact = dict(rows[0])
    canonical = {**rows[0], "customer_name": "  Parity Customer 0  "}
    bad = {**rows[0], "order_id": "", "order_line_id": "ORD8799999-01",
           "production_order_id": "PROD8799999", "shipment_id": "SHP8799999"}
    return tuple([*rows[:8], exact, *rows[8:], canonical, bad])


def kpi_cases() -> dict:
    return {
        "all": AnalyticsFilters(),
        "january": AnalyticsFilters(date(2026, 1, 1), date(2026, 1, 31)),
        "february": AnalyticsFilters(date(2026, 2, 1), date(2026, 2, 28)),
        "one_day": AnalyticsFilters(date(2026, 1, 4), date(2026, 1, 4)),
        "empty_dates": AnalyticsFilters(date(2027, 1, 1), date(2027, 1, 31)),
        "customer": AnalyticsFilters(customer_ids=("CUS9001",)),
        "category": AnalyticsFilters(product_categories=("Industrial Components",)),
        "empty_customer": AnalyticsFilters(customer_ids=("CUS0000",)),
        "plant": ("manufacturing", AnalyticsFilters(plant_ids=("PLT901",))),
        "warehouse": ("inventory", AnalyticsFilters(warehouse_ids=("WH901",))),
        "carrier": ("delivery_freight", AnalyticsFilters(carrier_ids=("CAR901",))),
    }


class BoundEngine:
    """Reuse production repositories on one verified, rollback-owned session.

    Repository transactions become savepoints; they cannot commit the outer
    test transaction. No connection factory or settings fallback is exposed.
    """
    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def connect(self):
        yield self.connection

    @contextmanager
    def begin(self):
        with self.connection.begin_nested():
            yield self.connection


class EvidenceSQLiteLoader(SQLitePOCLoader):
    """Capture the actual S2-B DQ output before its normal scratch cleanup."""
    dq_snapshot = None

    def _quality(self, run_id, archive, source, order):
        workspace, quality, checkpoint = super()._quality(run_id, archive, source, order)
        try:
            handoff = SimpleNamespace(
                ingestion_run_id=run_id, checkpoint=checkpoint,
                reconciliation=quality.reconciliation, batch_status=quality.batch_status,
                iter_accepted_chunks=quality.iter_accepted_chunks,
                iter_event_evidence=quality.iter_event_evidence,
                iter_quarantines=quality.iter_quarantines,
            )
            self.dq_snapshot = capture_dq(handoff, max_quarantine_ratio=self.max_quarantine_ratio)
            return workspace, quality, checkpoint
        except Exception:
            workspace.discard_owned()
            raise


def private_directory(parent: Path, name: str) -> Path:
    path = parent / name
    path.mkdir(mode=0o700)
    spool._acl(path)
    return path


def stored_dq_differences(connection, result, snapshot) -> tuple:
    """Compare M4 return values to persisted PostgreSQL evidence, not mocks."""
    run_id = result.ingestion_run_id
    checkpoint = connection.execute(ETLRepository._v1_checkpoint_query(run_id)).mappings().one()
    expected = {
        "ingestion_run_id": run_id, "accepted_sha256": snapshot.accepted_sha256,
        "dq_sha256": snapshot.native_dq_sha256, "transformation_version": snapshot.transformation_version,
        "settings_sha256": snapshot.settings_sha256, "batch_status": snapshot.status,
        "source_row_count": snapshot.counts["source_rows"],
        "accepted_row_count": snapshot.counts["accepted_rows"],
        "quarantined_row_count": snapshot.counts["quarantined_rows"],
        "duplicate_row_count": snapshot.counts["removed_duplicate_rows"],
        "dq_event_count": len(snapshot.events),
    }
    diffs = list(compare_values("ops.etl_checkpoints", str(run_id), expected,
                               {name: checkpoint[name] for name in expected}))
    q = tables.quarantined_records
    e = tables.data_quality_events
    stored_q = connection.execute(select(q).where(q.c.ingestion_run_id == run_id)
                                  .order_by(q.c.source_row_number)).mappings().all()
    stored_e = connection.execute(select(e, q.c.source_row_number.label("quarantine_source_row"))
                                  .outerjoin(q, e.c.quarantine_id == q.c.quarantine_id)
                                  .where(e.c.ingestion_run_id == run_id).order_by(e.c.event_id)).mappings().all()
    for label, expected_rows, actual, names in (
        ("ops.quarantined_records", snapshot.quarantines, stored_q, QUARANTINE_FIELDS),
        ("ops.data_quality_events", snapshot.events, stored_e, EVENT_FIELDS),
    ):
        # JSON round-trip only in memory normalizes StrEnum vs driver strings.
        left = json.loads(_json(_scalar(expected_rows)))
        right = json.loads(_json(_scalar([{name: row[name] for name in names} for row in actual])))
        diffs.extend(compare_values(label, str(run_id), left, right))
    return tuple(diffs)


def preflight(connection, authorization) -> dict:
    identity = verify_postgres_identity(connection, authorization, require_read_only=False)
    revision = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
    require(revision == [REVISION], "Test database revision differs")
    names = [*(spec.qualified_name for spec in DATABASE_SPECS),
             *(f"ops.{name}" for name in OPS_TABLES)]
    connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('s3_small_parity'))"))
    connection.execute(text(f"LOCK TABLE {', '.join(names)} IN SHARE ROW EXCLUSIVE MODE"))
    for name in names:
        require(connection.scalar(text(f"SELECT count(*) FROM {name}")) == 0,
                f"Refusing nonempty test database: {name}")
    return identity


def compare(connection, directory: Path) -> tuple[dict, tuple]:
    archive = private_directory(directory, "archive")
    business = private_directory(directory, "business")
    scratch = directory / "scratch"  # Created by the real guarded ScratchWorkspace.
    source_path = archive / SOURCE_NAME
    with source_path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(fixture_rows())
    settings_record = {"etl_max_quarantine_ratio": RATIO, "etl_source_chunk_rows": CHUNK_ROWS}
    identity = dataset_identity(source_path, run_id=RUN_ID, archive_identity=SOURCE_NAME,
                                settings=settings_record)
    require(identity.source_rows == 15, "Fixture must remain fifteen rows")
    bound = BoundEngine(connection)
    file_id = uuid5(RUN_ID, "file")
    connection.execute(insert(tables.ingestion_files).values(
        file_id=file_id, checksum_sha256=identity.csv_sha256, original_filename=SOURCE_NAME,
        archived_path=SOURCE_NAME, file_size_bytes=identity.size_bytes, source_type="s3_test"))
    connection.execute(insert(tables.ingestion_runs).values(
        ingestion_run_id=RUN_ID, file_id=file_id, source_type="s3_test",
        source_identifier=f"s3-small:{RUN_ID}", original_filename=SOURCE_NAME, status="RECEIVED"))
    settings = Settings(_env_file=None, DATABASE_URL=None, archive_folder=archive,
                        input_folder=directory / "inbox", rejected_folder=directory / "rejected",
                        log_folder=directory / "logs", etl_scratch_folder=scratch,
                        etl_source_chunk_rows=CHUNK_ROWS, etl_max_quarantine_ratio=RATIO,
                        automatic_ai_generation=False)
    result = ETLPipeline(settings, ETLRepository(bound)).run(RUN_ID)
    pg_dq = capture_dq(result, max_quarantine_ratio=RATIO)
    require(result.batch_status == BatchStatus.READY_FOR_LOADING, "Fixture was batch-rejected")
    dispositions = (pg_dq.counts["accepted_rows"], pg_dq.counts["quarantined_rows"],
                    pg_dq.counts["removed_duplicate_rows"])
    require(dispositions == (12, 1, 2),
            f"Fixture accepted/quarantine/duplicates: expected (12, 1, 2), found {dispositions}")
    require(pg_dq.counts["correction_count"] > 0, "Fixture must exercise corrections")
    evidence_differences = stored_dq_differences(connection, result, pg_dq)
    DataLoader(bound).load(result)
    pg_tables = read_postgres_tables(connection)
    pg_kpis = capture_kpis(KPIService(connection), kpi_cases())

    sqlite_path = business / "prototype.sqlite"
    create_prototype_database(sqlite_path, scratch_path=scratch / "dq.sqlite").close()
    spool._acl(sqlite_path)
    loader = EvidenceSQLiteLoader(sqlite_path, archive, scratch, source_chunk_rows=CHUNK_ROWS,
                                  max_quarantine_ratio=RATIO)
    source = PrototypeSource(SOURCE_NAME, identity.csv_sha256, identity.size_bytes)
    loader.load(RUN_ID, source)
    require(loader.dq_snapshot is not None, "SQLite DQ capture is missing")
    sq_identity = dataset_identity(source_path, run_id=RUN_ID, archive_identity=SOURCE_NAME,
                                   settings=settings_record)
    sq_tables = read_sqlite_tables(sqlite_path, root=business, scratch_path=scratch / "dq.sqlite")
    sq_kpis = capture_kpis(SQLitePoCKPIService(sqlite_path), kpi_cases())
    differences = evidence_differences + compare_run(
        RunSnapshot(identity, pg_tables, pg_dq, pg_kpis),
        RunSnapshot(sq_identity, sq_tables, loader.dq_snapshot, sq_kpis), run_ids=(RUN_ID,))
    # Verify replay behavior independently on both stores.
    require(DataLoader(bound).load(result).already_loaded, "PostgreSQL replay was not idempotent")
    require(loader.load(RUN_ID, source).replay, "SQLite replay was not idempotent")
    require(read_postgres_tables(connection) == pg_tables, "PostgreSQL replay changed business records")
    require(read_sqlite_tables(sqlite_path, root=business, scratch_path=scratch / "dq.sqlite") == sq_tables,
            "SQLite replay changed business records")
    summary = {"dataset": asdict(identity), "postgres_dq_counts": dict(pg_dq.counts),
               "sqlite_dq_counts": dict(loader.dq_snapshot.counts),
               "postgres_checkpoint": asdict(result.checkpoint)}
    # Never persist accepted rows or raw DQ payloads as a CSV-to-JSON copy.
    summary["sqlite_checkpoint"] = {
        key: getattr(loader.dq_snapshot, key) for key in (
            "accepted_sha256", "native_dq_sha256", "canonical_dq_sha256",
            "transformation_version", "settings_sha256", "mask_order")}
    summary["differences"] = [asdict(item) for item in differences]
    summary["mismatch_count"] = len(differences)
    summary["kpi_precision_policy"] = {
        "quantum": "0.000001", "rounding": "ROUND_HALF_EVEN",
        "scope": "identified calculated KPI fields with exact components/metadata",
        "basis": "existing M6 NUMERIC_TOLERANCE acceptance tests",
        "stored_data_components_counts_dq_lineage": "exact",
    }
    summary["kpi_precision_equivalences"] = [asdict(item) for item in kpi_precision_equivalences(pg_kpis, sq_kpis)]
    return summary, differences


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Requires separate verification approval")
    parser.add_argument("--authorize-cluster", required=True, help="Exact independently verified system identifier")
    parser.add_argument("--work-root", type=Path, default=Path.home() / ".local/state/s3-parity")
    args = parser.parse_args()
    require(args.execute and args.authorize_cluster == "7701331013518725986", "Explicit execution authorization required")
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == HEAD,
            "Unexpected Git HEAD; review this runner before changing the gate")
    for name in tuple(os.environ):
        if name.upper().startswith("PG") or name.upper() == "DATABASE_URL":
            os.environ.pop(name)
    warnings.simplefilter("error", getpass.GetPassWarning)
    password = getpass.getpass("s3_parity_loader password: ")
    require(bool(password), "An explicit password is required")
    url = URL.create("postgresql+psycopg", username="s3_parity_loader", password=password,
                     host="127.0.0.1", port=5544, database="s3_parity_test_small")
    authorization = IsolatedClusterAuthorization(url.render_as_string(hide_password=False), APPROVAL)
    authorization.validate()
    logging.disable(logging.CRITICAL)  # Prevent downstream exception logs exposing driver diagnostics.
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True,
                           connect_args={"hostaddr": "127.0.0.1", "connect_timeout": 5,
                                         "options": "-c search_path=public"})
    mask = os.umask(0o077)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                server = preflight(connection, authorization)
                connection.info["s3_parity_authorization"] = authorization
                root = spool._prepare_root(args.work_root)
                directory = Path(tempfile.mkdtemp(prefix="small-", dir=root))
                spool._acl(directory)
                summary, differences = compare(connection, directory)
            finally:
                connection.info.pop("s3_parity_authorization", None)
                transaction.rollback()  # Never commit test data, even on mismatch/error.
            # Fresh baseline must still hold after rollback; no cleanup DELETE/TRUNCATE.
            postcheck = connection.begin()
            try:
                preflight(connection, authorization)
            finally:
                postcheck.rollback()
        summary.update({"server": server, "postgres_rows_rolled_back": True,
                        "scope": "15-row fixture only; no split-shipment scenario or benchmark"})
        report = directory / "report.json"
        with report.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, default=str, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
        print(f"Report: {report}")
        for difference in differences:
            print(difference)
        print(f"Mismatches: {len(differences)}; PostgreSQL test rows rolled back")
        return 1 if differences else 0
    finally:
        engine.dispose()
        os.umask(mask)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        if isinstance(error, PreparationError):
            print(f"Stopped: {error}")
        else:
            original = getattr(error, "orig", error)
            print(f"Stopped: {type(original).__name__}; SQLSTATE={getattr(original, 'sqlstate', None)}")
        raise SystemExit(2) from None
