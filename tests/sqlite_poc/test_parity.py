"""S3-A focused offline harness tests. No PostgreSQL connection or ETL calls."""
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pandas as pd
import pytest

from tests.sqlite_poc.parity import (
    PostgreSQLAuthorization, capture_dq, capture_kpis,
    compare_behavior, compare_dq, compare_identity, compare_kpis,
    compare_tables, compare_values, dataset_identity, postgres_reader,
    read_sqlite_tables, read_postgres_tables,
)
from supply_chain_analytics.etl.batch_checkpoint import (
    BatchCheckpoint, process_mask_order,
)
from supply_chain_analytics.etl.checkpoint import (
    accepted_digest, settings_digest,
)
from supply_chain_analytics.etl.models import (
    Action, BatchStatus, DQEvent, ETLCheckpoint, ETLResult, QuarantineRecord,
    ReasonCode, Reconciliation, Severity,
)
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.kpi.models import AnalyticsFilters, KPIBundle, KPIResult
from supply_chain_analytics.kpi.service import META
from supply_chain_analytics.loading.repository import DATABASE_SPECS, FK_REQUIREMENTS

RUN = UUID("00000000-0000-0000-0000-000000000001")


def authorization():
    return PostgreSQLAuthorization(
        "postgresql+psycopg://parity@127.0.0.1:5544/s3_parity_test_fixture",
        "separate verification approval", "s3_parity_test_fixture", 5544,
        Path("/tmp/s3-parity-cluster"), "1234", Path("/var/lib/postgresql/primary"), "5678")


@pytest.mark.parametrize("change", [
    {"approval": ""}, {"port": 5432}, {"database": "supply_chain_analytics"},
    {"url": "postgresql+psycopg://parity@127.0.0.1/s3_parity_test_fixture"},
    {"url": "postgresql+psycopg://parity@localhost:5544/s3_parity_test_fixture"},
    {"url": "postgresql+psycopg://parity@127.0.0.1:5544/s3_parity_test_fixture?service=primary"},
    {"data_directory": Path("/var/lib/postgresql/primary")},
    {"data_directory": Path("/var/lib/postgresql/primary/child")},
    {"data_directory": Path("relative")}, {"system_identifier": "5678"},
    {"primary_system_identifier": ""},
])
def test_isolation_fails_before_any_connection(change, monkeypatch):
    import tests.sqlite_poc.parity as parity
    monkeypatch.setattr(parity, "create_engine", lambda *a, **k: pytest.fail("must not connect"))
    with pytest.raises(ValueError):
        with postgres_reader(replace(authorization(), **change)):
            pytest.fail("must not yield")


def test_valid_explicit_authorization_and_no_secret_repr(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "invalid-production-url")
    authorization().validate()  # No environment fallback.
    assert "postgresql+psycopg" not in repr(authorization())


def test_server_identity_mismatch_fails_closed(monkeypatch):
    import tests.sqlite_poc.parity as parity
    closed = []
    class Connection:
        def exec_driver_sql(self, statement):
            assert "READ ONLY" in statement
        def execute(self, statement):
            return self
        def mappings(self):
            return self
        def one(self):
            return {"database": "supply_chain_analytics", "port": 5432,
                    "directory": "/var/lib/postgresql/primary", "system_id": "5678", "read_only": "on"}
        def close(self):
            closed.append("connection")
    engine = SimpleNamespace(connect=lambda: Connection(), dispose=lambda: closed.append("engine"))
    monkeypatch.setattr(parity, "create_engine", lambda *a, **k: engine)
    with pytest.raises(ValueError, match="identity verification failed"):
        with postgres_reader(authorization()):
            pytest.fail("must not yield")
    assert closed == ["connection", "engine"]


def test_dataset_hash_settings_order_and_archive_identity(tmp_path):
    path = tmp_path / "tiny.csv"
    path.write_text("key,value\na,1\nb,2\n")
    original = path.read_bytes()
    first = dataset_identity(path, run_id=RUN, archive_identity="tiny.csv", settings={"ratio": .1, "chunk": 2})
    assert first.source_rows == 2
    assert compare_identity(first, first) == ()
    path.write_text("key,value\nb,2\na,1\n")
    reordered = dataset_identity(path, run_id=RUN, archive_identity="tiny.csv", settings={"chunk": 2, "ratio": .1})
    assert first.csv_sha256 != reordered.csv_sha256
    assert first.settings_sha256 == reordered.settings_sha256
    assert compare_identity(first, replace(first, archive_identity="other.csv"))[0].column == "archive_identity"
    assert original != path.read_bytes()


def business_fixture():
    rows = {}
    for spec in DATABASE_SPECS:
        row = {column: None for column in spec.columns}
        row[spec.key] = spec.name + "-1"
        for column in ("ingestion_run_id", "first_seen_run_id", "last_seen_run_id"):
            if column in row:
                row[column] = RUN
        rows[spec.name] = [row]
    for child, column, parent, parent_column in FK_REQUIREMENTS:
        rows[child][0][column] = rows[parent][0][parent_column]
    rows["orders"][0]["order_date"] = date(2026, 1, 1)
    rows["shipments"][0]["pickup_timestamp"] = datetime(2026, 1, 2, 3, 4, 5, 123456)
    rows["order_lines"][0]["unit_price"] = Decimal("1.25")
    return rows


def test_all_twelve_tables_every_column_lineage_and_inventory_business_key():
    pg = business_fixture()
    sq = business_fixture()
    pg["inventory_fulfillment"][0]["inventory_record_id"] = 1
    sq["inventory_fulfillment"][0]["inventory_record_id"] = 999
    assert compare_tables(pg, sq, run_ids=(RUN,)) == ()
    for spec in DATABASE_SPECS:
        for column in spec.columns:
            changed = business_fixture()
            changed[spec.name][0][column] = "different"
            differences = compare_tables(business_fixture(), changed, run_ids=(RUN,))
            assert any(diff.table == spec.name for diff in differences)
    sq["order_lines"][0]["unit_price"] = Decimal("1.26")
    mismatch = next(diff for diff in compare_tables(pg, sq, run_ids=(RUN,)) if diff.column.endswith("unit_price"))
    assert mismatch.key == "order_lines-1"
    assert mismatch.delta == Decimal(".01")
    assert "postgresql=Decimal('1.25')" in str(mismatch)


def test_duplicate_missing_rows_orphans_and_missing_columns_fail():
    pg, sq = business_fixture(), business_fixture()
    sq["shipments"].append(dict(sq["shipments"][0]))
    sq["orders"][0]["customer_id"] = "missing"
    sq["orders"][0]["ingestion_run_id"] = "unknown"
    differences = compare_tables(pg, sq, run_ids=(RUN,))
    assert any("duplicate_key" in diff.column for diff in differences)
    assert any("orphan" in diff.column for diff in differences)
    assert any(diff.column == "row_count" for diff in differences)
    sq["orders"][0].pop("order_date")
    with pytest.raises(ValueError, match="columns"):
        compare_tables(pg, sq, run_ids=(RUN,))


def test_sqlite_guard_uses_security_checks_without_bypass(tmp_path, monkeypatch):
    import tests.sqlite_poc.parity as parity
    database = tmp_path / "prototype.sqlite"
    database.touch()
    with pytest.raises(ValueError, match="separate"):
        read_sqlite_tables(database, root=tmp_path, scratch_path=database)
    monkeypatch.setattr(parity.spool, "_acl", lambda *a: (_ for _ in ()).throw(ValueError("unsafe ACL")))
    with pytest.raises(ValueError, match="unsafe ACL"):
        read_sqlite_tables(database, root=tmp_path, scratch_path=tmp_path / "scratch.sqlite")


def dq_result():
    frame = pd.DataFrame([{column: None for column in CANONICAL_COLUMNS}],
                         index=pd.Index([2], name="source_row_number"))
    event = DQEvent(RUN, 3, "row", "bad", "order_id", ReasonCode.MISSING_CRITICAL_FIELD,
                    "missing", Severity.ERROR, Action.QUARANTINE, "", None, "unsafe")
    quarantine = QuarantineRecord(RUN, 3, "row", "bad", {"order_id": ""},
                                  ReasonCode.MISSING_CRITICAL_FIELD, "unsafe")
    result = ETLResult(RUN, frame, (quarantine,), (event,),
                       Reconciliation(2, 1, 1, 0, frozenset({2}), frozenset({3}), frozenset()),
                       {}, BatchStatus.REJECTED)
    from supply_chain_analytics.etl.checkpoint import expected_evidence_digest
    return replace(result, checkpoint=ETLCheckpoint(accepted_digest(frame), expected_evidence_digest(result),
                                                    "m4-v1:test", settings_digest(.1)))


def test_dq_v1_v2_equivalence_and_fingerprint_failures():
    legacy = dq_result()
    pg = capture_dq(legacy, max_quarantine_ratio=.1)
    batch = SimpleNamespace(
        checkpoint=BatchCheckpoint(legacy.checkpoint.accepted_sha256, legacy.checkpoint.dq_sha256,
                                   "m4-v2:test:order", settings_digest(.1), process_mask_order(), 1),
        ingestion_run_id=RUN, reconciliation=legacy.reconciliation, batch_status=legacy.batch_status,
        iter_accepted_chunks=lambda: iter((legacy.accepted_dataframe,)),
        iter_event_evidence=lambda: iter(((legacy.dq_events[0], 3),)),
        iter_quarantines=lambda: iter(legacy.quarantined_records))
    sq = capture_dq(batch, max_quarantine_ratio=.1)
    assert compare_dq(pg, sq) == ()
    assert pg.status == "REJECTED" and pg.counts["quarantined_rows"] == 1
    changed = replace(sq, events=({**sq.events[0], "message": "changed"},))
    assert any(diff.column.endswith("message") for diff in compare_dq(pg, changed))
    with pytest.raises(ValueError, match="fingerprint"):
        capture_dq(replace(legacy, checkpoint=replace(legacy.checkpoint, dq_sha256="0" * 64)), max_quarantine_ratio=.1)
    with pytest.raises(ValueError, match="settings"):
        capture_dq(legacy, max_quarantine_ratio=.2)


def test_dq_corrections_duplicate_and_source_order_are_exact():
    snapshot = capture_dq(dq_result(), max_quarantine_ratio=.1)
    for name, value in (("duplicates", (4,)), ("accepted", ()),
                        ("quarantines", ()), ("counts", {"correction_count": 2})):
        assert compare_dq(snapshot, replace(snapshot, **{name: value}))
    corrected = {**snapshot.events[0], "action": "CORRECT", "before_value": " raw ", "after_value": "raw"}
    assert compare_dq(snapshot, replace(snapshot, events=(corrected,)))


class FakeKPIService:
    """Contract fixture only; does not recalculate or claim database parity."""
    def get_executive_kpis(self, filters):
        return KPIBundle("executive", filters, tuple(
            KPIResult(key, label, None, unit, 0, 0, 0, 1, 1,
                      filters.start_date, filters.end_date, basis)
            for key, (label, unit, basis) in META.items()))
    def get_kpi_breakdown(self, key, dimension, filters):
        return ()
    def get_otif_trend(self, filters, interval):
        return ()
    def get_production_trend(self, filters, interval):
        return ()


def test_twenty_kpi_contracts_previous_period_filters_null_and_delta():
    filters = AnalyticsFilters(date(2026, 2, 1), date(2026, 2, 28), customer_ids=("C1",))
    snapshot = capture_kpis(FakeKPIService(), {"dated": filters, "all": AnalyticsFilters()})
    assert len(snapshot["dated"]["bundle"]["results"]) == 20
    assert snapshot["dated"]["previous"]["filters"]["start_date"] == date(2026, 1, 4)
    assert snapshot["dated"]["previous"]["filters"]["end_date"] == date(2026, 1, 31)
    assert compare_kpis(snapshot, snapshot) == ()
    for key, (label, unit, basis) in META.items():
        pg = KPIResult(key, label, Decimal("1"), unit, 1, 100, 1, 0, 0, None, None, basis)
        for column, value in (("value", Decimal("1.0000000000000001")), ("numerator", 2),
                              ("denominator", 0), ("eligible_rows", 0), ("excluded_rows", 1),
                              ("date_unscoped_rows", 1), ("comparison_value", Decimal(0))):
            diff = compare_values("kpi", key, pg, replace(pg, **{column: value}))
            assert len(diff) == 1 and diff[0].column == column
        assert compare_values("kpi", key, None, 0)


def test_behavior_evidence_requires_all_scenarios_and_reports_conflicts():
    names = ("same_run_replay", "master_enrichment", "immutable_fact_conflict",
             "duplicate_key", "foreign_key_failure", "rollback")
    before = business_fixture()
    after = business_fixture()
    after["customers"][0]["customer_name"] = "Enriched"
    evidence = {name: {"error_code": None if name in {"same_run_replay", "master_enrichment"} else "EXPECTED_FAILURE",
                       "table_results": [{"table_name": spec.name, "inserted": 0, "updated": 0}
                                         for spec in DATABASE_SPECS],
                       "before": before, "after": after if name == "master_enrichment" else before}
                for name in names}
    assert compare_behavior(evidence, evidence) == ()
    changed = {**evidence, "immutable_fact_conflict": {
        **evidence["immutable_fact_conflict"], "error_code": "DATABASE_RECORD_CONFLICT"}}
    assert compare_behavior(evidence, changed)
    with pytest.raises(ValueError, match="Incomplete"):
        compare_behavior({}, evidence)
    changed = {**evidence, "rollback": {**evidence["rollback"], "after": after}}
    with pytest.raises(ValueError, match="preserve"):
        compare_behavior(evidence, changed)


def test_postgres_snapshot_rejects_unverified_connections():
    connection = SimpleNamespace(info={}, in_transaction=lambda: True)
    with pytest.raises(ValueError, match="verified"):
        read_postgres_tables(connection)


def test_sqlite_read_adapter_decodes_storage_values(tmp_path, monkeypatch):
    """Mock storage I/O only; guard failures have separate tests above."""
    import tests.sqlite_poc.parity as parity
    database = tmp_path / "prototype.sqlite"
    database.touch()
    observed = []
    for name in ("_acl", "_verify_ntfs", "_verify_workspace_files"):
        monkeypatch.setattr(parity.spool, name, lambda *args, **kwargs: observed.append(args))
    monkeypatch.setattr(parity.spool, "_security_snapshot", lambda path: ((str(path), 1, 1),))
    class Database:
        row_factory = None
        def execute(self, statement):
            if statement.startswith("SELECT"):
                table = statement.split(" FROM ")[1].split()[0]
                if table == "order_lines":
                    return [{"unit_price": 125}]
                if table == "orders":
                    return [{"order_date": "2026-01-01"}]
                if table == "shipments":
                    return [{"pickup_timestamp": "2026-01-01T03:04:05.123456", "otif_flag": 1}]
                return []
            return []
        def close(self):
            pass
    def connect(database_uri, **kwargs):
        assert database_uri.endswith("?mode=ro") and kwargs["uri"] is True
        return Database()
    monkeypatch.setattr(parity.sqlite3, "connect", connect)
    rows = read_sqlite_tables(database, root=tmp_path, scratch_path=tmp_path / "scratch.sqlite")
    assert rows["order_lines"][0]["unit_price"] == Decimal("1.25")
    assert rows["orders"][0]["order_date"] == date(2026, 1, 1)
    assert rows["shipments"][0]["pickup_timestamp"] == datetime(2026, 1, 1, 3, 4, 5, 123456)
    assert rows["shipments"][0]["otif_flag"] is True
    assert observed


def test_trends_breakdowns_and_split_shipment_components_report_exact_paths():
    pg = {"split_shipments": {"otif_pct": {"numerator": 1, "denominator": 1}},
          "trends": {"week": [{"period_start": date(2026, 1, 5), "value": Decimal(100)}]},
          "breakdowns": {"carrier": [{"dimension_value": "C1", "value": None}]}}
    sq = {**pg, "split_shipments": {"otif_pct": {"numerator": 2, "denominator": 2}}}
    differences = compare_kpis(pg, sq)
    assert {diff.column for diff in differences} == {
        "split_shipments.otif_pct.numerator", "split_shipments.otif_pct.denominator"}
    sq = {**pg, "breakdowns": {"carrier": [{"dimension_value": "C1", "value": 0}]}}
    assert compare_kpis(pg, sq)[0].column == "breakdowns.carrier[0].value"
    sq = {**pg, "trends": {"week": []}}
    assert compare_kpis(pg, sq)[0].column == "trends.week[0]"


def test_complete_run_comparison_requires_dataset_dq_identity(tmp_path):
    from tests.sqlite_poc.parity import RunSnapshot, compare_run
    path = tmp_path / "two.csv"
    path.write_text("key\na\nb\n")
    identity = dataset_identity(path, run_id=RUN, archive_identity="two.csv", settings={"ratio": .1})
    snapshot = RunSnapshot(identity, business_fixture(), capture_dq(dq_result(), max_quarantine_ratio=.1),
                           capture_kpis(FakeKPIService(), {"all": AnalyticsFilters()}))
    assert compare_run(snapshot, snapshot, run_ids=(RUN,)) == ()
    changed = replace(snapshot, identity=replace(identity, source_rows=3))
    with pytest.raises(ValueError, match="source counts"):
        compare_run(snapshot, changed, run_ids=(RUN,))
