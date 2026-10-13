from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
from typing import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, insert, select

from supply_chain_analytics.database import tables
from supply_chain_analytics.database.connection import create_database_engine
from supply_chain_analytics.kpi import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIContractError,
    KPIService,
    TrendInterval,
)
from supply_chain_analytics.kpi.queries import (
    delivery_view,
    freight_view,
    inventory_view,
    production_view,
)
from tests.integration._database import require_integration_database


def _d(value: str) -> Decimal:
    return Decimal(value)


@pytest.fixture(scope="module")
def kpi_engine() -> Iterator[Engine]:
    engine = create_database_engine()
    require_integration_database(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def kpi_connection(kpi_engine: Engine) -> Iterator[Connection]:
    with kpi_engine.connect() as connection:
        transaction = connection.begin()
        _insert_fixture(connection)
        try:
            yield connection
        finally:
            transaction.rollback()


def _insert_fixture(connection: Connection) -> None:
    token = uuid4().hex[:12]
    run_id, file_id = uuid4(), uuid4()
    connection.execute(
        insert(tables.ingestion_files).values(
            file_id=file_id,
            checksum_sha256=hashlib.sha256(token.encode()).hexdigest(),
            original_filename=f"m6-{token}.csv",
            archived_path=f"archive/m6-{token}.csv",
            file_size_bytes=1,
            source_type="test",
        )
    )
    connection.execute(
        insert(tables.ingestion_runs).values(
            ingestion_run_id=run_id,
            file_id=file_id,
            source_type="test",
            source_identifier=f"m6:{token}",
            original_filename=f"m6-{token}.csv",
            status="ANALYTICS_READY",
        )
    )
    ids = {
        "customer": f"M6-C-{token}",
        "product": f"M6-P-{token}",
        "supplier": f"M6-S-{token}",
        "plant1": f"M6-PL1-{token}",
        "plant2": f"M6-PL2-{token}",
        "warehouse": f"M6-W-{token}",
        "carrier1": f"M6-CAR1-{token}",
        "carrier2": f"M6-CAR2-{token}",
        "vehicle1": f"M6-V1-{token}",
        "vehicle2": f"M6-V2-{token}",
    }
    masters = (
        (tables.customers, {"customer_id": ids["customer"], "customer_name": "M6 Customer"}),
        (tables.products, {"product_id": ids["product"], "product_name": "M6 Product", "product_category": "M6 Category", "default_unit_weight_kg": 2}),
        (tables.suppliers, {"supplier_id": ids["supplier"], "supplier_name": "M6 Supplier"}),
        (tables.plants, {"plant_id": ids["plant1"], "plant_city": "Pune"}),
        (tables.plants, {"plant_id": ids["plant2"], "plant_city": "Nashik"}),
        (tables.warehouses, {"warehouse_id": ids["warehouse"], "warehouse_city": "Pune"}),
        (tables.carriers, {"carrier_id": ids["carrier1"], "carrier_name": "Carrier 1"}),
        (tables.carriers, {"carrier_id": ids["carrier2"], "carrier_name": "Carrier 2"}),
        (tables.vehicles, {"vehicle_id": ids["vehicle1"], "vehicle_type": "Mini Truck", "vehicle_capacity_kg": 100}),
        (tables.vehicles, {"vehicle_id": ids["vehicle2"], "vehicle_type": "Medium Truck", "vehicle_capacity_kg": 200}),
    )
    for table, values in masters:
        connection.execute(
            insert(table).values(
                **values, first_seen_run_id=run_id, last_seen_run_id=run_id
            )
        )

    lines: dict[str, str] = {}
    for number in range(1, 8):
        order_id = f"M6-O{number}-{token}"
        line_id = f"M6-L{number}-{token}"
        lines[f"L{number}"] = line_id
        connection.execute(
            insert(tables.orders).values(
                order_id=order_id,
                customer_id=ids["customer"],
                order_date=date(2026, 1, 9 if number == 7 else 10),
                order_status="Completed",
                ingestion_run_id=run_id,
            )
        )
        connection.execute(
            insert(tables.order_lines).values(
                order_line_id=line_id,
                order_id=order_id,
                product_id=ids["product"],
                supplier_id=ids["supplier"],
                ordered_quantity=10,
                unit_price=10,
                order_value=100,
                unit_weight_kg=0 if number == 7 else 2,
                total_weight_kg=0 if number == 7 else 20,
                ingestion_run_id=run_id,
            )
        )

    production = (
        ("P1", lines["L1"], ids["plant1"], 100, 90, 9, 0, date(2026, 1, 10), date(2026, 1, 10)),
        ("P2", lines["L2"], ids["plant1"], 300, 240, 24, 60, date(2026, 1, 10), date(2026, 1, 11)),
        ("P3", lines["L3"], ids["plant2"], 0, 50, 5, 30, date(2026, 1, 10), date(2026, 1, 10)),
        ("P4", lines["L4"], ids["plant2"], 200, 0, 0, 120, date(2026, 1, 10), None),
    )
    for key, line_id, plant_id, planned, actual, defective, downtime, planned_date, actual_date in production:
        connection.execute(
            insert(tables.production_records).values(
                production_order_id=f"M6-{key}-{token}",
                order_line_id=line_id,
                plant_id=plant_id,
                planned_production_qty=planned,
                actual_production_qty=actual,
                planned_start_date=date(2026, 1, 8),
                actual_start_date=date(2026, 1, 8),
                planned_completion_date=planned_date,
                actual_completion_date=actual_date,
                defective_quantity=defective,
                downtime_minutes=downtime,
                ingestion_run_id=run_id,
            )
        )

    inventory = (
        (lines["L1"], 5, 10, True),
        (lines["L2"], 10, 10, False),
        (lines["L3"], 12, 10, False),
        (lines["L4"], 0, 1, True),
    )
    for line_id, closing, reorder, stockout in inventory:
        connection.execute(
            insert(tables.inventory_fulfillment).values(
                order_line_id=line_id,
                warehouse_id=ids["warehouse"],
                opening_stock=closing + 10,
                received_quantity=0,
                available_stock=closing + 10,
                dispatched_quantity=10,
                closing_stock=closing,
                reorder_level=reorder,
                stockout_flag=stockout,
                ingestion_run_id=run_id,
            )
        )

    shipments = [
        ("S1", "L1", "carrier1", "vehicle1", 10, 10, 0, 100, 10, 20, 0, 8, 10, 10),
        ("S2", "L2", "carrier2", "vehicle2", 10, 8, 2, 200, None, 30, 1, 8, 10, 11),
        ("S31", "L3", "carrier1", "vehicle1", 4, 4, 0, 40, 8, 18, 0, 8, 10, 9),
        ("S32", "L3", "carrier2", "vehicle2", 6, 6, 0, 60, 9, 19, 0, 8, 10, 10),
        ("S41", "L4", "carrier1", "vehicle1", 5, 5, 0, 50, 7, 17, 0, 8, 10, 9),
        ("S42", "L4", "carrier2", "vehicle2", 5, 5, 1, 50, 11, 21, 1, 8, 10, 11),
        ("S51", "L5", "carrier1", "vehicle1", 5, 5, 0, 50, 6, 16, 0, 8, 10, 10),
        ("S52", "L5", "carrier2", "vehicle2", 5, 5, 0, 50, 6, 16, 0, 8, 11, 10),
        ("S6", "L6", "carrier2", "vehicle2", 10, 10, 0, 100, None, None, None, 8, 10, None),
        ("S7", "L7", "carrier2", "vehicle2", 10, 10, 0, 100, 5, 15, 0, 7, 9, 9),
    ]
    for key, line_key, carrier_key, vehicle_key, shipped, delivered, damaged, cost, transit, turnaround, delay, pickup_day, promised_day, actual_day in shipments:
        connection.execute(
            insert(tables.shipments).values(
                shipment_id=f"M6-{key}-{token}",
                order_line_id=lines[line_key],
                carrier_id=ids[carrier_key],
                vehicle_id=ids[vehicle_key],
                origin="Pune",
                destination="Mumbai",
                distance_km=100,
                pickup_date=date(2026, 1, pickup_day),
                promised_delivery_date=date(2026, 1, promised_day),
                actual_delivery_date=(date(2026, 1, actual_day) if actual_day else None),
                shipped_quantity=shipped,
                delivered_quantity=delivered,
                damaged_quantity=damaged,
                shipment_status="Delivered",
                freight_cost=cost,
                transit_time_hours=transit,
                turnaround_time_hours=turnaround,
                delivery_delay_days=delay,
                ingestion_run_id=run_id,
            )
        )
    connection.info["m6_ids"] = ids
    connection.info["m6_run_id"] = run_id


def _by_key(bundle) -> dict[str, object]:
    return {item.key: item for item in bundle.results}


def test_view_grains_are_unique_and_delivery_safely_rolls_up_splits(kpi_connection: Connection) -> None:
    for view, key in (
        (production_view, production_view.c.production_order_id),
        (inventory_view, inventory_view.c.order_line_id),
        (delivery_view, delivery_view.c.order_line_id),
        (freight_view, freight_view.c.shipment_id),
    ):
        rows = kpi_connection.execute(select(key)).scalars().all()
        assert len(rows) == len(set(rows))
    split = kpi_connection.execute(
        select(delivery_view).where(delivery_view.c.order_line_id.like("M6-L3-%"))
    ).mappings().one()
    assert split["shipment_count"] == 2
    assert split["delivered_quantity_total"] == 10
    assert split["line_on_time"] is True
    assert split["line_in_full"] is True
    assert split["line_otif"] is True


def test_service_kpis_exclusions_and_split_shipments(kpi_connection: Connection) -> None:
    results = _by_key(KPIService(kpi_connection).get_delivery_freight_kpis())
    assert results["otif_pct"].value == _d("60")
    assert results["otif_pct"].numerator == 3
    assert results["otif_pct"].denominator == 5
    assert results["otif_pct"].excluded_rows == 2
    assert results["on_time_delivery_pct"].value == _d("60")
    assert results["in_full_pct"].numerator == 6
    assert results["in_full_pct"].denominator == 7


def test_service_date_filter_and_previous_period_comparison(kpi_connection: Connection) -> None:
    filters = AnalyticsFilters(start_date=date(2026, 1, 10), end_date=date(2026, 1, 10))
    result = _by_key(KPIService(kpi_connection).get_delivery_freight_kpis(filters))["otif_pct"]
    assert result.value == _d("50")
    assert result.date_unscoped_rows == 1
    assert result.comparison_value == _d("100")
    assert result.absolute_change == _d("-50")
    assert result.percentage_change == _d("-50")


def test_zero_denominators_and_null_comparison(kpi_connection: Connection) -> None:
    filters = AnalyticsFilters(
        start_date=date(2026, 2, 1), end_date=date(2026, 2, 1)
    )
    results = _by_key(KPIService(kpi_connection).get_delivery_freight_kpis(filters))
    for key in ("otif_pct", "damage_pct", "freight_cost_per_kg", "vehicle_utilization_pct"):
        assert results[key].value is None
        assert results[key].denominator in {None, 0}
    assert results["otif_pct"].comparison_value is None
    assert results["otif_pct"].absolute_change is None
    assert results["otif_pct"].percentage_change is None


def test_carrier_filter_uses_complete_line_outcome(kpi_connection: Connection) -> None:
    carrier = kpi_connection.info["m6_ids"]["carrier1"]
    result = _by_key(
        KPIService(kpi_connection).get_delivery_freight_kpis(
            AnalyticsFilters(carrier_ids=(carrier,))
        )
    )["in_full_pct"]
    assert result.numerator == 4
    assert result.denominator == 4


def test_manufacturing_weighted_formulas_and_schedule(kpi_connection: Connection) -> None:
    results = _by_key(KPIService(kpi_connection).get_manufacturing_kpis())
    assert results["production_attainment_pct"].value == _d("55")
    assert results["production_attainment_pct"].numerator == 330
    assert results["production_attainment_pct"].denominator == 600
    assert results["schedule_adherence_pct"].numerator == 2
    assert results["schedule_adherence_pct"].denominator == 3
    assert results["good_yield_pct"].value == _d("90")
    assert results["defect_rate_pct"].value == _d("10")
    assert results["good_yield_pct"].value + results["defect_rate_pct"].value == 100
    assert results["downtime_total"].value == 210
    assert results["downtime_average"].value == _d("52.5")


def test_ordinary_metric_comparison_and_previous_zero(kpi_connection: Connection) -> None:
    service = KPIService(kpi_connection)
    filters = AnalyticsFilters(
        start_date=date(2026, 1, 11),
        end_date=date(2026, 1, 11),
        plant_ids=(kpi_connection.info["m6_ids"]["plant1"],),
    )
    downtime = _by_key(service.get_manufacturing_kpis(filters))["downtime_total"]
    assert downtime.value == 60
    assert downtime.comparison_value == 0
    assert downtime.absolute_change == 60
    assert downtime.percentage_change is None


def test_inventory_stockout_reorder_and_proxy_date(kpi_connection: Connection) -> None:
    results = _by_key(KPIService(kpi_connection).get_inventory_kpis())
    assert results["stockout_rate_pct"].value == _d("50")
    assert results["reorder_breach_count"].value == 2
    assert results["reorder_breach_pct"].value == _d("50")
    assert results["stockout_rate_pct"].date_basis == "order_date_proxy"


def test_supported_global_filters_apply_to_their_domains(kpi_connection: Connection) -> None:
    service = KPIService(kpi_connection)
    ids = kpi_connection.info["m6_ids"]
    manufacturing = _by_key(
        service.get_manufacturing_kpis(AnalyticsFilters(plant_ids=(ids["plant1"],)))
    )
    assert manufacturing["production_attainment_pct"].value == _d("82.5")
    inventory = _by_key(
        service.get_inventory_kpis(AnalyticsFilters(warehouse_ids=(ids["warehouse"],)))
    )
    assert inventory["stockout_rate_pct"].value == _d("50")
    service_results = _by_key(
        service.get_delivery_freight_kpis(
            AnalyticsFilters(
                customer_ids=(ids["customer"],),
                product_categories=("M6 Category",),
            )
        )
    )
    assert service_results["otif_pct"].value == _d("60")
    empty_inventory = _by_key(
        service.get_inventory_kpis(
            AnalyticsFilters(
                start_date=date(2026, 1, 9), end_date=date(2026, 1, 9)
            )
        )
    )
    assert empty_inventory["stockout_rate_pct"].value is None
    assert empty_inventory["stockout_rate_pct"].denominator == 0


def test_freight_weighted_formulas_and_neutral_units(kpi_connection: Connection) -> None:
    carrier = kpi_connection.info["m6_ids"]["carrier1"]
    results = _by_key(
        KPIService(kpi_connection).get_delivery_freight_kpis(
            AnalyticsFilters(carrier_ids=(carrier,))
        )
    )
    assert results["average_transit_time"].value == _d("7.75")
    assert results["average_delivery_delay"].value == 0
    assert results["total_freight_cost"].value == 240
    assert results["average_freight_cost"].value == 60
    assert results["freight_cost_per_kg"].value == 5
    assert results["vehicle_utilization_pct"].value == 12
    assert results["total_freight_cost"].unit == "currency"
    assert results["freight_cost_per_kg"].unit == "currency/kg"

    carrier2 = kpi_connection.info["m6_ids"]["carrier2"]
    carrier2_results = _by_key(
        KPIService(kpi_connection).get_delivery_freight_kpis(
            AnalyticsFilters(carrier_ids=(carrier2,))
        )
    )
    assert carrier2_results["freight_cost_per_kg"].eligible_rows == 5
    assert carrier2_results["freight_cost_per_kg"].excluded_rows == 1
    assert carrier2_results["vehicle_utilization_pct"].eligible_rows == 6


def test_filter_and_breakdown_allowlists(kpi_connection: Connection) -> None:
    service = KPIService(kpi_connection)
    with pytest.raises(KPIContractError, match="warehouse_ids"):
        service.get_manufacturing_kpis(AnalyticsFilters(warehouse_ids=("W",)))
    with pytest.raises(KPIContractError, match="carrier breakdown is unsupported"):
        service.get_kpi_breakdown("otif_pct", BreakdownDimension.CARRIER)
    carrier_breakdown = service.get_freight_by_carrier()
    assert len(carrier_breakdown) == 2
    assert sum(item.result.value for item in carrier_breakdown) == 800


def test_week_month_trends_reconcile_with_headlines(kpi_connection: Connection) -> None:
    service = KPIService(kpi_connection)
    filters = AnalyticsFilters(
        start_date=date(2026, 1, 1), end_date=date(2026, 1, 31)
    )
    otif = service.get_otif_trend(filters, TrendInterval.WEEK)
    headline = _by_key(service.get_delivery_freight_kpis(filters))["otif_pct"]
    assert sum(point.numerator for point in otif) == headline.numerator
    assert sum(point.denominator for point in otif) == headline.denominator
    production = service.get_production_trend(filters, TrendInterval.MONTH)
    attainment = _by_key(service.get_manufacturing_kpis(filters))["production_attainment_pct"]
    assert sum(point.numerator for point in production) == attainment.numerator
    assert sum(point.denominator for point in production) == attainment.denominator


def test_kpi_reads_do_not_change_run_state(kpi_connection: Connection) -> None:
    run_id = kpi_connection.info["m6_run_id"]
    before = kpi_connection.scalar(
        select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        )
    )
    KPIService(kpi_connection).get_executive_kpis()
    after = kpi_connection.scalar(
        select(tables.ingestion_runs.c.status).where(
            tables.ingestion_runs.c.ingestion_run_id == run_id
        )
    )
    assert before == after == "ANALYTICS_READY"
