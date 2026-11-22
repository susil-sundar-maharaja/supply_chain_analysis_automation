"""CHAT-FIX-1: customer mentions without the exact catalog name are resolved by code, not the LLM.

Catalog names carry a code ("Omega Engineering C038 Pvt Ltd"); users type "omega engineering pvt ltd".
One match is tokenized; several matches get a code-built clarification with no LLM call; the reply
("C038") continues the original question.
"""
from __future__ import annotations

from supply_chain_analytics.chatbot.customer_mentions import match_customer_mention
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import HarnessRequest
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from tests.chatbot.test_agent_fix_p2a import _harness
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.chatbot.test_harness import test_env  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

CUSTOMERS = {
    "CUS0038": "Omega Engineering C038 Pvt Ltd",
    "CUS0238": "Omega Engineering C238 Pvt Ltd",
    "CUS0218": "Omega Industries C218 Pvt Ltd",
    "CUS0041": "Zenith Motors C041 Pvt Ltd",
}
QUESTION = "i want to send a shipment to omega engineering pvt ltd around 1500kg to their ahmedabad plant"
_CLARIFY = {
    "interpretation": {"intent": "clarify", "entities": {}, "missing_required": ["priority"]},
    "plan": [],
    "clarification": "Which priority: cost, speed or OTIF?",
}


def test_name_without_code_matches_every_customer_with_that_name():
    match = match_customer_mention(QUESTION, CUSTOMERS)
    assert match.customer_ids == ("CUS0038", "CUS0238")
    assert match.phrase.casefold() == "omega engineering pvt ltd"


def test_code_or_id_picks_one_customer():
    assert match_customer_mention("ship to omega engineering c038", CUSTOMERS).customer_ids == ("CUS0038",)
    assert match_customer_mention("carrier for CUS0238 please", CUSTOMERS).customer_ids == ("CUS0238",)
    assert match_customer_mention("best carrier for Zenith Motors", CUSTOMERS).customer_ids == ("CUS0041",)


def test_unrelated_question_matches_nothing():
    assert match_customer_mention("What is OTIF last month?", CUSTOMERS).customer_ids == ()
    assert match_customer_mention("ship to omega", CUSTOMERS).customer_ids == ()


def test_several_matches_ask_which_customer_without_any_llm_call(test_env):
    gateway = FakeLLMGateway()
    harness, audit_sink = _harness(test_env, gateway)
    context = SessionContext()
    resp = harness.run_turn(HarnessRequest(user_question=QUESTION, turn_id="cf1-1", session_context=context,
                                           token_catalog=TokenCatalog(), known_customers=CUSTOMERS,
                                           known_carriers={}))
    assert resp.is_clarification is True and gateway.history == []
    assert 'Omega Engineering C038 Pvt Ltd' in resp.rendered_text
    assert 'Omega Engineering C238 Pvt Ltd' in resp.rendered_text
    assert 'C038' in resp.rendered_text
    record = audit_sink.get_records()[0]
    assert 'Omega' not in repr(record)


def test_reply_with_code_continues_the_original_question_tokenized(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_CLARIFY)
    harness, _ = _harness(test_env, gateway)
    context = SessionContext()
    common = dict(session_context=context, known_customers=CUSTOMERS, known_carriers={})
    harness.run_turn(HarnessRequest(user_question=QUESTION, turn_id="cf1-2", token_catalog=TokenCatalog(), **common))
    harness.run_turn(HarnessRequest(user_question="C038", turn_id="cf1-3", token_catalog=TokenCatalog(), **common))
    assert len(gateway.history) == 1
    prompt = ' '.join(str(m.get('content', '')) for m in gateway.history[0][0].messages)
    assert '1500kg' in prompt and 'ahmedabad' in prompt
    assert 'CUST_1' in prompt and 'omega' not in prompt.casefold()


def test_single_partial_match_is_tokenized_before_the_planner(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_CLARIFY)
    harness, _ = _harness(test_env, gateway)
    harness.run_turn(HarnessRequest(user_question="cheapest carrier for zenith motors pvt ltd from Pune",
                                    turn_id="cf1-4", session_context=SessionContext(),
                                    token_catalog=TokenCatalog(), known_customers=CUSTOMERS, known_carriers={}))
    prompt = ' '.join(str(m.get('content', '')) for m in gateway.history[0][0].messages)
    assert 'CUST_1' in prompt and 'zenith' not in prompt.casefold()


# --- C: a city the user calls the destination but that is one of the customer's dispatch origins ---

from decimal import Decimal  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from supply_chain_analytics.chatbot.contracts import RouteAnalysisItem  # noqa: E402
from supply_chain_analytics.chatbot.executor import PlanExecutor  # noqa: E402
from supply_chain_analytics.config.settings import Settings  # noqa: E402
from supply_chain_analytics.kpi.models import AnalyticsFilters  # noqa: E402


class _LaneEngine:
    def __init__(self, lanes):
        self.lanes, self.requests = lanes, []

    def execute(self, request):
        self.requests.append(request)
        return SimpleNamespace(route_analyses=tuple(
            RouteAnalysisItem(rank=i + 1, origin=o, destination=d, shipment_count=10, total_freight_cost=Decimal(1),
                              total_shipped_kg=Decimal(1), freight_cost_per_kg=None, average_transit_time=None,
                              average_delivery_delay=None)
            for i, (o, d) in enumerate(self.lanes)))


def _align(lanes, **filters):
    executor = PlanExecutor(engine=_LaneEngine(lanes), settings=Settings(_env_file=None))
    return executor._align_route(AnalyticsFilters(customer_ids=("CUS0038",), **filters))


LANES = [("Ahmedabad", "Nagpur"), ("Delhi", "Nagpur"), ("Pune", "Nagpur")]


def test_destination_that_is_a_dispatch_origin_becomes_the_origin_with_the_real_destination():
    aligned = _align(LANES, destination="ahmedabad")
    assert (aligned.origin, aligned.destination) == ("Ahmedabad", "Nagpur")


def test_real_destination_and_known_origin_are_kept_with_canonical_case():
    aligned = _align(LANES, origin="pune", destination="nagpur")
    assert (aligned.origin, aligned.destination) == ("Pune", "Nagpur")


def test_unknown_city_is_left_unchanged_for_the_engine_to_report():
    aligned = _align(LANES, destination="Surat")
    assert (aligned.origin, aligned.destination) == (None, "Surat")


def test_no_customer_or_no_route_means_no_lane_lookup():
    engine = _LaneEngine(LANES)
    executor = PlanExecutor(engine=engine, settings=Settings(_env_file=None))
    executor._align_route(AnalyticsFilters(destination="Ahmedabad"))
    executor._align_route(AnalyticsFilters(customer_ids=("CUS0038",)))
    assert engine.requests == []


def test_planner_prompt_says_recommend_carrier_needs_only_the_customer():
    from supply_chain_analytics.chatbot.planner import PLANNER_SYSTEM_PROMPT
    text = PLANNER_SYSTEM_PROMPT.casefold()
    assert 'recommend_carrier needs only the customer' in text
    assert 'do not ask for product' in text


# --- D: planner structure slip and needless clarification for carrier questions ---

from datetime import date as _date  # noqa: E402

from supply_chain_analytics.chatbot.intent import IntentKind  # noqa: E402
from supply_chain_analytics.chatbot.planner import PlanValidator  # noqa: E402


def _recommend_output(**top):
    output = {
        "interpretation": {
            "entities": {"customer": "CUST_1", "quantity": {"value": 1500, "unit": "kg"},
                         "route": {"origin": None, "destination": "Ahmedabad"}, "priority": None},
            "missing_required": ["route.origin", "product", "priority", "period"],
        },
        "plan": [],
        "clarification": "Could you provide the origin, product, priority and period?",
    }
    output.update(top)
    return output


def _validate(output):
    catalog = TokenCatalog()
    catalog.register_customer("CUS0038", "Omega Engineering C038 Pvt Ltd")
    return PlanValidator(clock=lambda: _date(2026, 11, 22), settings=Settings(_env_file=None)).validate(
        output, "send 1500kg to CUST_1 to their ahmedabad plant", catalog, SessionContext())


def test_intent_placed_beside_interpretation_is_accepted():
    result = _validate(_recommend_output(intent="recommend_carrier"))
    assert result.is_valid, result.error_message
    assert result.validated_plan.interpretation.intent == IntentKind.RECOMMEND_CARRIER


def test_carrier_question_with_a_customer_runs_recommend_carrier_without_asking():
    plan = _validate(_recommend_output(intent="recommend_carrier")).validated_plan
    assert [step.tool for step in plan.plan] == ["recommend_carrier"]
    assert plan.plan[0].args == {"customer": "CUST_1", "destination": "Ahmedabad", "quantity": 1500}
    assert plan.clarification is None and plan.interpretation.missing_required == ()


def test_carrier_question_in_pieces_still_asks_because_code_needs_a_product():
    output = _recommend_output(intent="recommend_carrier")
    output["interpretation"]["entities"]["quantity"] = {"value": 20, "unit": "pieces"}
    result = _validate(output)
    # The existing rule (pieces need a product) rejects it; code never builds a step from pieces.
    assert not result.is_valid or result.validated_plan.plan == ()


def test_flat_output_without_interpretation_object_is_accepted():
    nested = _recommend_output(intent="recommend_carrier")["interpretation"]
    flat = {"intent": "recommend_carrier", **nested, "plan": [], "clarification": "Which destination?"}
    result = _validate(flat)
    assert result.is_valid, result.error_message
    assert [step.tool for step in result.validated_plan.plan] == ["recommend_carrier"]


# --- E: the Answer agent is told what each statement code means and how to answer carrier rankings ---

def test_answer_prompt_lists_every_statement_code_with_its_meaning_and_the_ranking_rule():
    from supply_chain_analytics.chatbot.answer import answer_system_prompt
    from supply_chain_analytics.chatbot.answer_templates import STATEMENT_CATALOG
    prompt = answer_system_prompt()
    for code, spec in STATEMENT_CATALOG.items():
        assert f"{code.value}: {spec.description}" in prompt
    assert 'one CARRIER_RANK_ITEM for each "Carrier Ranking" line' in prompt


# --- F: transit time is stored scaled by 100 and must be decoded in carrier comparison ---

from tests.chatbot.test_engine import permanent_db  # noqa: E402,F401,F811


def test_carrier_speed_uses_decoded_transit_hours(permanent_db):  # noqa: F811
    from supply_chain_analytics.chatbot.carrier_comparison import compare
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET transit_time_hours=10369 WHERE carrier_id='CAR1'")  # 103.69 hours
    with store.transaction(write=False) as db:
        rows = compare(db, 'C1', ('CAR1',), _date(2026, 1, 1), _date(2026, 1, 31))
    speed = next(m for m in rows if m.key == 'average_transit_time')
    assert speed.raw == Decimal('103.69')


# --- G: carrier rankings read well and cover cost, speed and OTIF ---

from supply_chain_analytics.chatbot.answer import AnswerGenerationRequest, AnswerGenerator  # noqa: E402
from supply_chain_analytics.chatbot.answer_templates import StatementCode, render_statement  # noqa: E402
from supply_chain_analytics.chatbot.answer import AnswerStatement  # noqa: E402
from supply_chain_analytics.chatbot.evidence import EvidenceStore, TurnEvidenceRecord  # noqa: E402
from supply_chain_analytics.chatbot.gateway import TurnContext  # noqa: E402


def _rank(ev_id, priority, rank, token, value):
    return TurnEvidenceRecord(
        evidence_id=ev_id, turn_id="g", source_step=1, source_tool="recommend_carrier",
        metric_name=f"Carrier Ranking: {priority} #{rank}", value="CAR", unit="", is_supported=True,
        evidence_kind="CARRIER_RANKING",
        details={"priority": priority, "rank": rank, "carrier_token": token, "shipment_count": 4,
                 "earliest_date": "2026-01-01", "latest_date": "2026-03-01", "metric_value": value})


RANKS = EvidenceStore(records=(
    _rank("E1", "cost", 1, "CARR_1", "6.044283104484648476633861748"),
    _rank("E2", "cost", 2, "CARR_2", "6.88"),
    _rank("E3", "speed", 1, "CARR_2", "29.23666666666"),
    _rank("E4", "otif", 1, "CARR_1", "66.666666666667"),
), total_bytes=1024)


def test_ranking_values_are_rounded_with_the_unit_of_their_priority():
    text = lambda ev: render_statement(AnswerStatement(StatementCode.CARRIER_RANK_ITEM, (ev,)), RANKS)  # noqa: E731
    assert "at 6.04 ₹/kg" in text("E1")
    assert "at 29.24 hours" in text("E3")
    assert "at 66.67%" in text("E4")


def test_answer_covers_every_ranking_line_even_when_the_model_cites_one():
    gateway = FakeLLMGateway()
    gateway.queue_response({"statements": [{"statement_code": "CARRIER_RANK_ITEM", "evidence_ids": ["E1"]}]})
    result = AnswerGenerator(gateway, Settings(_env_file=None)).generate(AnswerGenerationRequest(
        user_question="send 1500kg to CUST_1", evidence_store=RANKS, token_catalog=TokenCatalog(),
        turn_context=TurnContext(turn_id="g1")))
    cited = [s.evidence_ids for s in result.statements if s.statement_code == StatementCode.CARRIER_RANK_ITEM]
    assert cited == [("E1",), ("E2",), ("E3",), ("E4",)]


def test_interpretation_keys_split_across_levels_are_regrouped():
    output = _recommend_output(intent="recommend_carrier")
    output["missing_required"] = output["interpretation"].pop("missing_required")
    result = _validate(output)
    assert result.is_valid, result.error_message
    assert [step.tool for step in result.validated_plan.plan] == ["recommend_carrier"]


# --- Advisor follow-ups ---

def test_new_question_containing_a_candidate_code_is_not_taken_as_the_choice(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_CLARIFY)
    harness, _ = _harness(test_env, gateway)
    context = SessionContext()
    common = dict(session_context=context, known_customers=CUSTOMERS, known_carriers={})
    harness.run_turn(HarnessRequest(user_question=QUESTION, turn_id="af1-1", token_catalog=TokenCatalog(), **common))
    harness.run_turn(HarnessRequest(user_question="what was the OTIF percentage for C038 last month?",
                                    turn_id="af1-2", token_catalog=TokenCatalog(), **common))
    prompt = ' '.join(str(m.get('content', '')) for m in gateway.history[0][0].messages)
    assert 'OTIF' in prompt and '1500kg' not in prompt
    assert context.pending_customer_choice is None


def test_two_customers_named_by_id_are_not_turned_into_a_which_one_question(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_CLARIFY)
    harness, _ = _harness(test_env, gateway)
    resp = harness.run_turn(HarnessRequest(user_question="compare OTIF for CUS0038 and CUS0041", turn_id="af2",
                                           session_context=SessionContext(), token_catalog=TokenCatalog(),
                                           known_customers=CUSTOMERS, known_carriers={}))
    assert 'More than one customer matches' not in resp.rendered_text


def test_code_built_step_args_get_the_same_sql_check_as_model_steps():
    output = _recommend_output(intent="recommend_carrier")
    output["interpretation"]["entities"]["route"]["destination"] = "Pune; DROP TABLE shipments"
    result = _validate(output)
    assert not result.is_valid and result.error_code == "INVALID_ARGUMENT"
