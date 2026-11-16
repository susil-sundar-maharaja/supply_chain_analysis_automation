"""Original tiny SQLite fixtures, separated from legacy PostgreSQL test runners.

Row values, CSV encoding, synthetic evidence and provider replies are copied
unchanged from the original parity and AI helpers; no protected sample is read.
"""
import csv
import sqlite3
import io
from datetime import date
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS

def require(condition, message):
    if not condition:
        raise AssertionError(message)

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

def fixture_bytes():
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(fixture_rows())
    return stream.getvalue().encode()

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from supply_chain_analytics.ai.evidence_core import assemble_evidence
from supply_chain_analytics.kpi.models import AnalyticsFilters, KPIBundle, KPIResult
from supply_chain_analytics.kpi.metadata import META


class FakeM6:
    def _bundle(self, domain, filters, keys):
        return KPIBundle(domain, filters, tuple(KPIResult(
            key, META[key][0], Decimal("12.50"), META[key][1], 25, 200,
            200, 3, 2, filters.start_date, filters.end_date, META[key][2],
            Decimal("10.00"), Decimal("2.50"), Decimal("25.00"),
        ) for key in keys))

    def get_manufacturing_kpis(self, filters):
        return self._bundle("manufacturing", filters, list(META)[3:9])

    def get_inventory_kpis(self, filters):
        return self._bundle("inventory", filters, list(META)[9:12])

    def get_delivery_freight_kpis(self, filters):
        return self._bundle("delivery_freight", filters, list(META)[:3] + list(META)[12:])

    def get_otif_trend(self, filters, interval):
        return ()

    def get_production_trend(self, filters, interval):
        return ()

    def get_stockout_by_warehouse(self, filters):
        return ()

    def get_freight_by_carrier(self, filters):
        return ()


def make_snapshot(run_id=None, filters=AnalyticsFilters()):
    return assemble_evidence(
        run_id or uuid4(), filters, FakeM6(), (),
        captured_at=datetime(2026, 10, 14, tzinfo=timezone.utc),
    )


def finding(**changes):
    value = {
        "title": "Delivery signal", "observation": "The delivery KPI may warrant review",
        "evidence_ids": ["kpi:otif_pct"], "uncertainty": "",
        "suggested_check": "Check the underlying delivery records",
    }
    value.update(changes)
    return value


def insight(**changes):
    value = {
        "executive_summary": finding(), "positive_signals": [], "risks": [],
        "possible_drivers": [], "recommended_checks": [],
        "data_quality_caveats": [],
    }
    value.update(changes)
    return value


def sdk_response(content, *, finish_reason="stop", refusal=None, usage=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            finish_reason=finish_reason,
            message=SimpleNamespace(content=content, refusal=refusal, tool_calls=None),
        )],
        usage=usage,
    )


def _insert_run(db, run_id):
    value = str(run_id)
    db.execute("INSERT INTO ingestion_runs(ingestion_run_id,source_type,original_filename,status) VALUES (?,'folder','small.csv','RECEIVED')", (value,))
    return value

def _insert_business_fixture(db: sqlite3.Connection) -> str:
    run = _insert_run(db, uuid4())
    for statement, values in (
        ("INSERT INTO customers VALUES (?, ?, ?, ?, ?)",
         ("C-1", "Customer", "OEM", run, run)),
        ("INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)",
         ("P-1", "Product", "Category", 1_000, run, run)),
        ("INSERT INTO suppliers VALUES (?, ?, ?, ?, ?, ?, ?)",
         ("S-1", "Supplier", "City", 3, 450, run, run)),
        ("INSERT INTO plants VALUES (?, ?, ?, ?)",
         ("PL-1", "City", run, run)),
        ("INSERT INTO warehouses VALUES (?, ?, ?, ?)",
         ("W-1", "City", run, run)),
        ("INSERT INTO carriers VALUES (?, ?, ?, ?)",
         ("CA-1", "Carrier", run, run)),
        ("INSERT INTO vehicles VALUES (?, ?, ?, ?, ?)",
         ("V-1", "Truck", 100_000, run, run)),
        ("INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
         ("O-1", "C-1", "2026-01-01", "OPEN", run)),
        ("INSERT INTO order_lines VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
         ("L-1", "O-1", "P-1", "S-1", 10, 1_250, 12_500,
          1_000, 10_000, run)),
        ("""INSERT INTO production_records VALUES
            (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         ("PR-1", "L-1", "PL-1", 10, 9, "2026-01-01",
          "2026-01-01", "2026-01-02", "2026-01-02", 1, 20, run)),
        ("""INSERT INTO inventory_fulfillment (
            order_line_id, warehouse_id, opening_stock, received_quantity,
            available_stock, dispatched_quantity, closing_stock,
            reorder_level, stockout_flag, ingestion_run_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         ("L-1", "W-1", 20, 5, 25, 10, 15, 20, 0, run)),
        ("""INSERT INTO shipments VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?, ?
        )""",
         ("SH-1", "L-1", "CA-1", "V-1", "City A", "City B", 1_200,
          "2026-01-08", "2026-01-10", "2026-01-09", 6, 6, 0,
          "DELIVERED", 10_000, 166_667,
          "2026-01-08T08:00:00.000000", "2026-01-09T08:00:00.000000",
          2_400, 2_400, 1, 1, 1, 6_000, 0, 0, None, run)),
    ):
        db.execute(statement, values)
    return run


def prohibit_postgresql(monkeypatch, forbidden):
    """Fail before driver import; also guard a driver loaded by legacy tests.

    libpq can connect outside Python's socket API, so socket patching alone is
    insufficient. Inspecting sys.modules never imports an installed driver.
    """
    import importlib.abc
    import sys

    class DriverBlocker(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split('.')[0] in {'psycopg', 'psycopg_binary'}:
                forbidden()
    monkeypatch.setattr(sys, 'meta_path', [DriverBlocker(), *sys.meta_path])
    driver = sys.modules.get('psycopg')
    if driver is not None:
        monkeypatch.setattr(driver, 'connect', forbidden)
        monkeypatch.setattr(driver.Connection, 'connect', forbidden)


# Unchanged SDK fakes from the legacy test module, without its service imports.
import json
import httpx
from groq import APIStatusError, RateLimitError
from pydantic import SecretStr
from supply_chain_analytics.ai.provider import GroqProvider

class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def fake_provider(*replies, sleep=None):
    completions = FakeCompletions(replies)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = GroqProvider(SecretStr("synthetic-test-key"), client=client,
                            sleep=sleep or (lambda _: None))
    return provider, completions


def response(payload=None, **kwargs):
    return sdk_response(json.dumps(coded_insight() if payload is None else payload), **kwargs)


def coded_finding(**changes):
    value = {
        "observation_code": "EXEC_KPI_AVAILABLE",
        "uncertainty_code": "NONE",
        "evidence_ids": ["kpi:otif_pct"],
    }
    value.update(changes)
    return value


def coded_insight(**changes):
    value = {
        "executive_summary": coded_finding(), "positive_signals": [], "risks": [],
        "possible_drivers": [], "recommended_checks": [],
        "data_quality_caveats": [],
    }
    value.update(changes)
    return value


def status_error(code, retry_after=None):
    request = httpx.Request("POST", "https://synthetic.invalid/chat")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    received = httpx.Response(code, request=request, headers=headers)
    cls = RateLimitError if code == 429 else APIStatusError
    return cls("synthetic error body that must never escape", response=received, body={})


