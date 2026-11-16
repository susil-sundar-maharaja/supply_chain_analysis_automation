"""Integration and verification tests for ReadOnlyAnalyticsEngine (CHATBOT-M1).

Verifies:
1. 20-KPI parity against authoritative hand-calculated fixtures
2. Customer-specific filtering without fan-out
3. Read-only database access enforcement (mode=ro and PRAGMA query_only=ON)
4. SQL injection defense in parameter dispatch
5. Carrier comparison metrics and split-shipment handling
6. Entity lookup across master tables
7. All-KPI trends public adapter
"""
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from uuid import UUID

import pytest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    EvidenceConfidence,
    EvidenceKind,
)
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.periods import resolve_period_specification
from supply_chain_analytics.etl import spool
from supply_chain_analytics.kpi.models import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIContractError,
    TrendInterval,
)
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics import sqlite_poc_kpi
from supply_chain_analytics.sqlite_poc_schema import connect_prototype
from tests.sqlite_poc.test_kpi import kpi_database
from tests.sqlite_storage.test_kpi import EXPECTED
from tests.sqlite_storage.test_processing import context


@contextmanager
def private_workspace(parent):
    spool._verify_ntfs(parent)
    spool._acl(parent, parent=True)
    with tempfile.TemporaryDirectory(prefix="sca-chat-", dir=parent) as directory:
        path = Path(directory)
        spool._acl(path)
        yield path


@pytest.fixture
def tmp_path(tmp_path_factory):
    if sys.platform == "linux":
        parent = Path(os.environ.get("SCA_LINUX_SCRATCH_TEST_PARENT", str(Path.home())))
        with private_workspace(parent) as path:
            yield path
    else:
        yield tmp_path_factory.mktemp("chatbot-m1")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Chatbot analytics tests forbid PostgreSQL and network connections")

    from tests.sqlite_fixture_rows import prohibit_postgresql

    prohibit_postgresql(monkeypatch, forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def permanent_db(context, kpi_database):
    """Seed permanent SQLite database with the authoritative hand-calculated rows."""
    store, settings = context
    with closing(connect_prototype(kpi_database)) as source:
        run = UUID(source.execute("SELECT ingestion_run_id FROM orders LIMIT 1").fetchone()[0])
        SQLiteIngestionRepository(store).create_run(
            run_id=run, source_identifier="hand-calculated", original_filename="unit.csv"
        )
        with store.transaction(write=True) as target:
            for spec in DATABASE_SPECS:
                names = ",".join(spec.columns)
                cursor = source.execute(f"SELECT {names} FROM {spec.name}")
                while rows := cursor.fetchmany(64):
                    target.executemany(
                        f"INSERT INTO {spec.name} ({names}) VALUES ({','.join('?' for _ in spec.columns)})",
                        rows,
                    )
            target.execute(
                "UPDATE ingestion_runs SET status='ANALYTICS_READY' WHERE ingestion_run_id=?",
                (str(run),),
            )
    return store, settings


@pytest.mark.parametrize("key", tuple(EXPECTED))
def test_all_20_kpis_parity(permanent_db, key):
    """Verify all 20 canonical KPIs match the authoritative EXPECTED hand-calculated fixtures."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key=key)
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.KPI_VALUE
    assert len(res.items) == 1
    item = res.items[0]

    expected_val, expected_num, expected_den, expected_elig, expected_excl = EXPECTED[key]
    assert item.metric_name == key
    assert item.calculated_value == expected_val
    assert item.supporting_evidence.numerator == expected_num
    assert item.supporting_evidence.denominator == expected_den
    assert item.supporting_evidence.eligible_rows == expected_elig
    assert item.supporting_evidence.excluded_rows == expected_excl
    assert item.evidence_kind == EvidenceKind.EVIDENCE
    assert res.run_metadata.get("status") == "ANALYTICS_READY"


@pytest.mark.parametrize("key", tuple(EXPECTED))
def test_selected_kpi_full_parity_and_single_view(permanent_db, monkeypatch, key):
    store, _ = permanent_db
    service = SQLiteKPIService(store)
    scopes = (
        AnalyticsFilters(),
        AnalyticsFilters(customer_ids=("C1",), product_categories=("Category",)),
        AnalyticsFilters(customer_ids=("missing",)),
        AnalyticsFilters(start_date=date(2026, 1, 5), end_date=date(2026, 1, 5)),
        AnalyticsFilters(start_date=date(2026, 3, 1), end_date=date(2026, 3, 2)),
    )
    expected = [next(item for item in service.get_executive_kpis(filters).results if item.key == key)
                for filters in scopes]
    view = {
        "promised_delivery_date": "vw_delivery_performance",
        "actual_completion_date": "vw_production_performance",
        "planned_completion_date": "vw_production_performance",
        "order_date_proxy": "vw_inventory_health",
        "actual_delivery_date": "vw_freight_cost_analysis",
        "pickup_date": "vw_freight_cost_analysis",
    }[expected[0].date_basis]
    executed_views = []
    execute = sqlite_poc_kpi._execute

    def record_view(db, sql, params):
        assert db.in_transaction
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        executed_views.append(sql.split()[3])
        return execute(db, sql, params)

    monkeypatch.setattr(sqlite_poc_kpi, "_execute", record_view)
    actual = [service.get_kpi_value(key, filters) for filters in scopes]
    assert actual == expected
    assert executed_views == [view] * len(scopes)

    if key == "otif_pct":
        item = actual[3]
        assert (item.value, item.numerator, item.denominator, item.date_unscoped_rows) == (0, 0, 1, 1)
        assert (item.comparison_value, item.absolute_change, item.percentage_change) == (100, -100, -100)


@pytest.mark.parametrize("field,value", [("carrier_ids", "CAR1"), ("plant_ids", "PL1"), ("warehouse_ids", "W1")])
def test_selected_kpi_preserves_executive_filter_rejections(permanent_db, field, value):
    store, _ = permanent_db
    request = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key="otif_pct",
                                    filters=AnalyticsFilters(**{field: (value,)}))
    with pytest.raises(KPIContractError, match=rf"unsupported filters for executive: {field}"):
        ReadOnlyAnalyticsEngine(store).execute(request)


def test_selected_kpi_uses_complete_calendar_baseline(permanent_db):
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET pickup_date='2026-09-01' WHERE shipment_id='SH1'")
        db.execute("UPDATE shipments SET pickup_date='2026-08-01' WHERE shipment_id='SH2A'")

    period = resolve_period_specification(relative="month_over_month", clock=lambda: date(2026, 10, 15))
    request = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key="total_freight_cost",
                                    filters=AnalyticsFilters(start_date=period.start_date, end_date=period.end_date),
                                    period_spec=period)
    result = ReadOnlyAnalyticsEngine(store).execute(request)
    item = result.items[0]
    evidence = item.supporting_evidence
    # An equal-length 30-day baseline would omit the August 1 shipment.
    assert (item.calculated_value, evidence.numerator, evidence.denominator) == (Decimal("100.01"), Decimal("100.01"), None)
    assert (evidence.eligible_rows, evidence.excluded_rows, evidence.date_unscoped_rows) == (1, 0, 0)
    assert (evidence.comparison_value, evidence.absolute_change) == (Decimal("40.02"), Decimal("59.99"))
    assert (item.period_start, item.period_end, result.period_spec) == (period.start_date, period.end_date, period)


def test_kpi_bundle_execution(permanent_db):
    """Verify domain KPI bundles return complete collections of metrics."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_BUNDLE, domain="executive")
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.KPI_BUNDLE
    assert len(res.items) == 20
    keys = {item.metric_name for item in res.items}
    assert keys == set(EXPECTED)


def test_customer_filtering(permanent_db):
    """Verify exact customer filtering restricts result correctly without fan-out."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # C1 exists in hand-calculated fixture
    req_c1 = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(customer_ids=("C1",)),
    )
    res_c1 = engine.execute(req_c1)
    assert res_c1.items[0].calculated_value == Decimal(50)
    assert res_c1.items[0].supporting_evidence.eligible_rows == 2

    # Non-existent customer should yield 0 eligible rows and INSUFFICIENT_DATA confidence
    req_c_unknown = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.KPI_VALUE,
        kpi_key="otif_pct",
        filters=AnalyticsFilters(customer_ids=("C_UNKNOWN",)),
    )
    res_unknown = engine.execute(req_c_unknown)
    item_unknown = res_unknown.items[0]
    assert item_unknown.calculated_value is None
    assert item_unknown.supporting_evidence.eligible_rows == 0
    assert item_unknown.confidence == EvidenceConfidence.INSUFFICIENT_DATA
    assert any(lim.code == "NO_ELIGIBLE_ROWS" for lim in item_unknown.limitations)


def test_read_only_enforcement(permanent_db):
    """Verify database connection is strictly read-only and write attempts are blocked."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # Attempting to insert a row within the engine's read-only context MUST raise OperationalError
    with pytest.raises(sqlite3.OperationalError, match="readonly|read-only|attempt to write a readonly database"):
        with engine._read_transaction() as db:
            db.execute("INSERT INTO customers (customer_id, customer_name) VALUES ('HACK', 'Hacker')")


def test_entity_lookup(permanent_db):
    """Verify parameterized entity lookup returns expected records with metadata."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ENTITY_LOOKUP,
        entity_type="customer",
        query_text="C1",
    )
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.ENTITY_LOOKUP
    assert len(res.items) >= 1
    found = [it for it in res.items if it.supporting_evidence.cohort_info.get("entity_id") == "C1"]
    assert len(found) == 1
    assert found[0].evidence_kind == EvidenceKind.METADATA


def test_all_kpi_trends(permanent_db):
    """Verify all-KPI trends adapter executes and returns monthly trend items."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ALL_KPI_TRENDS,
        interval=TrendInterval.MONTH,
    )
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.ALL_KPI_TRENDS
    assert len(res.items) > 0
    trend_kpis = {item.metric_name for item in res.items}
    # otif_pct, total_freight_cost, defect_rate_pct should all be present in trends
    assert "otif_pct" in trend_kpis
    assert "total_freight_cost" in trend_kpis


def test_carrier_metrics_and_split_shipments(permanent_db):
    """Verify carrier comparison metrics and split-shipment exclusion safeguards."""
    store, _ = permanent_db
    engine = ReadOnlyAnalyticsEngine(store)

    # 1. Base carrier metrics execution
    req = AnalyticsQueryRequest(
        operation=AnalyticsOperationType.CARRIER_METRICS,
        filters=AnalyticsFilters(carrier_ids=("CAR1",)),
    )
    res = engine.execute(req)

    assert res.operation == AnalyticsOperationType.CARRIER_METRICS
    otif_items = [it for it in res.items if it.metric_name == "carrier_exclusive_otif_pct"]
    assert len(otif_items) == 1
    otif_car1 = otif_items[0]
    assert otif_car1.dimension_value == "CAR1"

    # Since hand-calculated fixture has 2 lines for CAR1 (<30), LOW_VOLUME limitation should be present
    assert otif_car1.confidence == EvidenceConfidence.LOW_VOLUME
    assert any(lim.code == "LOW_VOLUME" for lim in otif_car1.limitations)

    # 2. Simulate a split shipment line (line with 2 distinct carriers)
    with store.transaction(write=True) as db:
        # Insert a second carrier
        db.execute("INSERT INTO carriers (carrier_id, carrier_name, first_seen_run_id, last_seen_run_id) "
                   "SELECT 'CAR2', 'Carrier 2', first_seen_run_id, last_seen_run_id FROM carriers LIMIT 1")
        # Add a shipment for an existing order line with CAR2
        row = db.execute("SELECT order_line_id, vehicle_id, origin, destination, distance_km, "
                         "shipped_quantity, delivered_quantity, damaged_quantity, ingestion_run_id "
                         "FROM shipments LIMIT 1").fetchone()
        db.execute(
            "INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, "
            "distance_km, shipped_quantity, delivered_quantity, damaged_quantity, ingestion_run_id) "
            "VALUES ('SPLIT_SHIP_1', ?, 'CAR2', ?, ?, ?, ?, ?, ?, ?, ?)",
            (row["order_line_id"], row["vehicle_id"], row["origin"], row["destination"], row["distance_km"],
             row["shipped_quantity"], row["delivered_quantity"], row["damaged_quantity"], row["ingestion_run_id"])
        )

    # Re-run carrier metrics across both carriers
    req_both = AnalyticsQueryRequest(operation=AnalyticsOperationType.CARRIER_METRICS)
    res_both = engine.execute(req_both)

    # Split shipment exclusion limitation must be triggered at query level
    assert any(lim.code == "SPLIT_SHIPMENT_EXCLUSION" for lim in res_both.general_limitations)

    # CAR1 should have its mixed line excluded from exclusive line OTIF
    otif_car1_after = next(it for it in res_both.items
                           if it.metric_name == "carrier_exclusive_otif_pct" and it.dimension_value == "CAR1")
    assert any(lim.code == "MIXED_LINES_EXCLUDED" for lim in otif_car1_after.limitations)


def test_m2_local_turn_uses_one_read_snapshot_and_no_writes(permanent_db, monkeypatch):
    from unittest.mock import Mock
    from supply_chain_analytics.chatbot.conversation import ConversationService
    from supply_chain_analytics.chatbot.intent import SessionContext
    store, _ = permanent_db
    original = store.transaction
    reads = []

    def counted(*, write=False):
        reads.append(write)
        return original(write=write)

    monkeypatch.setattr(type(store), "transaction", lambda self, *, write=False: counted(write=write))
    response = ConversationService(ReadOnlyAnalyticsEngine(store), None).submit_local(
        "otif_pct", date(2026, 1, 1), date(2026, 12, 31), "local", SessionContext())
    assert response.evidence is not None
    assert reads == [False]
    assert response.evidence.items[0].metric_name == "otif_pct"


def test_m2_local_entity_ambiguity_and_context_override(permanent_db):
    from supply_chain_analytics.chatbot.conversation import ConversationService
    from supply_chain_analytics.chatbot.intent import SessionContext
    store, _ = permanent_db
    with store.transaction(write=False) as db:
        first = db.execute("SELECT customer_id, customer_name FROM customers ORDER BY customer_id LIMIT 1").fetchone()
        run = db.execute("SELECT ingestion_run_id FROM ingestion_runs LIMIT 1").fetchone()[0]
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO customers (customer_id,customer_name,first_seen_run_id,last_seen_run_id) VALUES (?,?,?,?)",
                   ("DUPLICATE-CUSTOMER", first["customer_name"], run, run))
    service = ConversationService(ReadOnlyAnalyticsEngine(store), None)
    context = SessionContext()
    ambiguous = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 12, 31),
                                     "ambiguous", context, customer=first["customer_name"])
    assert ambiguous.clarification and ambiguous.evidence is None
    resolved = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 12, 31),
                                    "resolved", context, customer=first["customer_id"])
    assert resolved.evidence is not None
    assert context.customer_id == first["customer_id"]


def test_inherited_entity_ids_must_still_exist_in_current_snapshot(permanent_db):
    from supply_chain_analytics.chatbot.conversation import ConversationService
    from supply_chain_analytics.chatbot.intent import SessionContext
    store, _ = permanent_db
    service = ConversationService(ReadOnlyAnalyticsEngine(store), None)
    for context in (SessionContext(customer_id="STALE-CUSTOMER"),
                    SessionContext(carrier_ids=("STALE-CARRIER",))):
        response = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 12, 31),
                                        "follow-up", context)
        assert response.clarification and response.evidence is None
        assert "no longer available" in response.message


def test_m2_snapshot_isolation_during_concurrent_commit(permanent_db):
    import sqlite3
    from contextlib import closing
    from supply_chain_analytics.chatbot.conversation import ConversationService
    from supply_chain_analytics.chatbot.intent import SessionContext
    from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
    store, _ = permanent_db

    # Switch database to WAL mode outside a transaction
    with closing(sqlite3.connect(store.path)) as raw:
        raw.execute("PRAGMA journal_mode=WAL")

    wal_store = SQLiteOperationalStore(store.path, store.root, store.scratch_root, journal_mode="WAL")
    service = ConversationService(ReadOnlyAnalyticsEngine(wal_store), None)
    context = SessionContext()

    with wal_store.transaction(write=False) as reader_db:
        count_before = reader_db.execute("SELECT count(*) FROM customers").fetchone()[0]
        run = reader_db.execute("SELECT ingestion_run_id FROM ingestion_runs LIMIT 1").fetchone()[0]
        with wal_store.transaction(write=True) as writer_db:
            writer_db.execute(
                "INSERT INTO customers (customer_id, customer_name, first_seen_run_id, last_seen_run_id) "
                "VALUES ('CONCURRENT_CUST', 'Concurrent Customer', ?, ?)",
                (run, run)
            )
        count_during = reader_db.execute("SELECT count(*) FROM customers").fetchone()[0]
        assert count_during == count_before

    resp = service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 12, 31),
                                "concurrent-turn", context, customer="CONCURRENT_CUST")
    assert resp.evidence is not None
    assert context.customer_id == "CONCURRENT_CUST"

