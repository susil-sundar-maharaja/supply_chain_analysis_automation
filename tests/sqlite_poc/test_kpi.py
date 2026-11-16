"""Focused S2-C contracts on disposable, isolated SQLite databases."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pytest

from supply_chain_analytics.etl import spool
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension, KPIContractError, TrendInterval
from supply_chain_analytics.sqlite_poc_kpi import SQLitePoCKPIService
from supply_chain_analytics.sqlite_poc_loader import PrototypeSource, SQLitePOCLoader
from supply_chain_analytics.sqlite_poc_schema import (
    connect_prototype, create_prototype_database, encode_scaled_decimal,
)


def _scaled(table: str, column: str, value: str) -> int:
    return encode_scaled_decimal(table, column, Decimal(value))


def _results(bundle):
    return {item.key: item for item in bundle.results}


@pytest.fixture
def kpi_database(tmp_path: Path) -> Path:
    database = tmp_path / "business.sqlite"
    db = create_prototype_database(database, scratch_path=tmp_path / "scratch.sqlite")
    run = str(uuid4())
    zero_hash = "0" * 64
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO prototype_runs VALUES
            (?, 'test.csv', 1, ?, 'test-v2', ?, ?, ?, '[]', 3, 3, 0, 0, 0)""",
            (run, zero_hash, zero_hash, zero_hash, zero_hash),
        )
        for table, id_column, identity, fields in (
            ("customers", "customer_id", "C1", "customer_name, customer_type"),
            ("products", "product_id", "P1", "product_name, product_category, default_unit_weight_kg"),
            ("suppliers", "supplier_id", "S1", "supplier_name, supplier_city, supplier_lead_time_days, supplier_rating"),
            ("plants", "plant_id", "PL1", "plant_city"),
            ("warehouses", "warehouse_id", "W1", "warehouse_city"),
            ("carriers", "carrier_id", "CAR1", "carrier_name"),
            ("vehicles", "vehicle_id", "V1", "vehicle_type, vehicle_capacity_kg"),
        ):
            values = {
                "customers": ("Customer", "Retail"),
                "products": ("Product", "Category", _scaled("products", "default_unit_weight_kg", "2")),
                "suppliers": ("Supplier", "Pune", 1, _scaled("suppliers", "supplier_rating", "4")),
                "plants": ("Pune",), "warehouses": ("Pune",),
                "carriers": ("Carrier",),
                "vehicles": ("Truck", _scaled("vehicles", "vehicle_capacity_kg", "100")),
            }[table]
            placeholders = ", ".join("?" for _ in values)
            db.execute(
                f"INSERT INTO {table} ({id_column}, {fields}, first_seen_run_id, last_seen_run_id) "
                f"VALUES (?, {placeholders}, ?, ?)",
                (identity, *values, run, run),
            )
        for number, day in ((1, 4), (2, 5), (3, 3)):
            db.execute(
                "INSERT INTO orders (order_id, customer_id, order_date, ingestion_run_id) VALUES (?, 'C1', ?, ?)",
                (f"O{number}", f"2026-01-{day:02}", run),
            )
            db.execute(
                """INSERT INTO order_lines
                (order_line_id, order_id, product_id, supplier_id, ordered_quantity,
                 unit_price, order_value, unit_weight_kg, total_weight_kg, ingestion_run_id)
                VALUES (?, ?, 'P1', 'S1', 10, ?, ?, ?, ?, ?)""",
                (f"L{number}", f"O{number}", _scaled("order_lines", "unit_price", "10"),
                 _scaled("order_lines", "order_value", "100"),
                 _scaled("order_lines", "unit_weight_kg", "2"),
                 _scaled("order_lines", "total_weight_kg", "20"), run),
            )
        for number, planned, actual, defects, downtime, planned_day, actual_day in (
            (1, 100, 90, 9, 30, "2026-01-04", "2026-01-04"),
            (2, 100, 80, 8, 60, "2026-01-05", "2026-01-06"),
            (3, 0, 0, 0, 0, "2026-01-03", None),
        ):
            db.execute(
                """INSERT INTO production_records
                (production_order_id, order_line_id, plant_id, planned_production_qty,
                 actual_production_qty, planned_completion_date, actual_completion_date,
                 defective_quantity, downtime_minutes, ingestion_run_id)
                VALUES (?, ?, 'PL1', ?, ?, ?, ?, ?, ?, ?)""",
                (f"PR{number}", f"L{number}", planned, actual, planned_day, actual_day,
                 defects, downtime, run),
            )
        for number, closing, level, stockout in ((1, 5, 10, 1), (2, 10, 10, 0)):
            db.execute(
                """INSERT INTO inventory_fulfillment
                (order_line_id, warehouse_id, opening_stock, received_quantity,
                 available_stock, dispatched_quantity, closing_stock, reorder_level,
                 stockout_flag, ingestion_run_id)
                VALUES (?, 'W1', ?, 0, ?, 10, ?, ?, ?, ?)""",
                (f"L{number}", closing + 10, closing + 10, closing, level, stockout, run),
            )
        for shipment, line, quantity, cost, transit, turnaround, delay, promised, actual in (
            ("SH1", "L1", 10, "100.01", "10", "20", 0, "2026-01-04", "2026-01-04"),
            ("SH2A", "L2", 4, "40.02", "8", "18", 0, "2026-01-05", "2026-01-05"),
            ("SH2B", "L2", 6, "60.03", "12", "22", 1, "2026-01-05", "2026-01-06"),
        ):
            db.execute(
                """INSERT INTO shipments
                (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination,
                 distance_km, pickup_date, promised_delivery_date, actual_delivery_date,
                 shipped_quantity, delivered_quantity, damaged_quantity, freight_cost,
                 transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
                VALUES (?, ?, 'CAR1', 'V1', 'Pune', 'Mumbai', ?, '2026-01-04', ?, ?,
                        ?, ?, 0, ?, ?, ?, ?, ?)""",
                (shipment, line, _scaled("shipments", "distance_km", "100"), promised, actual,
                 quantity, quantity, _scaled("shipments", "freight_cost", cost),
                 _scaled("shipments", "transit_time_hours", transit),
                 _scaled("shipments", "turnaround_time_hours", turnaround), delay, run),
            )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()
    return database


def test_all_20_hand_calculated_values_and_denominators(kpi_database: Path) -> None:
    service = SQLitePoCKPIService(kpi_database)
    bundle = service.get_executive_kpis()
    assert len(bundle.results) == 20
    results = _results(bundle)
    expected = {
        "otif_pct": (Decimal(50), 1, 2),
        "on_time_delivery_pct": (Decimal(50), 1, 2),
        "in_full_pct": (Decimal(100), 2, 2),
        "production_attainment_pct": (Decimal(85), 170, 200),
        "schedule_adherence_pct": (Decimal(50), 1, 2),
        "defect_rate_pct": (Decimal(10), 17, 170),
        "good_yield_pct": (Decimal(90), 153, 170),
        "downtime_total": (Decimal(90), 90, None),
        "downtime_average": (Decimal(30), 90, 3),
        "stockout_rate_pct": (Decimal(50), 1, 2),
        "reorder_breach_count": (Decimal(1), 1, 2),
        "reorder_breach_pct": (Decimal(50), 1, 2),
        "average_transit_time": (Decimal(10), Decimal(30), 3),
        "average_turnaround_time": (Decimal(20), Decimal(60), 3),
        "average_delivery_delay": (Decimal(1) / 3, 1, 3),
        "damage_pct": (Decimal(0), 0, 20),
        "total_freight_cost": (Decimal("200.06"), Decimal("200.06"), None),
        "average_freight_cost": (Decimal("200.06") / 3, Decimal("200.06"), 3),
        "freight_cost_per_kg": (Decimal("5.0015"), Decimal("200.06"), Decimal(40)),
        "vehicle_utilization_pct": (Decimal(40) / 3, Decimal(40), Decimal(300)),
    }
    assert set(results) == set(expected)
    for key, (value, numerator, denominator) in expected.items():
        item = results[key]
        assert (item.value, item.numerator, item.denominator) == (value, numerator, denominator), key
        assert item.date_basis and item.label and item.unit
    assert results["otif_pct"].eligible_rows == 2
    assert results["otif_pct"].excluded_rows == 1
    assert results["production_attainment_pct"].excluded_rows == 1
    assert results["downtime_total"].eligible_rows == 3
    assert results["total_freight_cost"].unit == "currency"
    assert {key: item.eligible_rows for key, item in results.items()} == {
        "otif_pct": 2, "on_time_delivery_pct": 2, "in_full_pct": 2,
        "production_attainment_pct": 2, "schedule_adherence_pct": 2,
        "defect_rate_pct": 2, "good_yield_pct": 2, "downtime_total": 3,
        "downtime_average": 3, "stockout_rate_pct": 2,
        "reorder_breach_count": 2, "reorder_breach_pct": 2,
        "average_transit_time": 3, "average_turnaround_time": 3,
        "average_delivery_delay": 3, "damage_pct": 3,
        "total_freight_cost": 3, "average_freight_cost": 3,
        "freight_cost_per_kg": 3, "vehicle_utilization_pct": 3,
    }


def test_split_line_grain_and_carrier_exists_filter(kpi_database: Path) -> None:
    service = SQLitePoCKPIService(kpi_database)
    results = _results(service.get_delivery_freight_kpis(AnalyticsFilters(carrier_ids=("CAR1",))))
    assert results["otif_pct"].denominator == 2
    assert results["in_full_pct"].numerator == 2
    db = connect_prototype(kpi_database)
    try:
        assert db.execute("SELECT COUNT(*) FROM vw_delivery_performance").fetchone() == (3,)
        assert db.execute("SELECT shipment_count, delivered_quantity_total FROM vw_delivery_performance WHERE order_line_id = 'L2'").fetchone() == (2, 10)
    finally:
        db.close()


def test_large_fixed_scale_cost_sum_stays_exact(kpi_database: Path) -> None:
    db = connect_prototype(kpi_database)
    try:
        db.execute(
            "UPDATE shipments SET freight_cost = ? WHERE shipment_id = 'SH1'",
            (_scaled("shipments", "freight_cost", "9999999999999999.99"),),
        )
    finally:
        db.close()
    result = _results(SQLitePoCKPIService(kpi_database).get_delivery_freight_kpis())["total_freight_cost"]
    assert result.value == Decimal("10000000000000100.04")
    assert result.numerator == Decimal("10000000000000100.04")


def test_inclusive_dates_equal_length_previous_period_and_date_basis(kpi_database: Path) -> None:
    service = SQLitePoCKPIService(kpi_database)
    filters = AnalyticsFilters(start_date=date(2026, 1, 5), end_date=date(2026, 1, 5))
    otif = _results(service.get_delivery_freight_kpis(filters))["otif_pct"]
    assert (otif.value, otif.comparison_value, otif.absolute_change, otif.percentage_change) == (
        Decimal(0), Decimal(100), Decimal(-100), Decimal(-100)
    )
    assert otif.date_unscoped_rows == 1
    assert (otif.period_start, otif.period_end, otif.date_basis) == (
        date(2026, 1, 5), date(2026, 1, 5), "promised_delivery_date"
    )
    inventory = _results(service.get_inventory_kpis(filters))["stockout_rate_pct"]
    assert inventory.value == 0 and inventory.comparison_value == 100
    assert inventory.date_basis == "order_date_proxy"


def test_null_zero_denominator_and_missing_dates(kpi_database: Path) -> None:
    service = SQLitePoCKPIService(kpi_database)
    filters = AnalyticsFilters(start_date=date(2026, 2, 1), end_date=date(2026, 2, 1))
    for key, item in _results(service.get_executive_kpis(filters)).items():
        if key in {"reorder_breach_count"}:
            assert item.value == 0
            assert item.comparison_value == 0
        else:
            assert item.value is None, key
            assert item.comparison_value is None
        assert item.eligible_rows == 0 and item.excluded_rows == 0
    manufacturing = _results(service.get_manufacturing_kpis(
        AnalyticsFilters(start_date=date(2026, 1, 3), end_date=date(2026, 1, 3))
    ))
    assert manufacturing["production_attainment_pct"].value is None
    assert manufacturing["schedule_adherence_pct"].excluded_rows == 1
    assert manufacturing["production_attainment_pct"].date_unscoped_rows == 1


def test_business_filters_and_breakdown_allowlists(kpi_database: Path) -> None:
    service = SQLitePoCKPIService(kpi_database)
    filters = AnalyticsFilters(customer_ids=("C1",), product_categories=("Category",))
    assert _results(service.get_executive_kpis(filters))["otif_pct"].value == 50
    assert _results(service.get_manufacturing_kpis(AnalyticsFilters(plant_ids=("PL1",))))["good_yield_pct"].value == 90
    assert _results(service.get_inventory_kpis(AnalyticsFilters(warehouse_ids=("W1",))))["reorder_breach_count"].value == 1
    assert service.get_stockout_by_warehouse()[0].dimension_value == "W1"
    assert service.get_freight_by_carrier()[0].result.value == Decimal("200.06")
    with pytest.raises(KPIContractError, match="warehouse_ids"):
        service.get_manufacturing_kpis(AnalyticsFilters(warehouse_ids=("W1",)))
    with pytest.raises(KPIContractError, match="carrier breakdown is unsupported"):
        service.get_kpi_breakdown("otif_pct", BreakdownDimension.CARRIER)
    with pytest.raises(KPIContractError, match="dimension must be"):
        service.get_kpi_breakdown("otif_pct", "customer")


def test_trends_and_breakdowns_reconcile_without_split_multiplication(kpi_database: Path) -> None:
    service = SQLitePoCKPIService(kpi_database)
    filters = AnalyticsFilters(start_date=date(2026, 1, 1), end_date=date(2026, 1, 31))
    trend = service.get_otif_trend(filters, TrendInterval.WEEK)
    assert [point.period_start for point in trend] == [date(2025, 12, 29), date(2026, 1, 5)]
    headline = _results(service.get_delivery_freight_kpis(filters))["otif_pct"]
    assert sum(point.numerator for point in trend) == headline.numerator
    assert sum(point.denominator for point in trend) == headline.denominator
    production = service.get_production_trend(filters, TrendInterval.MONTH)
    attainment = _results(service.get_manufacturing_kpis(filters))["production_attainment_pct"]
    assert len(production) == 1
    assert production[0].numerator == attainment.numerator
    assert production[0].denominator == attainment.denominator
    for key in _results(service.get_executive_kpis()):
        domain_dimension = BreakdownDimension.PLANT if key in {
            "production_attainment_pct", "schedule_adherence_pct", "defect_rate_pct",
            "good_yield_pct", "downtime_total", "downtime_average",
        } else BreakdownDimension.WAREHOUSE if key in {
            "stockout_rate_pct", "reorder_breach_count", "reorder_breach_pct",
        } else BreakdownDimension.CUSTOMER
        assert service.get_kpi_breakdown(key, domain_dimension)


def test_cursor_pages_are_bounded_and_empty_database_is_supported(kpi_database: Path, tmp_path: Path, monkeypatch) -> None:
    import supply_chain_analytics.sqlite_poc_kpi as module

    monkeypatch.setattr(module, "PAGE_ROWS", 1)
    assert len(SQLitePoCKPIService(kpi_database).get_executive_kpis().results) == 20
    empty = tmp_path / "empty.sqlite"
    create_prototype_database(empty, scratch_path=tmp_path / "other-scratch.sqlite").close()
    results = _results(SQLitePoCKPIService(empty).get_executive_kpis())
    assert len(results) == 20
    assert all(result.eligible_rows == 0 for result in results.values())
    assert results["otif_pct"].numerator == 0 and results["otif_pct"].denominator == 0
    assert results["total_freight_cost"].value is None


def test_service_reads_data_loaded_by_s2_b(tmp_path: Path, monkeypatch) -> None:
    # This functional fixture mirrors S2-B's isolated scratch setup; spool ACL tests remain separate.
    monkeypatch.setattr(spool, "_prepare_root", lambda root: (Path(root).mkdir(exist_ok=True), Path(root))[1])
    monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
    monkeypatch.setattr(spool, "_verify_ntfs", lambda path: None)
    database, archive, scratch = tmp_path / "prototype.sqlite", tmp_path / "archive", tmp_path / "scratch"
    archive.mkdir()
    create_prototype_database(database, scratch_path=scratch / "dq.sqlite").close()
    sample = Path(__file__).resolve().parents[2] / "data/sample/manufacturing_supply_chain_100k.csv"
    if not sample.exists():
        fallback = Path("/home/susil/Projects/supply_chain_analysis_automation/data/sample/manufacturing_supply_chain_100k.csv")
        if fallback.exists():
            sample = fallback
    raw = pd.read_csv(sample, nrows=1, dtype="string", keep_default_na=False, na_filter=False)
    source_file = archive / "one.csv"
    raw.to_csv(source_file, index=False)
    payload = source_file.read_bytes()
    source = PrototypeSource(source_file.name, hashlib.sha256(payload).hexdigest(), len(payload))
    outcome = SQLitePOCLoader(database, archive, scratch, source_chunk_rows=1).load(uuid4(), source)
    assert outcome.reconciliation.accepted_rows == 1
    results = _results(SQLitePoCKPIService(database).get_executive_kpis())
    assert len(results) == 20
    assert results["otif_pct"].eligible_rows == 1
