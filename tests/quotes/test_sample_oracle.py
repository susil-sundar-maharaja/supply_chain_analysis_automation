"""S9: the generated sample quotations through the real intake into a temp DB (oracle test).

Reads ``data/quotes/sample/*.xlsx`` and the sample shipment CSV READ ONLY (files are copied
into a private temp inbox). ``quotation_issue_manifest.csv`` is used here only as a test
oracle, never as business input. Known entities are the sample shipment CSV's carriers,
customers, origins and destinations, loaded into the temp DB through the real M4/M5
processor as one tiny synthetic shipment per customer.

Expected figures (generator: 12 carriers x 175 good rows, 4 files with 10 appended bad
rows, 2 update files x 10 rows dated after the base quotes): 2,100 current quotes,
20 REPLACED history rows, 10 quarantined rows exactly at the manifest (file, row).
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path

import pytest

from supply_chain_analytics.quotes.intake import QuoteIntakeService
from supply_chain_analytics.quotes.repository import QuoteRepository

from tests.quotes.quote_support import TODAY, load_shipments, make_quote_env
from tests.sqlite_fixture_rows import fixture_rows

PROJECT = Path(__file__).resolve().parents[2]
SAMPLE = PROJECT / "data" / "quotes" / "sample"
SHIPMENTS = PROJECT / "data" / "sample" / "manufacturing_supply_chain_100k.csv"
MANIFEST = SAMPLE / "quotation_issue_manifest.csv"
pytestmark = pytest.mark.skipif(not (MANIFEST.is_file() and SHIPMENTS.is_file()),
                                reason="sample quotations or sample shipment CSV not present")

# Oracle mapping from the manifest's issue_type to the intake reason code (test-only).
ISSUE_CODES = {
    "unknown_carrier": "UNKNOWN_CARRIER", "unknown_customer": "UNKNOWN_CUSTOMER",
    "zero_rate": "NON_POSITIVE_RATE", "negative_rate": "NON_POSITIVE_RATE",
    "negative_extra_charge": "NEGATIVE_EXTRA_CHARGE", "future_date": "FUTURE_QUOTE_DATE",
    "invalid_date": "INVALID_QUOTE_DATE", "blank_origin": "MISSING_ORIGIN",
}


def digests():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(SAMPLE.iterdir()) if p.is_file()}


@pytest.fixture(scope="module")
def entities():
    carriers, customers, origins, destinations = set(), set(), set(), set()
    with SHIPMENTS.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            carriers.add(row["carrier_id"]); customers.add(row["customer_id"])
            origins.add(row["origin"]); destinations.add(row["destination"])
    return tuple(sorted(x for x in s if x) for s in (carriers, customers, origins, destinations))


def seed_rows(entities):
    carriers, customers, origins, destinations = entities
    template = dict(fixture_rows()[0])
    rows = []
    for i, customer in enumerate(customers):
        serial = 7_100_001 + i
        origin = origins[i % len(origins)]
        destination = destinations[i % len(destinations)]
        carrier = carriers[i % len(carriers)]
        rows.append({**template, "order_id": f"ORD{serial}", "order_line_id": f"ORD{serial}-01",
                     "shipment_id": f"SHP{serial}", "production_order_id": f"PROD{serial}",
                     "customer_id": customer, "customer_name": f"Customer {customer}",
                     "carrier_id": carrier, "carrier_name": f"Carrier {carrier}",
                     "origin": origin, "destination": destination})
    return rows


@pytest.fixture
def seeded(tmp_path, entities):
    env = make_quote_env(tmp_path)
    load_shipments(env, seed_rows(entities))
    with env.store.transaction() as db:
        loaded = tuple(db.execute(sql).fetchone()[0] for sql in (
            "SELECT count(*) FROM carriers", "SELECT count(*) FROM customers",
            "SELECT count(DISTINCT origin) FROM shipments", "SELECT count(DISTINCT destination) FROM shipments"))
    assert loaded == tuple(len(s) for s in entities) == (12, 250, 8, 20)
    service = QuoteIntakeService(env.settings, QuoteRepository(env.store), today=lambda: TODAY)
    service.ensure_directories()
    return env, service


def feed(env, service, names):
    results = []
    for name in names:
        target = env.settings.quote_input_folder / name
        shutil.copyfile(SAMPLE / name, target)
        results.append(service.process_and_apply(target))
    return results


def base_and_updates():
    names = sorted(p.name for p in SAMPLE.glob("CAR*_quotation_*.xlsx"))
    return [n for n in names if "_update_" not in n], [n for n in names if "_update_" in n]


def quarantine(env):
    with env.store.transaction() as db:
        return sorted(tuple(r) for r in db.execute(
            "SELECT r.original_filename, q.source_row_number, q.reason_code FROM quote_quarantine q "
            "JOIN quote_intake_runs r ON r.intake_run_id = q.intake_run_id"))


def scalar(env, sql):
    with env.store.transaction() as db:
        return db.execute(sql).fetchone()[0]


def test_sample_in_generation_order_matches_the_manifest_oracle(seeded):
    env, service = seeded
    before = digests()
    base, updates = base_and_updates()
    assert (len(base), len(updates)) == (12, 2)
    results = feed(env, service, base + updates)
    assert [r.status for r in results] == ["APPLIED"] * 14
    with MANIFEST.open(newline="", encoding="utf-8") as stream:
        expected = sorted((row["file"], int(row["row_number"]), ISSUE_CODES[row["issue_type"]])
                          for row in csv.DictReader(stream))
    assert len(expected) == 10 and quarantine(env) == expected
    assert scalar(env, "SELECT count(*) FROM carrier_quotes") == 2100
    assert scalar(env, "SELECT count(*) FROM carrier_quote_history WHERE history_reason='REPLACED'") == 20
    assert scalar(env, "SELECT count(*) FROM carrier_quote_history WHERE history_reason='OLDER_IN_FILE'") == 0
    assert scalar(env, """SELECT count(*) FROM carrier_quotes c JOIN quote_intake_runs r
        ON r.intake_run_id = c.intake_run_id WHERE r.original_filename LIKE '%_update_%'""") == 20
    assert scalar(env, "SELECT sum(source_row_count) FROM quote_intake_runs") == 2130
    assert scalar(env, "SELECT sum(replaced_row_count) FROM quote_intake_runs") == 20
    assert digests() == before


def test_sample_in_reverse_order_puts_the_20_base_rows_in_older_than_current(seeded):
    env, service = seeded
    base, updates = base_and_updates()
    results = feed(env, service, updates + base)
    assert [r.status for r in results] == ["APPLIED"] * 14
    reasons = [code for _f, _r, code in quarantine(env)]
    assert reasons.count("OLDER_THAN_CURRENT") == 20 and len(reasons) == 30
    assert scalar(env, "SELECT count(*) FROM carrier_quotes") == 2100
    assert scalar(env, "SELECT count(*) FROM carrier_quote_history") == 0
