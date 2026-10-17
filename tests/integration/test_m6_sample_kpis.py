from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import pandas as pd
import pytest
from sqlalchemy import delete, func, insert, select

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLRepository
from supply_chain_analytics.kpi import AnalyticsFilters, KPIService, TrendInterval
from supply_chain_analytics.loading import DataLoader
from tests.integration._database import require_integration_database


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = PROJECT_ROOT / "data/sample/manufacturing_supply_chain_100k.csv"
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
NUMERIC_TOLERANCE = Decimal("0.000001")


def _decimal(value) -> Decimal | None:
    if value is None or pd.isna(value):
        return None
    return Decimal(str(value))


def _ratio(numerator, denominator, *, percent: bool = True) -> Decimal | None:
    numerator_value = _decimal(numerator)
    denominator_value = _decimal(denominator)
    if denominator_value in {None, Decimal(0)}:
        return None
    result = numerator_value / denominator_value
    return result * Decimal(100) if percent else result


def _assert_numeric_close(actual, expected) -> None:
    if actual is None or expected is None:
        assert actual is expected
        return
    assert abs(Decimal(actual) - Decimal(expected)) <= NUMERIC_TOLERANCE


def test_numeric_tolerance_accepts_oracle_residue_and_rejects_material_difference() -> None:
    _assert_numeric_close(Decimal("154043310.630"), Decimal("154043310.63000003"))
    with pytest.raises(AssertionError):
        _assert_numeric_close(Decimal("154043310.630"), Decimal("154043310.630002"))


def _expected(frame: pd.DataFrame) -> dict[str, tuple[Decimal | None, Decimal | None, Decimal | None, int, int]]:
    expected: dict[str, tuple[Decimal | None, Decimal | None, Decimal | None, int, int]] = {}

    production = frame.drop_duplicates(subset=["production_order_id"])
    inventory = frame.drop_duplicates(subset=["order_line_id"])

    grouped = frame.groupby("order_line_id", sort=False, dropna=False)
    service = grouped.agg(
        ordered_quantity=("ordered_quantity", "first"),
        shipment_count=("shipment_id", "size"),
        delivered_count=("delivered_quantity", "count"),
        delivered_total=("delivered_quantity", "sum"),
        promise_count=("promised_delivery_date", "count"),
        promise_distinct=("promised_delivery_date", lambda values: values.nunique(dropna=True)),
        promised=("promised_delivery_date", "min"),
        actual_count=("actual_delivery_date", "count"),
        final_actual=("actual_delivery_date", "max"),
    )
    in_full_eligible = service["delivered_count"].eq(service["shipment_count"])
    in_full = service["delivered_total"].ge(service["ordered_quantity"])
    on_time_eligible = (
        service["promise_count"].eq(service["shipment_count"])
        & service["promise_distinct"].eq(1)
        & service["actual_count"].eq(service["shipment_count"])
    )
    on_time = service["final_actual"].le(service["promised"])
    otif_eligible = in_full_eligible & on_time_eligible
    for key, eligibility, passed in (
        ("on_time_delivery_pct", on_time_eligible, on_time),
        ("in_full_pct", in_full_eligible, in_full),
        ("otif_pct", otif_eligible, on_time & in_full),
    ):
        numerator = int((eligibility & passed).sum())
        denominator = int(eligibility.sum())
        expected[key] = (_ratio(numerator, denominator), Decimal(numerator), Decimal(denominator), denominator, len(service) - denominator)

    attainment = production["planned_production_qty"].gt(0)
    actual_total = production.loc[attainment, "actual_production_qty"].sum()
    planned_total = production.loc[attainment, "planned_production_qty"].sum()
    expected["production_attainment_pct"] = (_ratio(actual_total, planned_total), _decimal(actual_total), _decimal(planned_total), int(attainment.sum()), int((~attainment).sum()))
    schedule = production["planned_completion_date"].notna() & production["actual_completion_date"].notna()
    adherent = schedule & production["actual_completion_date"].le(production["planned_completion_date"])
    expected["schedule_adherence_pct"] = (_ratio(adherent.sum(), schedule.sum()), _decimal(adherent.sum()), _decimal(schedule.sum()), int(schedule.sum()), int((~schedule).sum()))
    yield_eligible = production["actual_production_qty"].gt(0)
    actual = production.loc[yield_eligible, "actual_production_qty"].sum()
    defects = production.loc[yield_eligible, "defective_quantity"].sum()
    good = actual - defects
    expected["good_yield_pct"] = (_ratio(good, actual), _decimal(good), _decimal(actual), int(yield_eligible.sum()), int((~yield_eligible).sum()))
    expected["defect_rate_pct"] = (_ratio(defects, actual), _decimal(defects), _decimal(actual), int(yield_eligible.sum()), int((~yield_eligible).sum()))
    downtime = production["downtime_minutes"].dropna()
    expected["downtime_total"] = (_decimal(downtime.sum()), _decimal(downtime.sum()), None, len(downtime), len(production) - len(downtime))
    expected["downtime_average"] = (_decimal(downtime.mean()), _decimal(downtime.sum()), _decimal(len(downtime)), len(downtime), len(production) - len(downtime))

    stockout = inventory["stockout_flag"].notna()
    stockout_true = inventory.loc[stockout, "stockout_flag"].astype(bool).sum()
    expected["stockout_rate_pct"] = (_ratio(stockout_true, stockout.sum()), _decimal(stockout_true), _decimal(stockout.sum()), int(stockout.sum()), int((~stockout).sum()))
    reorder = inventory["closing_stock"].notna() & inventory["reorder_level"].notna()
    breached = reorder & inventory["closing_stock"].lt(inventory["reorder_level"])
    expected["reorder_breach_count"] = (_decimal(breached.sum()), _decimal(breached.sum()), _decimal(reorder.sum()), int(reorder.sum()), int((~reorder).sum()))
    expected["reorder_breach_pct"] = (_ratio(breached.sum(), reorder.sum()), _decimal(breached.sum()), _decimal(reorder.sum()), int(reorder.sum()), int((~reorder).sum()))

    for key, column in (
        ("average_transit_time", "transit_time_hours"),
        ("average_turnaround_time", "turnaround_time_hours"),
        ("average_delivery_delay", "delivery_delay_days"),
    ):
        values = frame[column].dropna()
        expected[key] = (_decimal(values.mean()), _decimal(values.sum()), _decimal(len(values)), len(values), len(frame) - len(values))
    damage = frame["shipped_quantity"].gt(0) & frame["damaged_quantity"].notna()
    damaged = frame.loc[damage, "damaged_quantity"].sum()
    shipped = frame.loc[damage, "shipped_quantity"].sum()
    expected["damage_pct"] = (_ratio(damaged, shipped), _decimal(damaged), _decimal(shipped), int(damage.sum()), int((~damage).sum()))
    cost = frame["freight_cost"].notna()
    total_cost = frame.loc[cost, "freight_cost"].sum()
    expected["total_freight_cost"] = (_decimal(total_cost), _decimal(total_cost), None, int(cost.sum()), int((~cost).sum()))
    expected["average_freight_cost"] = (_decimal(frame.loc[cost, "freight_cost"].mean()), _decimal(total_cost), _decimal(cost.sum()), int(cost.sum()), int((~cost).sum()))
    cost_weight = cost & frame["shipped_quantity"].gt(0) & frame["unit_weight_kg"].gt(0)
    weighted_cost = frame.loc[cost_weight, "freight_cost"].sum()
    shipped_weight = (frame.loc[cost_weight, "shipped_quantity"] * frame.loc[cost_weight, "unit_weight_kg"]).sum()
    expected["freight_cost_per_kg"] = (_ratio(weighted_cost, shipped_weight, percent=False), _decimal(weighted_cost), _decimal(shipped_weight), int(cost_weight.sum()), int((~cost_weight).sum()))
    utilization = frame["vehicle_capacity_kg"].gt(0) & frame["unit_weight_kg"].notna() & frame["shipped_quantity"].notna()
    used_weight = (frame.loc[utilization, "shipped_quantity"] * frame.loc[utilization, "unit_weight_kg"]).sum()
    capacity = frame.loc[utilization, "vehicle_capacity_kg"].sum()
    expected["vehicle_utilization_pct"] = (_ratio(used_weight, capacity), _decimal(used_weight), _decimal(capacity), int(utilization.sum()), int((~utilization).sum()))
    return expected


@pytest.mark.skipif(
    os.getenv("RUN_M6_100K") != "1",
    reason="explicit M4-to-M6 100k verification; set RUN_M6_100K=1",
)
def test_m4_to_m6_100k_kpis_independent_oracle_performance_state_and_cleanup() -> None:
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
            pytest.skip("M6 100k safety gate requires empty analytics tables")
        with engine.begin() as connection:
            connection.execute(insert(tables.ingestion_files).values(file_id=file_id, checksum_sha256=hashlib.sha256(run_id.bytes).hexdigest(), original_filename=SAMPLE.name, archived_path=SAMPLE.name, file_size_bytes=SAMPLE.stat().st_size, source_type="test"))
            connection.execute(insert(tables.ingestion_runs).values(ingestion_run_id=run_id, file_id=file_id, source_type="test", source_identifier=f"m6-100k:{run_id}", original_filename=SAMPLE.name, status="RECEIVED"))
        settings = Settings(_env_file=None, archive_folder=SAMPLE.parent, etl_max_quarantine_ratio=0.10)
        etl_result = ETLPipeline(settings, ETLRepository(engine)).run(run_id)
        DataLoader(engine).load(etl_result)
        expected = _expected(etl_result.accepted_dataframe)
        service = KPIService(engine)
        timings: dict[str, float] = {}
        bundles = {}
        for name, call in (
            ("executive", lambda: service.get_executive_kpis()),
            ("manufacturing", lambda: service.get_manufacturing_kpis()),
            ("inventory", lambda: service.get_inventory_kpis()),
            ("delivery_freight", lambda: service.get_delivery_freight_kpis()),
            ("otif_monthly", lambda: service.get_otif_trend(AnalyticsFilters(), TrendInterval.MONTH)),
            ("production_monthly", lambda: service.get_production_trend(AnalyticsFilters(), TrendInterval.MONTH)),
            ("freight_carrier", lambda: service.get_freight_by_carrier()),
        ):
            started = perf_counter()
            bundles[name] = call()
            timings[name] = perf_counter() - started
        actual = {item.key: item for item in bundles["executive"].results}
        assert set(actual) == set(expected)
        for key, (value, numerator, denominator, eligible, excluded) in expected.items():
            result = actual[key]
            if value is None:
                assert result.value is None
            else:
                assert abs(result.value - value) <= NUMERIC_TOLERANCE
            if numerator is not None:
                assert abs(Decimal(result.numerator) - numerator) <= NUMERIC_TOLERANCE
            _assert_numeric_close(result.denominator, denominator)
            assert result.eligible_rows == eligible
            assert result.excluded_rows == excluded
        with engine.connect() as connection:
            assert connection.scalar(select(tables.ingestion_runs.c.status).where(tables.ingestion_runs.c.ingestion_run_id == run_id)) == "ANALYTICS_READY"
        print({"headline_kpis": {key: str(result.value) for key, result in actual.items()}, "timings_seconds": timings, "combined_seconds": sum(timings.values())})
    finally:
        _cleanup(engine, run_id, file_id)
        if before:
            with engine.connect() as connection:
                after = {
                    table.fullname: int(connection.scalar(select(func.count()).select_from(table)) or 0)
                    for table in ANALYTICS_TABLES
                }
            assert after == before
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
                or run["source_identifier"] != f"m6-100k:{run_id}"
                or file["source_type"] != "test"
                or file["original_filename"] != SAMPLE.name
                or file["checksum_sha256"] != hashlib.sha256(run_id.bytes).hexdigest()
                or connection.scalar(select(func.count()).select_from(tables.ingestion_runs)
                                     .where(tables.ingestion_runs.c.file_id == file_id)) != 1):
            raise AssertionError("M6 cleanup ownership is uncertain")
        for table in (tables.shipments, tables.inventory_fulfillment, tables.production_records, tables.order_lines, tables.orders):
            connection.execute(delete(table).where(table.c.ingestion_run_id == run_id))
        for table in (tables.customers, tables.products, tables.suppliers, tables.plants, tables.warehouses, tables.carriers, tables.vehicles):
            connection.execute(delete(table).where(table.c.first_seen_run_id == run_id))
        connection.execute(delete(tables.data_quality_events).where(tables.data_quality_events.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.quarantined_records).where(tables.quarantined_records.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.etl_checkpoints).where(tables.etl_checkpoints.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_runs).where(tables.ingestion_runs.c.ingestion_run_id == run_id))
        connection.execute(delete(tables.ingestion_files).where(tables.ingestion_files.c.file_id == file_id))
