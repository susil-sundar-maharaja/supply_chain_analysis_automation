"""CHAT-FIX-3: carrier questions with the model's own step, city aliases, and an unknown destination.

Live case: "i want to send 1500kg shipment to evergreen products pvt ltd, from bangalore plant to their
pune plant". The model wrote its own step (nested route, quantity object, priority null) and the
executor crashed on priority=None; "Bangalore" is "Bengaluru" in the data; the customer receives only at
Kochi, so Pune was replaced silently.
Seams: PlanValidator.validate, PlanExecutor (engine boundary faked), match_plant_reply, ChatbotHarness.run_turn.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType, RouteAnalysisItem
from supply_chain_analytics.chatbot.executor import PlanExecutor
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import HarnessRequest
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.planner import PlanValidator
from supply_chain_analytics.chatbot.plant_choice import match_plant_reply
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_agent_fix_p2a import _harness
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.chatbot.test_harness import test_env  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

LANES = (("Bengaluru", "Kochi"), ("Pune", "Kochi"), ("Delhi", "Kochi"))


# --- A: code owns the recommend_carrier step, whatever the model wrote ---

def _model_step_output():
    route = {"origin": "Bangalore", "destination": "Pune"}
    return {
        "interpretation": {
            "intent": "recommend_carrier",
            "entities": {"customer": "CUST_1", "route": route, "quantity": {"value": 1500, "unit": "kg"},
                         "priority": None},
            "missing_required": ["period"],
        },
        "plan": [{"tool": "recommend_carrier", "args": {"customer": "CUST_1", "route": route,
                                                        "quantity": {"value": 1500, "unit": "kg"},
                                                        "priority": None}}],
        "clarification": None,
    }


def _validate(output):
    catalog = TokenCatalog()
    catalog.register_customer("CUS0154", "Evergreen Products C154 Pvt Ltd")
    return PlanValidator(clock=lambda: date(2026, 12, 13), settings=Settings(_env_file=None)).validate(
        output, "send 1500kg to CUST_1, from bangalore plant to their pune plant", catalog, SessionContext())


def test_model_written_carrier_step_is_replaced_by_the_code_built_step():
    result = _validate(_model_step_output())
    assert result.is_valid, result.error_message
    assert [s.args for s in result.validated_plan.plan] == [
        {"customer": "CUST_1", "origin": "Bangalore", "destination": "Pune", "quantity": 1500}]


def test_other_model_steps_are_kept_only_the_carrier_step_is_rebuilt():
    output = _model_step_output()
    output["plan"].append({"tool": "kpi_value", "args": {"kpi_key": "otif_pct", "customer": "CUST_1"}})
    plan = _validate(output).validated_plan
    assert [s.tool for s in plan.plan] == ["kpi_value", "recommend_carrier"]
    assert plan.plan[1].args == {"customer": "CUST_1", "origin": "Bangalore", "destination": "Pune",
                                 "quantity": 1500}


# --- Fake engine at the analytics boundary ---

class _Engine:
    def __init__(self, lanes):
        self.lanes, self.requests = lanes, []

    def execute(self, request):
        self.requests.append(request)
        if request.operation == AnalyticsOperationType.ROUTE_ANALYSIS:
            return SimpleNamespace(route_analyses=tuple(
                RouteAnalysisItem(rank=i + 1, origin=o, destination=d, shipment_count=10,
                                  total_freight_cost=Decimal(1), total_shipped_kg=Decimal(1),
                                  freight_cost_per_kg=None, average_transit_time=None,
                                  average_delivery_delay=None)
                for i, (o, d) in enumerate(self.lanes)))
        return SimpleNamespace(comparison=(object(),), items=(), general_limitations=())


def _recommend(args, lanes=LANES):
    engine = _Engine(lanes)
    executor = PlanExecutor(engine=engine, settings=Settings(_env_file=None))
    result = executor._dispatch_engine("recommend_carrier", {"customer": "CUS0154", **args})
    return result, [r for r in engine.requests if r.operation == AnalyticsOperationType.RECOMMEND_CARRIER][0]


def test_null_priority_is_treated_as_unset_not_a_crash():
    result, request = _recommend({"origin": "Bengaluru", "priority": None})
    assert result.status == "SUCCESS"
    assert request.priority == "cost"


def test_blank_or_invalid_quantity_is_treated_as_unset_not_a_crash():
    for quantity in ({"value": None, "unit": "kg"}, "about fifteen hundred"):
        result, request = _recommend({"origin": "Bengaluru", "quantity": quantity})
        assert result.status == "SUCCESS" and request.quantity is None


# --- B: common city names map to the data's names ---

def test_bangalore_is_bengaluru_in_the_route():
    _, request = _recommend({"origin": "bangalore"})
    assert (request.origin, request.destination) == ("Bengaluru", "Kochi")


def test_plant_reply_accepts_the_common_city_name():
    assert match_plant_reply("bangalore", ("Bengaluru", "Delhi", "Pune")) == "Bengaluru"
    assert match_plant_reply("from bombay", ("Mumbai", "Pune")) == "Mumbai"


def test_question_naming_the_plant_by_its_common_name_is_not_asked(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response({
        "interpretation": {"intent": "recommend_carrier",
                           "entities": {"customer": "CUST_1", "quantity": {"value": 1500, "unit": "kg"}},
                           "missing_required": ["route"]},
        "plan": [], "clarification": "Which origin?"})
    harness, _ = _harness(test_env, gateway)
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: LANES)
    resp = harness.run_turn(HarnessRequest(
        user_question="send 1500 kg to Evergreen Products C154 Pvt Ltd from bangalore", turn_id="cf3-1",
        session_context=SessionContext(), token_catalog=TokenCatalog(),
        known_customers={"CUS0154": "Evergreen Products C154 Pvt Ltd"}, known_carriers={}))
    assert "which plant" not in resp.rendered_text.casefold()


# --- C: a destination the customer never receives at is disclosed, not replaced silently ---

def test_unknown_destination_answers_for_the_real_one_with_a_notice():
    result, request = _recommend({"origin": "Bangalore", "destination": "Pune"})
    assert (request.origin, request.destination) == ("Bengaluru", "Kochi")
    notices = [lim.description for lim in result.limitations]
    assert ("This customer receives shipments at Kochi in the data, not Pune; "
            "showing Bengaluru -> Kochi.") in notices


def test_matching_destination_or_plant_named_as_destination_has_no_notice():
    result, _ = _recommend({"origin": "Bengaluru", "destination": "kochi"})
    assert result.limitations == ()
    result, request = _recommend({"destination": "pune"})  # "to their Pune plant" with no other origin
    assert (request.origin, request.destination) == ("Pune", "Kochi") and result.limitations == ()


# --- D: the answer model said "no data" although code found carrier rankings (caught live) ---

from supply_chain_analytics.chatbot.answer import AnswerGenerationRequest, AnswerGenerator  # noqa: E402
from supply_chain_analytics.chatbot.answer_templates import StatementCode  # noqa: E402
from supply_chain_analytics.chatbot.gateway import TurnContext  # noqa: E402
from tests.chatbot.test_chat_fix_1 import RANKS  # noqa: E402


def _answer(statements):
    gateway = FakeLLMGateway()
    gateway.queue_response({"statements": statements})
    return AnswerGenerator(gateway, Settings(_env_file=None)).generate(AnswerGenerationRequest(
        user_question="send 1500kg to CUST_1", evidence_store=RANKS, token_catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="d1")))


def test_no_data_answer_with_carrier_rankings_shows_every_ranking_instead():
    result = _answer([{"statement_code": "NO_DATA", "evidence_ids": []}])
    assert [(s.statement_code, s.evidence_ids) for s in result.statements] == [
        (StatementCode.CARRIER_RANK_ITEM, (ev,)) for ev in ("E1", "E2", "E3", "E4")]
    assert "not available" not in result.raw_text.casefold()


def test_empty_answer_with_carrier_rankings_shows_every_ranking():
    result = _answer([])
    assert [s.evidence_ids for s in result.statements] == [("E1",), ("E2",), ("E3",), ("E4",)]


# --- E: the model sometimes keeps the word "plant" in the city (caught live: "Bangalore plant") ---

def test_city_with_plant_or_their_words_still_matches_the_lane():
    result, request = _recommend({"origin": "Bangalore plant", "destination": "their Pune plant"})
    assert (request.origin, request.destination) == ("Bengaluru", "Kochi")
    assert ("This customer receives shipments at Kochi in the data, not Pune; "
            "showing Bengaluru -> Kochi.") in [lim.description for lim in result.limitations]


def test_canonical_city_strips_place_words_only():
    from supply_chain_analytics.chatbot.plant_choice import canonical_city
    assert canonical_city("Pune Plant") == "Pune"
    assert canonical_city("our Chennai factory") == "Chennai"
    assert canonical_city("the Kochi warehouse") == "Kochi"
    assert canonical_city("Surat") == "Surat"


def test_kpi_lines_instead_of_rankings_are_replaced_by_every_ranking():
    # Caught live: the model answered a carrier question with KPI_VALUE lines that name no carrier.
    result = _answer([{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]},
                      {"statement_code": "CARRIER_VEHICLE_NOTE", "evidence_ids": []}])
    codes = [(s.statement_code, s.evidence_ids) for s in result.statements]
    assert codes[:4] == [(StatementCode.CARRIER_RANK_ITEM, (ev,)) for ev in ("E1", "E2", "E3", "E4")]
    assert (StatementCode.CARRIER_VEHICLE_NOTE, ()) in codes
    assert all(code != StatementCode.KPI_VALUE for code, _ in codes)


def test_mixed_question_keeps_the_kpi_line_backed_by_its_own_step():
    # Advisor G1: a kpi_value step next to the carrier step keeps its answer beside the rankings.
    from supply_chain_analytics.chatbot.evidence import EvidenceStore, TurnEvidenceRecord
    kpi = TurnEvidenceRecord(evidence_id="E9", turn_id="g", source_step=2, source_tool="kpi_value",
                             metric_name="otif_pct", value="83.33", unit="%", is_supported=True)
    store = EvidenceStore(records=(*RANKS.records, kpi), total_bytes=1024)
    gateway = FakeLLMGateway()
    gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E9"]}]})
    result = AnswerGenerator(gateway, Settings(_env_file=None)).generate(AnswerGenerationRequest(
        user_question="send 1500kg to CUST_1 and what is its OTIF", evidence_store=store,
        token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id="g1")))
    codes = [(s.statement_code, s.evidence_ids) for s in result.statements]
    assert codes[:4] == [(StatementCode.CARRIER_RANK_ITEM, (ev,)) for ev in ("E1", "E2", "E3", "E4")]
    assert (StatementCode.KPI_VALUE, ("E9",)) in codes
