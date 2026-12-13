"""CHAT-FIX-2: a carrier question asks only what code really needs.

Every customer has one destination but is shipped from several dispatch plants, and cost/kg differs by
plant. So code (never the LLM) asks one question, "which plant?", when the plant is missing; destination,
product and priority are never asked. A typo in the customer name gets a "did you mean" list.
Seams: ChatbotHarness.run_turn, match_customer_mention, PlanValidator.validate.
"""
from __future__ import annotations

from datetime import date

from supply_chain_analytics.chatbot.customer_mentions import match_customer_mention
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import HarnessRequest
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.planner import PlanValidator
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_agent_fix_p2a import _harness
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.chatbot.test_harness import test_env  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

CUSTOMERS = {
    "CUS0029": "Unity Engineering C029 Pvt Ltd",
    "CUS0229": "Unity Engineering C229 Pvt Ltd",
    "CUS0154": "Evergreen Products C154 Pvt Ltd",
    "CUS0218": "Omega Industries C218 Pvt Ltd",
    "CUS0038": "Omega Engineering C038 Pvt Ltd",
}
QUESTION = "i want to send 1500 kg shipment to Evergreen Products C154 Pvt Ltd"
PLANTS = ("Pune", "Bengaluru", "Hyderabad")
LANES = tuple((plant, "Kochi") for plant in PLANTS)
# Plant cities are also destinations in the real data (advisor F1): this customer receives in Delhi.
DELHI_LANES = (("Pune", "Delhi"), ("Delhi", "Delhi"), ("Hyderabad", "Delhi"))


def _recommend(missing=("route",), intent="recommend_carrier", route=None):
    return {
        "interpretation": {
            "intent": intent,
            "entities": {"customer": "CUST_1", "quantity": {"value": 1500, "unit": "kg"}, "route": route},
            "missing_required": list(missing),
        },
        "plan": [],
        "clarification": "Which origin and destination cities would you like to ship from and to?",
    }


def _run(harness, question, context, turn):
    return harness.run_turn(HarnessRequest(user_question=question, turn_id=turn, session_context=context,
                                           token_catalog=TokenCatalog(), known_customers=CUSTOMERS,
                                           known_carriers={}))


def _prompt(gateway, index):
    return ' '.join(str(m.get('content', '')) for m in gateway.history[index][0].messages)


# --- F1: the plant is the only question, asked by code ---

def test_missing_plant_is_asked_by_code_listing_the_customers_plants(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_recommend())
    harness, _ = _harness(test_env, gateway)
    asked = []
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: asked.append(cid) or LANES)
    resp = _run(harness, QUESTION, SessionContext(), "cf2-1")
    assert asked == ["CUS0154"]
    assert resp.is_clarification is True
    assert resp.rendered_text == ("Which plant are you sending from? Bengaluru, Hyderabad, Pune. "
                                  "Reply with the plant name.")
    assert len(gateway.history) == 1  # the planner only; no answer call
    for word in ("destination", "product", "priority"):
        assert word not in resp.rendered_text.casefold()


def test_plant_reply_continues_the_original_question_with_that_origin(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_recommend())
    gateway.queue_response(_recommend(missing=()))
    harness, _ = _harness(test_env, gateway)
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: LANES)
    context = SessionContext()
    _run(harness, QUESTION, context, "cf2-2")
    _run(harness, "bengaluru", context, "cf2-3")
    second = _prompt(gateway, 1)
    assert "1500 kg" in second and "from Bengaluru" in second
    assert "evergreen" not in second.casefold()  # still tokenized
    assert context.pending_origin_choice is None  # code filled the plant though the model missed it


def test_a_new_long_question_after_the_plant_question_is_not_merged(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_recommend())
    gateway.queue_response(_recommend(missing=()))
    harness, _ = _harness(test_env, gateway)
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: LANES)
    context = SessionContext()
    _run(harness, QUESTION, context, "cf2-4")
    _run(harness, "what was the OTIF for Pune shipments last month overall please", context, "cf2-5")
    assert "from Pune" not in _prompt(gateway, 1)
    assert context.pending_origin_choice is None


def test_customer_with_one_plant_is_never_asked(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_recommend())
    harness, _ = _harness(test_env, gateway)
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: (("Pune", "Kochi"),))
    resp = _run(harness, QUESTION, SessionContext(), "cf2-6")
    assert "which plant" not in resp.rendered_text.casefold()


def test_plant_named_as_the_destination_is_not_asked_again(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_recommend(route={"origin": None, "destination": "pune"}))
    harness, _ = _harness(test_env, gateway)
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: LANES)
    resp = _run(harness, QUESTION + " from their pune plant", SessionContext(), "cf2-7")
    assert "which plant" not in resp.rendered_text.casefold()


def _ask_text(harness, monkeypatch, question, lanes, route=None):
    harness.gateway.queue_response(_recommend(route=route))
    monkeypatch.setattr(harness, "_customer_lanes", lambda cid: lanes)
    return _run(harness, question, SessionContext(), "cf2-f1").rendered_text


def test_destination_city_that_is_also_a_plant_is_not_taken_as_the_plant(test_env, monkeypatch):
    harness, _ = _harness(test_env, FakeLLMGateway())
    text = _ask_text(harness, monkeypatch, QUESTION + " in Delhi", DELHI_LANES)
    assert text.startswith("Which plant are you sending from? Delhi, Hyderabad, Pune.")


def test_model_destination_that_is_the_real_destination_still_asks_the_plant(test_env, monkeypatch):
    harness, _ = _harness(test_env, FakeLLMGateway())
    text = _ask_text(harness, monkeypatch, QUESTION + " to Delhi", DELHI_LANES,
                     route={"origin": None, "destination": "Delhi"})
    assert text.startswith("Which plant are you sending from?")


def test_from_plant_is_taken_even_when_that_city_is_also_the_destination(test_env, monkeypatch):
    harness, _ = _harness(test_env, FakeLLMGateway())
    text = _ask_text(harness, monkeypatch, QUESTION + " from Delhi", DELHI_LANES)
    assert "which plant" not in text.casefold()


def test_plant_lookup_failure_asks_for_the_plant_instead_of_a_system_error(test_env, monkeypatch):
    harness, _ = _harness(test_env, FakeLLMGateway())
    text = _ask_text(harness, monkeypatch, QUESTION, None)
    assert text == "Please include the plant you are sending from, for example: from Pune."


# --- F3: an LLM "clarify" for a shipment question still becomes the code-built step ---

def _validate(output):
    catalog = TokenCatalog()
    catalog.register_customer("CUS0154", "Evergreen Products C154 Pvt Ltd")
    return PlanValidator(clock=lambda: date(2026, 12, 13), settings=Settings(_env_file=None)).validate(
        output, "i want to send 1500 kg shipment to CUST_1", catalog, SessionContext())


def test_clarify_intent_for_a_shipment_with_customer_and_weight_builds_the_recommendation():
    output = _recommend(missing=("origin", "destination", "product", "priority"), intent="clarify")
    plan = _validate(output).validated_plan
    assert [step.tool for step in plan.plan] == ["recommend_carrier"]
    assert plan.clarification is None


def test_clarify_without_a_weight_still_asks_the_model_question():
    output = _recommend(missing=("kpi_key",), intent="clarify")
    output["interpretation"]["entities"]["quantity"] = None
    plan = _validate(output).validated_plan
    assert plan.plan == () and plan.clarification


# --- F2: typo in the customer name gets a "did you mean" list, never a silent guess ---

def test_typo_matches_the_closest_customers_as_a_suggestion():
    mention = match_customer_mention("i've 1500kg shipment to unit engineering pvt ltd", CUSTOMERS)
    assert mention.customer_ids == ("CUS0029", "CUS0229")
    assert mention.fuzzy is True and mention.explicit is False
    assert mention.phrase.casefold() == "unit engineering pvt ltd"


def test_unrelated_or_too_short_words_never_fuzzy_match():
    assert match_customer_mention("What is OTIF last month?", CUSTOMERS).customer_ids == ()
    assert match_customer_mention("ship to omega", CUSTOMERS).customer_ids == ()
    assert match_customer_mention("ship to omega logistics", CUSTOMERS).customer_ids == ()


def test_exact_core_name_is_not_marked_fuzzy():
    mention = match_customer_mention("send to omega engineering pvt ltd", CUSTOMERS)
    assert mention.customer_ids == ("CUS0038",) and mention.fuzzy is False


def test_single_typo_match_asks_did_you_mean_and_yes_continues(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_recommend(missing=()))
    harness, _ = _harness(test_env, gateway)
    context = SessionContext()
    resp = _run(harness, "send 1500 kg to evergren products pvt ltd", context, "cf2-8")
    assert resp.is_clarification is True and gateway.history == []
    assert resp.rendered_text == ('No customer is named exactly "evergren products pvt ltd". Did you mean '
                                  'Evergreen Products C154 Pvt Ltd? Reply with the code, for example C154.')
    _run(harness, "yes", context, "cf2-9")
    prompt = _prompt(gateway, 0)
    assert "1500 kg" in prompt and "CUST_1" in prompt and "evergre" not in prompt.casefold()
