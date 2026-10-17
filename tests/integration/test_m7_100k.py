from __future__ import annotations

import hashlib
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, insert, select

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.dashboard import queries
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.kpi import AnalyticsFilters, BreakdownDimension, KPIService, TrendInterval
from supply_chain_analytics.loading import DataLoader
from tests.integration._database import require_integration_database


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = PROJECT_ROOT / "data" / "sample" / "manufacturing_supply_chain_100k.csv"
ANALYTICS_TABLES = (
    tables.customers,
    tables.products,
    tables.suppliers,
    tables.plants,
    tables.warehouses,
    tables.carriers,
    tables.vehicles,
    tables.orders,
    tables.order_lines,
    tables.production_records,
    tables.inventory_fulfillment,
    tables.shipments,
)


@pytest.mark.skipif(
    os.getenv("RUN_M7_100K") != "1",
    reason="explicit M4-to-M7 100k verification; set RUN_M7_100K=1",
)
def test_m4_to_m7_100k_dashboard_queries_and_cleanup(monkeypatch) -> None:
    engine = create_database_engine()
    require_integration_database(engine)
    run_id, file_id = uuid4(), uuid4()
    before: dict[str, int] = {}
    try:
        with engine.connect() as connection:
            before = {
                table.fullname: int(connection.scalar(select(func.count()).select_from(table)) or 0)
                for table in ANALYTICS_TABLES
            }
        if any(before.values()):
            pytest.skip("M7 100k safety gate requires empty analytics tables")

        with engine.begin() as connection:
            connection.execute(
                insert(tables.ingestion_files).values(
                    file_id=file_id,
                    checksum_sha256=hashlib.sha256(run_id.bytes).hexdigest(),
                    original_filename=SAMPLE.name,
                    archived_path=SAMPLE.name,
                    file_size_bytes=SAMPLE.stat().st_size,
                    source_type="test",
                )
            )
            connection.execute(
                insert(tables.ingestion_runs).values(
                    ingestion_run_id=run_id,
                    file_id=file_id,
                    source_type="test",
                    source_identifier=f"m7-100k:{run_id}",
                    original_filename=SAMPLE.name,
                    status="RECEIVED",
                )
            )

        settings = Settings(_env_file=None, archive_folder=SAMPLE.parent, etl_max_quarantine_ratio=0.10)
        etl_result = ETLPipeline(settings, ETLRepository(engine)).run(run_id)
        DataLoader(engine).load(etl_result)

        monkeypatch.setattr(queries, "get_engine", lambda: engine)
        monkeypatch.setattr(queries, "get_kpi_service", lambda: KPIService(engine))
        for name in (
            "get_executive_kpis",
            "get_manufacturing_kpis",
            "get_inventory_kpis",
            "get_delivery_freight_kpis",
            "get_otif_trend",
            "get_production_trend",
            "get_stockout_by_warehouse",
            "get_freight_by_carrier",
            "get_kpi_breakdown",
            "get_filter_options",
            "get_run_freshness",
            "get_run_history",
            "get_dq_events_by_severity",
            "get_dq_events_by_rule",
            "get_quarantines_by_reason",
            "get_recent_dq_events",
        ):
            getattr(queries, name).clear()

        with engine.connect() as connection:
            before_dashboard = {
                table.fullname: int(connection.scalar(select(func.count()).select_from(table)) or 0)
                for table in ANALYTICS_TABLES
            }
            status_before_dashboard = connection.scalar(
                select(tables.ingestion_runs.c.status).where(tables.ingestion_runs.c.ingestion_run_id == run_id)
            )

        timings = {}
        filters = AnalyticsFilters()
        calls = (
            ("executive", lambda: queries.get_executive_kpis.__wrapped__(filters)),
            ("manufacturing", lambda: queries.get_manufacturing_kpis.__wrapped__(filters)),
            ("inventory", lambda: queries.get_inventory_kpis.__wrapped__(filters)),
            ("delivery_freight", lambda: queries.get_delivery_freight_kpis.__wrapped__(filters)),
            ("otif_monthly", lambda: queries.get_otif_trend.__wrapped__(filters, TrendInterval.MONTH)),
            ("production_monthly", lambda: queries.get_production_trend.__wrapped__(filters, TrendInterval.MONTH)),
            ("stockout_warehouse", lambda: queries.get_stockout_by_warehouse.__wrapped__(filters)),
            ("freight_carrier", lambda: queries.get_freight_by_carrier.__wrapped__(filters)),
            ("customer_breakdown", lambda: queries.get_kpi_breakdown.__wrapped__("otif_pct", BreakdownDimension.CUSTOMER, filters)),
            ("filter_options", lambda: queries.get_filter_options.__wrapped__("Executive Overview")),
            ("freshness", lambda: queries.get_run_freshness.__wrapped__()),
            ("history", lambda: queries.get_run_history.__wrapped__(100)),
            ("dq_by_severity", lambda: queries.get_dq_events_by_severity.__wrapped__(run_id)),
            ("dq_by_rule", lambda: queries.get_dq_events_by_rule.__wrapped__(run_id)),
            ("quarantine_reasons", lambda: queries.get_quarantines_by_reason.__wrapped__(run_id)),
            ("recent_dq_evidence", lambda: queries.get_recent_dq_events.__wrapped__(run_id)),
        )
        results = {}
        for name, call in calls:
            started = perf_counter()
            results[name] = call()
            timings[name] = perf_counter() - started

        assert len(results["executive"].results) == 20
        assert len(results["manufacturing"].results) == 6
        assert len(results["inventory"].results) == 3
        assert len(results["delivery_freight"].results) == 11
        customer_options = results["filter_options"]["customers"]
        assert customer_options
        customer_filter = AnalyticsFilters(customer_ids=(customer_options[0][0],))
        filtered = queries.get_executive_kpis.__wrapped__(customer_filter)
        assert filtered.filters == customer_filter
        assert results["freshness"]["latest"]["status"] == "ANALYTICS_READY"
        assert any(row["ingestion_run_id"] == run_id for row in results["history"])

        with engine.connect() as connection:
            assert connection.scalar(
                select(tables.ingestion_runs.c.status).where(tables.ingestion_runs.c.ingestion_run_id == run_id)
            ) == status_before_dashboard
            after_dashboard = {
                table.fullname: int(connection.scalar(select(func.count()).select_from(table)) or 0)
                for table in ANALYTICS_TABLES
            }
        assert after_dashboard == before_dashboard
        print({"dashboard_data_timings_seconds": timings, "m7_read_only_counts_unchanged": True})
    finally:
        _cleanup(engine, run_id, file_id)
        if before:
            with engine.connect() as connection:
                after_cleanup = {
                    table.fullname: int(connection.scalar(select(func.count()).select_from(table)) or 0)
                    for table in ANALYTICS_TABLES
                }
            assert after_cleanup == before
        engine.dispose()


def _cleanup(engine, run_id, file_id) -> None:
    with engine.begin() as connection:
        run = connection.execute(select(
            tables.ingestion_runs.c.file_id,
            tables.ingestion_runs.c.source_type,
            tables.ingestion_runs.c.source_identifier,
        ).where(tables.ingestion_runs.c.ingestion_run_id == run_id)).mappings().one_or_none()
        file = connection.execute(select(
            tables.ingestion_files.c.source_type,
            tables.ingestion_files.c.original_filename,
            tables.ingestion_files.c.checksum_sha256,
        ).where(tables.ingestion_files.c.file_id == file_id)).mappings().one_or_none()
        if run is None and file is None:
            return
        if (run is None or file is None or run["file_id"] != file_id
                or run["source_type"] != "test"
                or run["source_identifier"] != f"m7-100k:{run_id}"
                or file["source_type"] != "test"
                or file["original_filename"] != SAMPLE.name
                or file["checksum_sha256"] != hashlib.sha256(run_id.bytes).hexdigest()
                or connection.scalar(select(func.count()).select_from(tables.ingestion_runs)
                                     .where(tables.ingestion_runs.c.file_id == file_id)) != 1):
            raise AssertionError("M7 cleanup ownership is uncertain")
        for table in (tables.shipments, tables.inventory_fulfillment, tables.production_records, tables.order_lines, tables.orders):
            connection.execute(delete(table).where(table.c.ingestion_run_id == run_id))
        for table in (tables.customers, tables.products, tables.suppliers, tables.plants, tables.warehouses, tables.carriers, tables.vehicles):
            connection.execute(delete(table).where(table.c.first_seen_run_id == run_id))
        connection.execute(delete(tables.data_quality_events).where(tables.data_quality_events.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.quarantined_records).where(tables.quarantined_records.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.etl_checkpoints).where(tables.etl_checkpoints.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_runs).where(tables.ingestion_runs.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_files).where(tables.ingestion_files.c.file_id == file_id))
