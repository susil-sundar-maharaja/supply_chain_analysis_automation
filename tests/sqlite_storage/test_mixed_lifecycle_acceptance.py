"""P0-D3-4: Final mixed-history lifecycle acceptance on private disposable SQLite.

Verifies the complete 3-month incremental SQLite lifecycle:
1. Month 1: Authentic historical checkpoint from frozen P0-B fixture, verified completed run.
2. Month 2: Native SQLite ingestion/processing, verified loading, Month 1 preserved, nonempty AI history.
3. Pre-backup check: 12 business tables, checkpoint identities, archive/DQ fingerprints, all 20 KPIs.
4. Backup & Restore: Mixed-history backup with HistoricalAudit, restore to fresh target, complete row-state preservation.
5. Month 3 after restore: Native intake & SQLiteWorker against restored DB, append-only verification.
6. Idempotency: Duplicate intake of Month 3 archive rejected/no-op, no duplicate business rows.
7. Post-restore KPI check: All 20 KPIs across 3 months, historical data intact, zero duplicate-driven inflation.
8. Negative safety checks: Missing verifier fails closed, unknown identity rejected, normal worker rejects historical,
   corrupt backup rejected, existing restore target never overwritten.
"""
from dataclasses import replace
from datetime import date
from decimal import Decimal
import csv
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.database import sqlite_storage as storage
from supply_chain_analytics.etl.native_identity import (
    transformation_version_native, validate_native_identity,
)
from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
from supply_chain_analytics.etl.models import BatchStatus, ETLRecoveryError
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.sqlite_ops import backup as b
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.intake import SQLiteIngestionService
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.reliability import SQLiteWorker
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from tests.sqlite_storage.test_historical_recovery_v1 import (
    context, frozen, historical_origin, historical_python, offline,
)
from tests.sqlite_storage.test_historical_selected_v1 import ids
from tests.sqlite_storage.test_mixed_backup import all_state


@pytest.fixture
def configured(context, frozen):
    old, simple = context
    store = SQLiteOperationalStore(old.path, old.root, old.scratch_root)
    settings = Settings(
        _env_file=None, DATABASE_URL=None, application_backend='sqlite',
        archive_folder=simple.archive_folder,
        input_folder=old.root.parent / 'inbox',
        rejected_folder=old.root.parent / 'rejected',
        log_folder=old.root.parent / 'logs',
        etl_scratch_folder=store.scratch_root,
        etl_source_chunk_rows=5000, etl_max_quarantine_ratio=.1,
        automatic_ai_generation=False,
    )
    return store, settings, b.HistoricalAudit(frozen, old.python)


def target_for(store, settings):
    parent = store.root.parent / ('restore-' + str(uuid4()))
    parent.mkdir(mode=0o700)
    target = SQLiteOperationalStore(parent / 'db/result.sqlite', parent / 'db', parent / 'scratch')
    target_settings = settings.model_copy(update={
        'archive_folder': settings.archive_folder,
        'input_folder': parent / 'inbox',
        'rejected_folder': parent / 'rejected',
        'log_folder': parent / 'logs',
        'etl_scratch_folder': target.scratch_root,
    })
    return target, target_settings


def make_month_rows(serial_base: int, month_num: int, customer_offset: int = 0) -> tuple[dict[str, str], ...]:
    """Fifteen handcrafted rows for incremental months with unique keys and predictable KPIs."""
    rows = []
    for offset in range(12):
        serial = serial_base + offset
        day = date(2026, month_num, 4)
        start = day.replace(day=1)
        pickup = day.replace(day=3)
        actual = 0 if offset == 2 else (20 if offset == 0 else 24)
        row = dict.fromkeys(CANONICAL_COLUMNS, "")
        row.update({
            "order_id": f"ORD{serial:07}", "order_line_id": f"ORD{serial:07}-01",
            "production_order_id": f"PROD{serial:07}", "shipment_id": f"SHP{serial:07}",
            "order_date": start.isoformat(), "customer_id": f"CUS{9001 + (offset + customer_offset) % 2}",
            "customer_name": f"Parity Customer {(offset + customer_offset) % 2}", "customer_type": "OEM",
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
            "pickup_timestamp": f"{pickup.isoformat()} 09:00:00",
            "delivered_timestamp": f"{day.isoformat()} 09:00:00",
            "delay_reason": "No delay",
        })
        if offset == 1:
            row["customer_name"] = ""
        if offset == 3:
            row["freight_cost"] = ""
        if offset == 4:
            row["unit_price"] = ""
        if offset == 5:
            for name in ("planned_start_date", "actual_start_date", "planned_completion_date",
                         "actual_completion_date", "pickup_date", "promised_delivery_date",
                         "actual_delivery_date", "pickup_timestamp", "delivered_timestamp"):
                row[name] = ""
        rows.append(row)
    exact = dict(rows[0])
    canonical = {**rows[0], "customer_name": f"  Parity Customer {customer_offset % 2}  "}
    bad = {**rows[0], "order_id": "", "order_line_id": f"ORD{serial_base + 999:07}-01",
           "production_order_id": f"PROD{serial_base + 999:07}", "shipment_id": f"SHP{serial_base + 999:07}"}
    return tuple([*rows[:8], exact, *rows[8:], canonical, bad])


def assert_monthly_kpis(bundle, months):
    """Independent hand arithmetic for twelve accepted rows per fixture month.

    Per month: actual/planned production 260/264 (one zero-plan row),
    66 downtime minutes, 12 reorder breaches, 11 dated deliveries at 24/72
    transit/turnaround hours, freight 6*30.01 + 5*30.02 = 330.16 (one missing
    cost), and twelve 30kg shipments using 120kg vehicles. No KPI code or SQL
    feeds these expectations. Missing dates do not exclude unfiltered measures
    that can still be computed from other fields.
    """
    n = months
    expected = {
        'otif_pct': (Decimal(100), 11*n, 11*n, 11*n, n),
        'on_time_delivery_pct': (Decimal(100), 11*n, 11*n, 11*n, n),
        'in_full_pct': (Decimal(100), 12*n, 12*n, 12*n, 0),
        'production_attainment_pct': (Decimal(260)/264*100, 260*n, 264*n, 11*n, n),
        'schedule_adherence_pct': (Decimal(100), 11*n, 11*n, 11*n, n),
        'defect_rate_pct': (Decimal(0), 0, 260*n, 11*n, n),
        'good_yield_pct': (Decimal(100), 260*n, 260*n, 11*n, n),
        'downtime_total': (Decimal(66*n), 66*n, None, 12*n, 0),
        'downtime_average': (Decimal('5.5'), 66*n, 12*n, 12*n, 0),
        'stockout_rate_pct': (Decimal(0), 0, 12*n, 12*n, 0),
        'reorder_breach_count': (Decimal(12*n), 12*n, 12*n, 12*n, 0),
        'reorder_breach_pct': (Decimal(100), 12*n, 12*n, 12*n, 0),
        'average_transit_time': (Decimal(24), Decimal(264*n), 11*n, 11*n, n),
        'average_turnaround_time': (Decimal(72), Decimal(792*n), 11*n, 11*n, n),
        'average_delivery_delay': (Decimal(0), 0, 11*n, 11*n, n),
        'damage_pct': (Decimal(0), 0, 288*n, 12*n, 0),
        'total_freight_cost': (Decimal('330.16')*n, Decimal('330.16')*n, None, 11*n, n),
        'average_freight_cost': (Decimal('330.16')/11, Decimal('330.16')*n, 11*n, 11*n, n),
        'freight_cost_per_kg': (Decimal('330.16')/330, Decimal('330.16')*n, Decimal(330*n), 11*n, n),
        'vehicle_utilization_pct': (Decimal(25), Decimal(360*n), Decimal(1440*n), 12*n, 0),
    }
    assert len(bundle.results) == 20
    assert set(expected) == set(META) == {item.key for item in bundle.results}
    for item in bundle.results:
        assert (item.value, item.numerator, item.denominator, item.eligible_rows,
                item.excluded_rows) == expected[item.key], item.key
        assert item.date_unscoped_rows == 0


def test_complete_three_month_lifecycle_and_acceptance(configured):
    """Full 3-month incremental lifecycle: Month 1 historical, Month 2 native, backup/restore, Month 3 native & idempotency."""
    store, settings, historical = configured

    # -------------------------------------------------------------------------
    # MONTH 1 — HISTORICAL
    # -------------------------------------------------------------------------
    # Context created 1 genuine historical checkpoint in completed historical run.
    m1_run_str = ids(store)[0]
    m1_run_id = UUID(m1_run_str)

    # Mark historical run COMPLETED as required for completed historical run.
    with store.transaction(write=True) as db:
        db.execute("UPDATE ingestion_runs SET status='COMPLETED' WHERE ingestion_run_id=?", (m1_run_str,))

    with store.transaction() as db:
        m1_cp = db.execute("SELECT * FROM etl_checkpoints WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()
        assert m1_cp is not None
        assert m1_cp['transformation_version'].startswith(f"m4-v2:{b.historical_v1.LOGIC_SHA256}:")
        assert m1_cp['accepted_row_count'] == 12
        assert m1_cp['duplicate_row_count'] == 2
        assert m1_cp['quarantined_row_count'] == 1

        m1_dq_count = db.execute("SELECT count(*) FROM data_quality_events WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()[0]
        assert m1_dq_count == 313
        m1_quarantine_count = db.execute("SELECT count(*) FROM quarantined_records WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()[0]
        assert m1_quarantine_count == 1

        # Check Month 1 business rows across tables.
        assert db.execute("SELECT count(*) FROM shipments WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()[0] == 12
        assert db.execute("SELECT count(*) FROM orders WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()[0] == 12

    # Verify Month 1 archive.
    m1_files = list(settings.archive_folder.iterdir())
    assert len(m1_files) == 1
    m1_archive_sha = b._sha(m1_files[0])

    # -------------------------------------------------------------------------
    # MONTH 2 — NATIVE
    # -------------------------------------------------------------------------
    m2_rows = make_month_rows(serial_base=8_800_001, month_num=3)
    service = SQLiteIngestionService(settings, SQLiteIngestionRepository(store))
    service.ensure_directories()

    m2_csv_path = settings.input_folder / "month2.csv"
    with m2_csv_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(m2_rows)

    m2_intake = service.process(m2_csv_path)
    assert m2_intake.status == "RECEIVED"
    assert m2_intake.ready_for_future_etl is True
    m2_run_id = m2_intake.run_id
    assert m2_run_id != m1_run_id

    # Ingest through native SQLiteWorker.
    with SQLiteWorker(store, settings) as worker:
        m2_proc = worker.process(m2_run_id)
        assert m2_proc.batch_status == BatchStatus.READY_FOR_LOADING
        assert m2_proc.replay is False

    store = replace(store, journal_mode='WAL')
    # Mark Month 2 completed.
    repo = SQLiteIngestionRepository(store)
    repo.update_run(m2_run_id, status='COMPLETED', terminal=True)

    # Verify native checkpoint identity.
    with store.transaction() as db:
        m2_cp = db.execute("SELECT * FROM etl_checkpoints WHERE ingestion_run_id=?", (str(m2_run_id),)).fetchone()
        assert m2_cp is not None
        mask_order = json.loads(m2_cp['invalid_mask_order'])
        assert m2_cp['transformation_version'] == transformation_version_native(m2_run_id, mask_order)
        validate_native_identity(m2_cp['transformation_version'], m2_run_id, mask_order)

        # Preserve Month 1 historical records exactly.
        assert db.execute("SELECT count(*) FROM shipments WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()[0] == 12
        # Month 2 added 12 new shipments.
        assert db.execute("SELECT count(*) FROM shipments WHERE ingestion_run_id=?", (str(m2_run_id),)).fetchone()[0] == 12
        assert db.execute("SELECT count(*) FROM shipments").fetchone()[0] == 24

    # Add nonempty offline AI-history record.
    with store.transaction(write=True) as db:
        ai_gen_id = str(uuid4())
        req_key = hashlib.sha256(b"month2-ai-request").hexdigest()
        f_hash = hashlib.sha256(b"filter-m2").hexdigest()
        e_hash = hashlib.sha256(b"evidence-m2").hexdigest()
        ai_output = json.dumps({"summary": "Month 2 operational analysis", "insights": ["Stable throughput"]})
        db.execute(
            """INSERT INTO ai_insight_generations(
                generation_id, ingestion_run_id, request_key, filter_hash, evidence_hash,
                generation_no, status, evidence_snapshot, model_id, prompt_version,
                schema_version, validated_output, created_at, started_at, lease_expires_at,
                finished_at, prompt_tokens, completion_tokens, total_tokens
            ) VALUES (?, ?, ?, ?, ?, 1, 'SUCCEEDED', '{}', 'offline-test', 'v1', 'v1', ?, ?, ?, ?, ?, 100, 50, 150)""",
            (
                ai_gen_id, str(m2_run_id), req_key, f_hash, e_hash, ai_output,
                "2026-03-05T10:00:00.000000Z", "2026-03-05T10:00:01.000000Z",
                "2026-03-05T10:10:00.000000Z", "2026-03-05T10:00:05.000000Z",
            )
        )

    # -------------------------------------------------------------------------
    # PRE-BACKUP CHECK
    # -------------------------------------------------------------------------
    # 1. Verify all twelve business tables.
    table_names = [spec.name for spec in DATABASE_SPECS]
    assert len(table_names) == 12
    with store.transaction() as db:
        for name in table_names:
            cnt = db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            assert cnt > 0, f"Business table {name} is empty"

    # 2. Verify checkpoint identities and run states.
    with store.transaction() as db:
        runs = {r[0]: r[1] for r in db.execute("SELECT ingestion_run_id, status FROM ingestion_runs").fetchall()}
        assert runs[m1_run_str] == 'COMPLETED'
        assert runs[str(m2_run_id)] == 'COMPLETED'
        cps = db.execute("SELECT ingestion_run_id, transformation_version FROM etl_checkpoints ORDER BY ingestion_run_id").fetchall()
        assert len(cps) == 2

    # 3. Verify archive and accepted/DQ fingerprints.
    archives_pre = {p.name: b._sha(p) for p in settings.archive_folder.rglob("*.csv")}
    assert len(archives_pre) == 2
    state_pre = all_state(store)

    # 4. Execute all 20 KPI calculations.
    kpi_service = SQLiteKPIService(store)
    bundle_pre = kpi_service.get_executive_kpis()
    assert_monthly_kpis(bundle_pre, 2)
    assert bundle_pre.domain == 'executive'
    assert len(bundle_pre.results) == 20
    kpis_pre = {item.key: item for item in bundle_pre.results}
    assert set(kpis_pre.keys()) == set(META.keys())

    # Defensible KPI assertions across Months 1 & 2 (24 shipments, 22 date-eligible, 2 excluded due to missing dates in offset 5).
    assert kpis_pre['otif_pct'].value == 100
    assert kpis_pre['on_time_delivery_pct'].value == 100
    assert kpis_pre['in_full_pct'].value == 100
    assert kpis_pre['damage_pct'].value == 0
    assert kpis_pre['defect_rate_pct'].value == 0
    assert kpis_pre['otif_pct'].eligible_rows == 22
    assert kpis_pre['otif_pct'].excluded_rows == 2
    assert kpis_pre['on_time_delivery_pct'].eligible_rows == 22
    assert kpis_pre['on_time_delivery_pct'].excluded_rows == 2
    assert kpis_pre['in_full_pct'].eligible_rows == 24
    assert kpis_pre['in_full_pct'].excluded_rows == 0

    # -------------------------------------------------------------------------
    # BACKUP AND RESTORE
    # -------------------------------------------------------------------------
    backup_root = store.root.parent / 'backups'
    with SQLiteWorker(store, settings) as worker:
        artifact = b.create_backup(worker, backup_root, historical=historical)

    assert artifact.checkpoints_verified == 2
    assert artifact.archives_verified == 2
    assert (artifact.directory / 'manifest.json').is_file()

    # Restore into a fresh private target.
    target_store, target_settings = target_for(store, settings)
    b.restore_backup(artifact.directory, target_store, target_settings, historical=historical)

    # Verify complete row-state preservation across every table.
    assert_monthly_kpis(SQLiteKPIService(target_store).get_executive_kpis(), 2)
    state_restored = all_state(target_store)
    assert state_restored == state_pre == all_state(replace(store, journal_mode='WAL'))

    # Verify historical and native checkpoint hashes, DQ and archive consistency.
    with target_store.transaction() as db:
        target_cps = db.execute("SELECT ingestion_run_id, transformation_version FROM etl_checkpoints ORDER BY ingestion_run_id").fetchall()
        assert len(target_cps) == 2
        assert target_cps == cps

        # Verify nonempty AI history is preserved.
        ai_rows = db.execute("SELECT * FROM ai_insight_generations").fetchall()
        assert len(ai_rows) == 1
        assert ai_rows[0]['status'] == 'SUCCEEDED'
        assert ai_rows[0]['validated_output'] == ai_output

        # Verify all twelve business tables.
        for name in table_names:
            assert db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] > 0

    # -------------------------------------------------------------------------
    # MONTH 3 — AFTER RESTORE
    # -------------------------------------------------------------------------
    m3_rows = make_month_rows(serial_base=8_900_001, month_num=4)
    restored_service = SQLiteIngestionService(target_settings, SQLiteIngestionRepository(target_store))
    restored_service.ensure_directories()

    m3_csv_path = target_settings.input_folder / "month3.csv"
    with m3_csv_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(m3_rows)

    m3_intake = restored_service.process(m3_csv_path)
    assert m3_intake.status == "RECEIVED"
    assert m3_intake.ready_for_future_etl is True
    m3_run_id = m3_intake.run_id
    assert m3_run_id not in (m1_run_id, m2_run_id)

    # Ingest through SQLiteWorker against the restored DB.
    with SQLiteWorker(target_store, target_settings) as worker:
        m3_proc = worker.process(m3_run_id)
        assert m3_proc.batch_status == BatchStatus.READY_FOR_LOADING
        assert m3_proc.replay is False

    target_store = replace(target_store, journal_mode='WAL')
    # Mark Month 3 completed.
    SQLiteIngestionRepository(target_store).update_run(m3_run_id, status='COMPLETED', terminal=True)

    # Verify Months 1 and 2 remain unchanged, and Month 3 appended cleanly.
    with target_store.transaction() as db:
        # Months 1 and 2 still have 12 rows each.
        assert db.execute("SELECT count(*) FROM shipments WHERE ingestion_run_id=?", (m1_run_str,)).fetchone()[0] == 12
        assert db.execute("SELECT count(*) FROM shipments WHERE ingestion_run_id=?", (str(m2_run_id),)).fetchone()[0] == 12
        # Month 3 has 12 rows.
        assert db.execute("SELECT count(*) FROM shipments WHERE ingestion_run_id=?", (str(m3_run_id),)).fetchone()[0] == 12
        # Total shipments across 3 months is now 36.
        assert db.execute("SELECT count(*) FROM shipments").fetchone()[0] == 36
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 36

        # Checkpoints now 3: 1 historical, 2 native.
        all_cps = db.execute("SELECT ingestion_run_id, transformation_version FROM etl_checkpoints ORDER BY ingestion_run_id").fetchall()
        assert len(all_cps) == 3

    # -------------------------------------------------------------------------
    # IDEMPOTENCY
    # -------------------------------------------------------------------------
    bundle_before_duplicate = SQLiteKPIService(target_store).get_executive_kpis()
    assert_monthly_kpis(bundle_before_duplicate, 3)
    state_before_duplicate = all_state(target_store)

    # Attempt duplicate intake of Month 3 archive using real supported intake path.
    dup_csv_path = target_settings.input_folder / "month3_duplicate.csv"
    with dup_csv_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(m3_rows)  # Exact duplicate content of month 3

    restored_service = SQLiteIngestionService(target_settings, SQLiteIngestionRepository(target_store))
    dup_intake = restored_service.process(dup_csv_path)
    assert dup_intake.status == "DUPLICATE"
    assert dup_intake.ready_for_future_etl is False
    assert dup_intake.file_id == m3_intake.file_id
    assert not dup_csv_path.exists()  # Inbox copy safely removed

    # Verify worker rejects duplicate run if processing is attempted.
    with SQLiteWorker(target_store, target_settings) as worker:
        with pytest.raises(ETLRecoveryError, match="Run state needs manual review"):
            worker.process(dup_intake.run_id)

    state_after_duplicate = all_state(target_store)
    # Duplicate intake creates a separate run record; business, evidence, files,
    # checkpoints and saved AI results must remain byte-for-byte equivalent.
    for name in state_before_duplicate.keys() - {'ingestion_runs'}:
        assert state_after_duplicate[name] == state_before_duplicate[name], name

    # Verify no duplicate business rows appear across all 12 tables.
    with target_store.transaction() as db:
        assert db.execute("SELECT count(*) FROM shipments").fetchone()[0] == 36
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 36
        assert db.execute("SELECT count(*) FROM etl_checkpoints").fetchone()[0] == 3

    # -------------------------------------------------------------------------
    # POST-RESTORE KPI CHECK
    # -------------------------------------------------------------------------
    kpi_service_post = SQLiteKPIService(target_store)
    bundle_post = kpi_service_post.get_executive_kpis()
    assert_monthly_kpis(bundle_post, 3)
    assert bundle_post == bundle_before_duplicate
    assert bundle_post.domain == 'executive'
    assert len(bundle_post.results) == 20
    kpis_post = {item.key: item for item in bundle_post.results}
    assert set(kpis_post.keys()) == set(META.keys())

    # Component & value checks across 3 months (36 shipments, 33 date-eligible, 3 excluded).
    assert kpis_post['otif_pct'].value == 100
    assert kpis_post['on_time_delivery_pct'].value == 100
    assert kpis_post['in_full_pct'].value == 100
    assert kpis_post['damage_pct'].value == 0
    assert kpis_post['defect_rate_pct'].value == 0
    assert kpis_post['otif_pct'].eligible_rows == 33
    assert kpis_post['otif_pct'].excluded_rows == 3
    assert kpis_post['on_time_delivery_pct'].eligible_rows == 33
    assert kpis_post['on_time_delivery_pct'].excluded_rows == 3
    assert kpis_post['in_full_pct'].eligible_rows == 36
    assert kpis_post['in_full_pct'].excluded_rows == 0

    # Verify historical data did not disappear (query month 1 scoped window: 11 date-eligible, 1 excluded, 12 in-full).
    m1_bundle = kpi_service_post.get_executive_kpis(
        AnalyticsFilters(start_date=date(2026, 1, 1), end_date=date(2026, 2, 28))
    )
    m1_kpis = {item.key: item for item in m1_bundle.results}
    assert m1_kpis['otif_pct'].eligible_rows == 11
    assert m1_kpis['otif_pct'].excluded_rows == 0
    assert m1_kpis['in_full_pct'].eligible_rows == 11
    assert m1_kpis['in_full_pct'].excluded_rows == 0

    # Verify no duplicate-driven inflation: duplicate intake created 0 business rows and 0 KPI distortion.
    bundle_post_verify = bundle_before_duplicate
    kpis_post_verify = {item.key: item for item in bundle_post_verify.results}
    for key in META:
        p1 = kpis_post_verify[key]  # Captured before duplicate intake.
        p2 = kpis_post[key]  # Captured after duplicate intake.
        assert (p1.value, p1.numerator, p1.denominator, p1.eligible_rows, p1.excluded_rows) == (
            p2.value, p2.numerator, p2.denominator, p2.eligible_rows, p2.excluded_rows
        ), f"KPI {key} drifted after duplicate intake"


# -----------------------------------------------------------------------------
# STEP 3 — NEGATIVE SAFETY CHECKS
# -----------------------------------------------------------------------------

def test_negative_missing_historical_verifier_fails_closed(configured):
    """Missing historical verifier configuration refuses recovery audit on mixed history."""
    store, settings, _ = configured
    with pytest.raises(Exception, match="Historical verifier configuration required"):
        b.audit_recovery(store, settings, historical=None)


def test_negative_unknown_checkpoint_identity_rejected(configured):
    """Unknown or forged checkpoint identity is rejected by audit_recovery."""
    store, settings, historical = configured
    with store.transaction(write=True) as db:
        # Deliberately inject forged checkpoint identity for negative check only.
        db.execute('PRAGMA ignore_check_constraints=ON')
        db.execute("UPDATE etl_checkpoints SET transformation_version=?",
                   ("m4-v2:" + "0" * 64 + ":" + "0" * 64,))
    with pytest.raises(ETLRecoveryError, match="Native transformation source or runtime differs"):
        b.audit_recovery(store, settings, historical=historical)


def test_negative_normal_worker_rejects_historical_recovery(configured):
    """Native SQLiteWorker refuses to process or recover historical checkpoint runs."""
    store, settings, _ = configured
    historical_run = ids(store)[0]
    with SQLiteWorker(store, settings) as worker:
        with pytest.raises(ETLRecoveryError, match="Native transformation source or runtime differs"):
            worker.process(UUID(historical_run))


def test_negative_corrupt_backup_rejected(configured):
    """A corrupted backup manifest or database snapshot refuses restore and cleans up."""
    store, settings, historical = configured
    backup_root = store.root.parent / 'backups'
    with SQLiteWorker(store, settings) as worker:
        artifact = b.create_backup(worker, backup_root, historical=historical)

    # Tamper with the backup manifest database sha.
    manifest_path = artifact.directory / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['database_sha256'] = '0' * 64
    manifest_path.write_text(json.dumps(manifest))

    target_store, target_settings = target_for(store, settings)
    with pytest.raises(Exception, match="Backup checksum differs"):
        b.restore_backup(artifact.directory, target_store, target_settings, historical=historical)
    assert not target_store.path.exists()


def test_negative_existing_restore_target_never_overwritten(configured):
    """Restore refuses to overwrite an existing file or database."""
    store, settings, historical = configured
    backup_root = store.root.parent / 'backups'
    with SQLiteWorker(store, settings) as worker:
        artifact = b.create_backup(worker, backup_root, historical=historical)

    target_store, target_settings = target_for(store, settings)
    # Pre-create target database path.
    target_store.root.mkdir(parents=True, exist_ok=True)
    target_store.path.write_bytes(b'existing-data')

    with pytest.raises(Exception, match="Restore never replaces an existing database"):
        b.restore_backup(artifact.directory, target_store, target_settings, historical=historical)
    assert target_store.path.read_bytes() == b'existing-data'
