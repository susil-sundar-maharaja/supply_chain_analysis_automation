"""QUOTE-M3 slice 1: read-only quote lookup and all-in formatting (PRD §10.5, §16.3)."""
from decimal import Decimal

import pytest

from supply_chain_analytics.quotes.lookup import find_quote, format_quote
from supply_chain_analytics.quotes.repository import QuoteRepository
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.quotes.quote_support import TODAY, content, received_run


def add_quotes(store, *rows):
    """Load quote rows (HEADER order) through the real intake repository."""
    repo = QuoteRepository(store)
    outcome = repo.apply(received_run(repo), content(*rows), today=TODAY)
    assert outcome.applied
    return outcome


def lookup(store, carrier="CAR1", customer="C1"):
    with store.transaction(write=False) as db:
        return find_quote(db, carrier, customer, "Pune", "Mumbai")


def test_customer_quote_wins_over_all_customers_quote(permanent_db):
    store, _ = permanent_db
    add_quotes(store,
               ["CAR1", None, "Pune", "Mumbai", 10, 0, None, "2026-09-05"],
               ["CAR1", "C1", "Pune", "Mumbai", 12, 1.5, "fuel + toll", "2026-09-06"])
    quote = lookup(store)
    assert (quote.source, quote.rate, quote.extra, quote.all_in) == (
        "CUSTOMER", Decimal("12"), Decimal("1.5"), Decimal("13.5"))


def test_falls_back_to_all_customers_quote(permanent_db):
    store, _ = permanent_db
    add_quotes(store, ["CAR1", None, "Pune", "Mumbai", 10, 0, None, "2026-09-05"])
    quote = lookup(store)
    assert quote.source == "ALL" and quote.all_in == Decimal("10")


def test_no_quote_on_file_when_none_or_other_route_or_carrier(permanent_db):
    store, _ = permanent_db
    assert lookup(store) is None  # quote tables empty
    add_quotes(store, ["CAR1", None, "Pune", "Mumbai", 10, 0, None, "2026-09-05"])
    assert lookup(store, carrier="CAR2") is None
    with store.transaction(write=False) as db:
        assert find_quote(db, "CAR1", "C1", "Mumbai", "Pune") is None
    assert format_quote(None) == "no quote on file"


def test_format_shows_base_plus_extra_or_single_all_inclusive_number(permanent_db):
    store, _ = permanent_db
    add_quotes(store, ["CAR1", "C1", "Pune", "Mumbai", 12, 1.5, None, "2026-09-06"])
    assert format_quote(lookup(store)) == "quoted ₹12.00 + ₹1.50 extra = ₹13.50/kg all-in"
    add_quotes(store, ["CAR1", "C1", "Pune", "Mumbai", 13, 0, None, "2026-09-07"])
    assert format_quote(lookup(store)) == "quoted ₹13.00/kg all-in"


# --- slice 2: engine -> evidence -> rendered answer -> verifier -------------------------------------------------
from supply_chain_analytics.chatbot.answer import AnswerStatement
from supply_chain_analytics.chatbot.answer_templates import StatementCode, render_statement
from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.evidence import EvidenceBuilder
from supply_chain_analytics.chatbot.executor import PlanExecutionResult, ToolExecutionResult
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.chatbot.verifier import FinalVerificationRequest, FinalVerifier
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.kpi.models import AnalyticsFilters

_SHIP = """INSERT INTO shipments (shipment_id, order_line_id, carrier_id, vehicle_id, origin, destination, distance_km,
    pickup_date, promised_delivery_date, actual_delivery_date, shipped_quantity, delivered_quantity,
    damaged_quantity, freight_cost, transit_time_hours, turnaround_time_hours, delivery_delay_days, ingestion_run_id)
    SELECT ?, 'L1', ?, vehicle_id, 'Pune', 'Mumbai', distance_km, '2026-01-10', '2026-01-15', '2026-01-14',
    10, 10, 0, ?, ?, ?, 0, ingestion_run_id FROM shipments WHERE shipment_id='SH1'"""


def seed_three_carriers(store):
    """Actual cost/kg: CAR2 1.50 < CAR3 2.00 < CAR1 ~5.00 (CAR1 is the seeded carrier)."""
    with store.transaction(write=True) as db:
        for cid in ("CAR2", "CAR3"):
            db.execute("INSERT INTO carriers SELECT ?, ?, first_seen_run_id, last_seen_run_id FROM carriers "
                       "WHERE carrier_id='CAR1'", (cid, cid))
        db.execute(_SHIP, ("SH-CAR2", "CAR2", 3000, 48, 48))
        db.execute(_SHIP, ("SH-CAR3", "CAR3", 4000, 4, 4))


def answer_for(store):
    result = ReadOnlyAnalyticsEngine(store).execute(AnalyticsQueryRequest(
        operation=AnalyticsOperationType.RECOMMEND_CARRIER, priority="cost",
        filters=AnalyticsFilters(customer_ids=("C1",), origin="Pune", destination="Mumbai")))
    step = ToolExecutionResult(tool="recommend_carrier", args={}, status="SUCCESS", raw_payload=result)
    evidence = EvidenceBuilder(settings=Settings(_env_file=None)).build(
        PlanExecutionResult(is_success=True, step_results=(step,)), TurnContext(turn_id="q-turn"))
    ranks = sorted((r for r in evidence.records if r.evidence_kind == "CARRIER_RANKING"
                    and r.details["priority"] == "cost"), key=lambda r: r.details["rank"])
    stmts = tuple(AnswerStatement(statement_code=StatementCode.CARRIER_RANK_ITEM, evidence_ids=(r.evidence_id,))
                  for r in ranks)
    return result, evidence, ranks, stmts


def test_top3_answer_shows_quote_next_to_actual_without_reranking(permanent_db):
    store, _ = permanent_db
    seed_three_carriers(store)
    add_quotes(store,
               ["CAR2", "C1", "Pune", "Mumbai", 12, 1.5, "fuel + toll", "2026-09-06"],   # customer quote
               ["CAR3", None, "Pune", "Mumbai", 2, 0, None, "2026-09-06"])               # all-customers, all-in
    result, evidence, ranks, stmts = answer_for(store)
    assert [r.details["carrier_id"] for r in ranks] == ["CAR2", "CAR3", "CAR1"]  # quotes never re-rank
    texts = [render_statement(s, evidence) for s in stmts]
    assert "at 1.5 currency/kg" in texts[0]  # actual rate (30.00 over 20 kg) stays beside the quote
    assert "quoted ₹12.00 + ₹1.50 extra = ₹13.50/kg all-in" in texts[0]
    assert "quoted ₹2.00/kg all-in" in texts[1]
    assert "no quote on file" in texts[2]
    assert all("fuel" not in t and "toll" not in t for t in texts)
    assert all("fuel" not in repr(r.details) for r in ranks)  # free-text note never enters evidence


def test_verifier_accepts_quote_from_table_and_rejects_a_different_number(permanent_db):
    store, _ = permanent_db
    seed_three_carriers(store)
    add_quotes(store, ["CAR2", "C1", "Pune", "Mumbai", 12, 1.5, None, "2026-09-06"])
    _, evidence, _, stmts = answer_for(store)
    text = render_statement(stmts[0], evidence)

    def verify(candidate):
        return FinalVerifier().verify(FinalVerificationRequest(
            statements=stmts[:1], raw_text=candidate, final_text=candidate, evidence_store=evidence,
            token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id="q-turn")))

    assert verify(text).is_valid is True
    forged = verify(text.replace("13.50", "11.75"))
    assert forged.is_valid is False and "NUMERIC_MISMATCH" in forged.reason_codes


def test_answer_without_any_quote_content_says_no_quote_on_file(permanent_db):
    store, _ = permanent_db
    seed_three_carriers(store)
    _, evidence, _, stmts = answer_for(store)
    assert all("no quote on file" in render_statement(s, evidence) for s in stmts)
