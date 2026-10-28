"""Offline preparation tests; no ETL or database connections."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from tests.sqlite_poc.parity import IsolatedClusterAuthorization, verify_postgres_identity
from tests.sqlite_poc.run_small_parity import BoundEngine, fixture_rows, kpi_cases

URL = "postgresql+psycopg://s3_parity_loader@127.0.0.1:5544/s3_parity_test_small"


def test_positive_authorization_does_not_invent_a_primary(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "production-must-be-ignored")
    authorization = IsolatedClusterAuthorization(URL, "explicit isolated-cluster approval")
    authorization.validate()
    assert not hasattr(authorization, "primary_system_identifier")
    assert "postgresql+psycopg" not in repr(authorization)
    with pytest.raises(ValueError):
        replace(authorization, approval="").validate()


@pytest.mark.parametrize("url", [
    URL.replace(":5544/", ":5432/"),
    URL.replace(":5544/", ":5545/"),
    URL.replace("127.0.0.1", "localhost"),
    URL.replace("127.0.0.1", "192.0.2.1"),
    URL.replace("s3_parity_loader", "supply_chain_app"),
    URL.replace("s3_parity_test_small", "supply_chain_analytics"),
    URL.replace("s3_parity_test_small", "s3_parity_test_other"),
    URL + "?service=primary", "",
])
def test_positive_authorization_rejects_every_other_target(url):
    with pytest.raises(ValueError):
        IsolatedClusterAuthorization(url, "approved").validate()


def identity():
    return {"database": "s3_parity_test_small", "port": 5544,
            "directory": "/var/lib/postgresql/18/s3parity", "system_id": "7701331013518725986",
            "address": "127.0.0.1", "server_port": 5544,
            "role": "s3_parity_loader", "session_role": "s3_parity_loader",
            "version": 180006, "read_only": "on"}


@pytest.mark.parametrize(("field", "value"), [
    ("database", "supply_chain_analytics"), ("port", 5432), ("server_port", 5432),
    ("directory", "/var/lib/postgresql/18/main"), ("system_id", "1"),
    ("address", "192.0.2.1"), ("role", "postgres"), ("session_role", "postgres"),
    ("version", 170000), ("read_only", "off"),
])
def test_server_checks_fail_independently_with_no_connection(field, value):
    row = {**identity(), field: value}
    connection = SimpleNamespace(execute=lambda statement: SimpleNamespace(
        mappings=lambda: SimpleNamespace(one=lambda: row)))
    with pytest.raises(ValueError, match="identity mismatch"):
        verify_postgres_identity(connection, IsolatedClusterAuthorization(URL, "approved"))


def test_host_address_is_normalized_by_sql_and_write_access_is_explicit():
    observed = []
    row = {**identity(), "read_only": "off"}
    def execute(statement):
        observed.append(str(statement))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: row))
    result = verify_postgres_identity(SimpleNamespace(execute=execute),
        IsolatedClusterAuthorization(URL, "approved"), require_read_only=False)
    assert result["address"] == "127.0.0.1"
    assert "host(inet_server_addr())" in observed[0]


def test_fixture_is_handcrafted_small_and_ordered():
    rows = fixture_rows()
    assert len(rows) == 15
    assert all(tuple(row) == CANONICAL_COLUMNS for row in rows)
    assert rows[0] == rows[8]  # Exact duplicate crosses two-row source chunks.
    assert rows[13]["order_line_id"] == rows[0]["order_line_id"]
    assert rows[13]["customer_name"] != rows[0]["customer_name"]
    assert rows[14]["order_id"] == ""
    assert rows[1]["customer_name"] == ""
    assert rows[0]["pickup_timestamp"] == "2026-01-03 09:00:00"
    assert rows[0]["unit_price"] == "12.50"
    assert {row["order_date"][:7] for row in rows} == {"2026-01", "2026-02"}


def test_domain_filter_cases_are_explicit():
    cases = kpi_cases()
    assert cases["plant"][0] == "manufacturing"
    assert cases["warehouse"][0] == "inventory"
    assert cases["carrier"][0] == "delivery_freight"
    assert cases["empty_dates"].start_date.year == 2027


def test_bound_engine_uses_savepoints_without_committing_outer_transaction():
    observed = []
    class Savepoint:
        def __enter__(self): observed.append("savepoint")
        def __exit__(self, *args): observed.append("release")
    connection = SimpleNamespace(begin_nested=lambda: Savepoint())
    engine = BoundEngine(connection)
    with engine.connect() as actual:
        assert actual is connection
    with engine.begin() as actual:
        assert actual is connection
    assert observed == ["savepoint", "release"]


def test_persisted_numeric_dq_uses_the_same_canonical_scalar_contract():
    """Native JSONB numbers must match the checkpoint's numeric strings."""
    from supply_chain_analytics.etl.checkpoint import expected_evidence_digest
    from supply_chain_analytics.etl.batch_checkpoint import event_record, quarantine_record
    from tests.sqlite_poc.test_parity import dq_result
    from tests.sqlite_poc.parity import capture_dq
    from tests.sqlite_poc.run_small_parity import stored_dq_differences

    result = dq_result()
    result = replace(result, dq_events=(replace(result.dq_events[0], before_value=1.25, after_value=2.5),))
    result = replace(result, checkpoint=replace(result.checkpoint, dq_sha256=expected_evidence_digest(result)))
    snapshot = capture_dq(result, max_quarantine_ratio=.1)
    checkpoint = {
        "ingestion_run_id": result.ingestion_run_id,
        "accepted_sha256": snapshot.accepted_sha256, "dq_sha256": snapshot.native_dq_sha256,
        "transformation_version": snapshot.transformation_version,
        "settings_sha256": snapshot.settings_sha256, "batch_status": snapshot.status,
        "source_row_count": 2, "accepted_row_count": 1, "quarantined_row_count": 1,
        "duplicate_row_count": 0, "dq_event_count": 1,
    }
    def execute(statement):
        sql = str(statement)
        if "ops.etl_checkpoints" in sql:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: checkpoint))
        rows = ([event_record(result.dq_events[0], 3)] if "FROM ops.data_quality_events" in sql
                else [quarantine_record(result.quarantined_records[0])])
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))
    assert stored_dq_differences(SimpleNamespace(execute=execute), result, snapshot) == ()


def _offline_m4_fixture(tmp_path, rows):
    """Exercise the real CSV/M4 contract with an in-memory repository only."""
    import csv
    import hashlib
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.etl.pipeline import ETLPipeline
    from supply_chain_analytics.etl.repository import ETLInput
    from tests.etl.conftest import FakeETLRepository
    from tests.sqlite_poc.run_small_parity import RATIO, RUN_ID

    archive = tmp_path / "archive"
    archive.mkdir()
    source = archive / "small.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    repository = FakeETLRepository(
        ETLInput(RUN_ID, RUN_ID, "RECEIVED", source.name,
                 hashlib.sha256(source.read_bytes()).hexdigest(), source.stat().st_size), [])
    settings = Settings(_env_file=None, DATABASE_URL=None,
                        archive_folder=archive, input_folder=tmp_path / "inbox",
                        rejected_folder=tmp_path / "rejected", log_folder=tmp_path / "logs",
                        etl_max_quarantine_ratio=RATIO, automatic_ai_generation=False)
    result = ETLPipeline(settings, repository).run(RUN_ID)
    assert repository.persisted is result
    return result


def test_small_fixture_passes_real_m4_with_intended_dq_scenarios(tmp_path):
    from collections import Counter
    from datetime import datetime
    from decimal import Decimal
    import pandas as pd
    from supply_chain_analytics.etl.models import Action, BatchStatus, ReasonCode
    from supply_chain_analytics.loading.mapper import map_accepted_dataframe
    from tests.sqlite_poc.run_small_parity import RATIO, RUN_ID

    result = _offline_m4_fixture(tmp_path, fixture_rows())
    counts = result.reconciliation
    assert result.batch_status == BatchStatus.READY_FOR_LOADING
    assert counts.is_balanced
    assert (counts.source_rows, counts.accepted_rows, counts.quarantined_rows,
            counts.removed_duplicate_rows) == (15, 12, 1, 2)
    assert counts.quarantined_source_rows == {16}
    assert counts.removed_duplicate_source_rows == {10, 15}
    assert result.quarantined_records[0].reason_code == ReasonCode.MISSING_CRITICAL_FIELD
    assert result.quarantined_records[0].raw_record["order_id"] == ""
    duplicate_codes = Counter(event.rule_code for event in result.dq_events
                              if event.action == Action.REMOVE_DUPLICATE)
    assert duplicate_codes == {ReasonCode.EXACT_DUPLICATE: 1, ReasonCode.DUPLICATE_BUSINESS_KEY: 1}
    denominator = counts.source_rows - duplicate_codes[ReasonCode.EXACT_DUPLICATE]
    assert denominator == 14 and counts.quarantined_rows / denominator <= RATIO
    assert not any(event.rule_code in {ReasonCode.INVALID_TYPE, ReasonCode.QUARANTINE_RATIO_EXCEEDED}
                   for event in result.dq_events)
    assert any(event.action == Action.CORRECT and event.field_name == "customer_name"
               for event in result.dq_events)
    assert all(event.ingestion_run_id == RUN_ID for event in result.dq_events)
    accepted = result.accepted_dataframe
    assert accepted.loc[2, "pickup_timestamp"] == datetime(2026, 1, 3, 9)
    assert accepted.loc[2, "delivered_timestamp"] == datetime(2026, 1, 4, 9)
    assert accepted.loc[2, "order_date"] == datetime(2026, 1, 1)
    assert accepted.loc[3, "customer_name"] == "Parity Customer 1"
    assert accepted.loc[4, "planned_production_qty"] == 0
    assert pd.isna(accepted.loc[5, "freight_cost"])
    assert pd.isna(accepted.loc[6, "unit_price"])
    assert accepted["actual_delivery_date"].isna().sum() == 1
    # Exercise M5's existing codecs/mapping without loading either database.
    mapped = map_accepted_dataframe(accepted, RUN_ID)
    assert len(mapped.tables) == 12
    line = mapped.tables["order_lines"].dataframe.iloc[0]
    assert line["unit_price"] == Decimal("12.50")
    assert line["unit_weight_kg"] == Decimal("1.25")
    shipment = mapped.tables["shipments"].dataframe.iloc[0]
    assert shipment["freight_cost"] == Decimal("30.01")
    assert shipment["ingestion_run_id"] == RUN_ID


def test_original_iso_fractional_fixture_reproduces_the_rejection(tmp_path):
    from collections import Counter
    from supply_chain_analytics.etl.models import BatchStatus, ReasonCode
    from tests.sqlite_poc.run_small_parity import RATIO

    rows = [dict(row) for row in fixture_rows()]
    for row in rows:
        for name in ("pickup_timestamp", "delivered_timestamp"):
            if row[name]:
                row[name] = row[name].replace(" ", "T") + ".123456"
    result = _offline_m4_fixture(tmp_path, rows)
    counts = result.reconciliation
    assert result.batch_status == BatchStatus.REJECTED
    assert (counts.accepted_rows, counts.quarantined_rows, counts.removed_duplicate_rows) == (1, 12, 2)
    assert Counter(record.reason_code for record in result.quarantined_records) == {ReasonCode.INVALID_TYPE: 12}
    assert any(event.rule_code == ReasonCode.QUARANTINE_RATIO_EXCEEDED for event in result.dq_events)
    assert {event.field_name for event in result.dq_events
            if event.rule_code == ReasonCode.INVALID_TYPE} == {"pickup_timestamp", "delivered_timestamp"}
    assert counts.quarantined_rows / (counts.source_rows - 1) > RATIO


def test_fractional_timestamp_codec_coverage_is_preserved():
    from datetime import datetime
    from supply_chain_analytics.sqlite_poc_schema import encode_timestamp, decode_timestamp

    timestamp = datetime(2026, 1, 3, 9, 0, 0, 123456)
    assert decode_timestamp(encode_timestamp(timestamp)) == timestamp
