"""AGENT-FIX-P2A: harness / answer flow hardening (PRD §16.2, §16.5).

Items covered: (5) single detokenization at final render, (6) typed planner outcome,
(7) limits from Settings, (16) retry-budget interplay and audit reason codes,
(17) GatewaySchemaError treated as an LLM fault and injected-client guard.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import re

import pytest
from pydantic import SecretStr, ValidationError

from supply_chain_analytics.chatbot import answer_templates
from supply_chain_analytics.chatbot.answer import AnswerGenerationRequest, AnswerGenerator, AnswerStatement
from supply_chain_analytics.chatbot.answer_templates import StatementCode
from supply_chain_analytics.chatbot.evidence import EvidenceBuilder, EvidenceStore, TurnEvidenceRecord
from supply_chain_analytics.chatbot.contracts import AnalyticsEvidenceItem
from supply_chain_analytics.chatbot.executor import PlanExecutionResult, ToolExecutionResult
from supply_chain_analytics.chatbot.gateway import (
    FakeLLMGateway,
    GatewayError,
    GatewaySchemaError,
    GroqLLMGateway,
    TurnContext,
)
from supply_chain_analytics.chatbot.harness import (
    PLAN_RETRY_FALLBACK,
    ChatbotHarness,
    HarnessRequest,
)
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.planner import PlanOutcome, Planner, PlannerIntentInterpreter, PlannerPlan
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.chatbot.verifier import (
    CANNOT_CONFIRM_FALLBACK,
    FinalVerificationRequest,
    FinalVerifier,
)
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.chatbot.test_harness import (  # noqa: F401
    _KPI_ANSWER,
    _KPI_PLAN,
    _fault_harness,
    _llm_fault,
    _req,
    test_env,
)
from tests.chatbot.test_planner import _setup_catalog, _valid_plan_dict
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

_BAD_PLAN = {
    "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
    "plan": [{"tool": "unknown_tool", "args": {}}],
    "clarification": None,
}
_BAD_ANSWER = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E99"]}]}


def _harness(test_env, gateway, **overrides):
    store, settings, audit_sink = test_env
    if overrides:
        settings = settings.model_copy(update=overrides)
    return ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink), audit_sink


# --- Item 5: detokenize once, only after verification -------------------------------------------

def _record_events(monkeypatch, harness):
    events: list[str] = []
    real_detok = answer_templates.detokenize_text

    def detok(text, catalog):
        events.append("detokenize")
        return real_detok(text, catalog)

    monkeypatch.setattr(answer_templates, "detokenize_text", detok)
    real_verify = harness.final_verifier.verify

    def verify(request):
        events.append("verify")
        return real_verify(request)

    monkeypatch.setattr(harness.final_verifier, "verify", verify)
    return events


def test_detokenize_called_once_after_verification_on_success(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response(_KPI_ANSWER)
    harness, _ = _harness(test_env, gateway)
    events = _record_events(monkeypatch, harness)

    resp = harness.run_turn(_req("p2a-5a"))

    assert resp.is_success is True
    assert events == ["verify", "detokenize"]


def test_detokenize_called_once_after_verification_on_partial_answer(test_env, monkeypatch):
    mixed = {"statements": [
        {"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]},
        {"statement_code": "KPI_VALUE", "evidence_ids": ["E99"]},
    ]}
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    for _ in range(3):
        gateway.queue_response(mixed)
    harness, _ = _harness(test_env, gateway)
    events = _record_events(monkeypatch, harness)

    resp = harness.run_turn(_req("p2a-5b"))

    assert "otif_pct was" in resp.rendered_text
    assert "remaining requested items" in resp.rendered_text
    assert events.count("detokenize") == 1
    assert events[-1] == "detokenize"
    assert events.count("verify") == 3


def test_answer_generator_returns_tokenized_text_only() -> None:
    catalog = TokenCatalog()
    catalog.register_customer("c_01", "Beta Manufacturing")
    record = TurnEvidenceRecord(
        evidence_id="E1", turn_id="t", source_step=0, source_tool="kpi_breakdown",
        metric_name="Delivery Delay", kpi_key="average_delivery_delay", value=Decimal("1.25"), unit="days",
        dimension="customer", dimension_value="CUST_1", is_supported=True,
    )
    gateway = FakeLLMGateway(default_canned_response={
        "statements": [{"statement_code": "KPI_BREAKDOWN_ITEM", "evidence_ids": ["E1"]}]})
    result = AnswerGenerator(gateway=gateway, settings=Settings(_env_file=None)).generate(
        AnswerGenerationRequest(
            user_question="q", evidence_store=EvidenceStore(records=(record,)),
            token_catalog=catalog, turn_context=TurnContext(turn_id="t")))

    assert "CUST_1" in result.raw_text
    assert "Beta Manufacturing" not in result.final_text
    assert result.final_text == result.raw_text


def test_verifier_partial_answer_stays_tokenized() -> None:
    catalog = TokenCatalog()
    catalog.register_customer("c1", "Apex Global")
    record = TurnEvidenceRecord(
        evidence_id="E1", turn_id="t", source_step=0, source_tool="kpi_breakdown",
        metric_name="Delivery Delay", kpi_key="average_delivery_delay", value=Decimal("1.25"), unit="days",
        dimension="customer", dimension_value="CUST_1", is_supported=True,
    )
    good = AnswerStatement(StatementCode.KPI_BREAKDOWN_ITEM, ("E1",))
    bad = AnswerStatement(StatementCode.KPI_BREAKDOWN_ITEM, ("E99",))
    text = "Delivery Delay for customer CUST_1 was 1.25 days."
    res = FinalVerifier().verify(FinalVerificationRequest(
        statements=(good, bad), raw_text=text, final_text=text,
        evidence_store=EvidenceStore(records=(record,)), token_catalog=catalog,
        turn_context=TurnContext(turn_id="t")))

    assert res.is_valid is False
    assert "CUST_1" in res.safe_rendered_text
    assert "Apex Global" not in res.safe_rendered_text


def test_harness_user_text_is_detokenized_exactly_once_from_verified_text(test_env):
    catalog = TokenCatalog()
    catalog.register_customer("C1", "Alpha Corp")
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response({"statements": [{"statement_code": "KPI_BREAKDOWN_ITEM", "evidence_ids": ["E1"]}]})
    harness, _ = _harness(test_env, gateway)

    def build(_exec_result, turn, *_a, **_k):
        return EvidenceStore(records=(TurnEvidenceRecord(
            evidence_id="E1", turn_id=turn.turn_id, source_step=0, source_tool="kpi_breakdown",
            metric_name="Delivery Delay", kpi_key="average_delivery_delay", value=Decimal("1.25"), unit="days",
            dimension="customer", dimension_value="CUST_1", is_supported=True),))

    harness.evidence_builder.build = build
    resp = harness.run_turn(HarnessRequest(
        user_question="What is the OTIF rate?", turn_id="p2a-5d", session_context=SessionContext(),
        token_catalog=catalog, known_customers={}, known_carriers={}))

    assert resp.is_success is True, resp.rendered_text
    assert "Alpha Corp" in resp.rendered_text
    assert not re.search(r"\b(?:CUST|CARR)_\d+\b", resp.rendered_text)


# --- Item 6: typed planner outcome ---------------------------------------------------------------

def test_planner_plan_default_outcome_is_ok_and_valid_plan_is_ok() -> None:
    fake = FakeLLMGateway(canned_responses=[_valid_plan_dict()])
    plan = Planner(gateway=fake).plan(
        "How is OTIF for CUST_1 using CARR_1 last month?", context=None,
        turn_context=TurnContext("p2a-6a"), catalog=_setup_catalog())
    assert plan.outcome is PlanOutcome.OK


def test_planner_outcomes_for_exhaustion_budget_and_rejected_input() -> None:
    bad = _valid_plan_dict()
    bad["plan"][0]["tool"] = "unapproved_tool"
    exhausted = Planner(gateway=FakeLLMGateway(canned_responses=[bad, bad, bad])).plan(
        "How is OTIF for CUST_1?", context=None, turn_context=TurnContext("p2a-6b"), catalog=_setup_catalog())
    assert exhausted.outcome is PlanOutcome.RETRY_EXHAUSTED

    budget = Planner(gateway=FakeLLMGateway(canned_responses=[bad, bad])).plan(
        "How is OTIF for CUST_1?", context=None,
        turn_context=TurnContext("p2a-6c", max_llm_calls=2), catalog=_setup_catalog())
    assert budget.outcome is PlanOutcome.TURN_BUDGET_EXCEEDED

    rejected = Planner(gateway=FakeLLMGateway()).plan(
        "café OTIF?", context=None, turn_context=TurnContext("p2a-6d"), catalog=_setup_catalog())
    assert rejected.outcome is PlanOutcome.REJECTED_INPUT


def test_planner_llm_clarification_is_clarification_outcome() -> None:
    clarify = {
        "interpretation": {"intent": "clarify", "entities": {"customer": "CUST_1"}, "missing_required": ["route"]},
        "plan": [],
        "clarification": "Which shipping route would you like to analyze?",
    }
    plan = Planner(gateway=FakeLLMGateway(canned_responses=[clarify])).plan(
        "Compare carriers for CUST_1.", context=None, turn_context=TurnContext("p2a-6e"), catalog=_setup_catalog())
    assert plan.outcome is PlanOutcome.CLARIFICATION


def test_harness_budget_exhausted_in_planner_never_shows_internal_text(test_env):
    gateway = FakeLLMGateway(default_canned_response=_BAD_PLAN)
    harness, _ = _harness(test_env, gateway, chatbot_max_llm_calls_per_turn=2)

    resp = harness.run_turn(_req("p2a-6f"))

    assert resp.is_fallback is True
    assert resp.rendered_text == CANNOT_CONFIRM_FALLBACK
    assert "Turn budget" not in resp.rendered_text
    assert len(gateway.history) == 2


@pytest.mark.parametrize("text", [PLAN_RETRY_FALLBACK, "Turn budget exceeded. Safe fallback."])
def test_harness_llm_clarification_text_is_not_mistaken_for_a_fallback(test_env, text):
    clarify = {
        "interpretation": {"intent": "clarify", "entities": {}, "missing_required": ["period"]},
        "plan": [],
        "clarification": text,
    }
    gateway = FakeLLMGateway()
    gateway.queue_response(clarify)
    harness, _ = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-6g"))

    assert resp.is_clarification is True
    assert resp.is_fallback is False


def test_harness_graph_has_no_plan_validator_to_planner_edge(test_env):
    harness, _ = _harness(test_env, FakeLLMGateway())
    edges = {(e.source, e.target) for e in harness._graph.get_graph().edges}
    assert ("plan_validator", "planner") not in edges
    assert ("plan_validator", "executor") in edges
    assert ("plan_validator", "render") in edges


# --- Item 7: limits come from Settings ------------------------------------------------------------

def test_planner_uses_settings_question_length_and_completion_tokens() -> None:
    settings = Settings(_env_file=None, chatbot_max_question_length=100, chatbot_planner_max_completion_tokens=128)
    fake = FakeLLMGateway(canned_responses=[_valid_plan_dict()])
    planner = Planner(gateway=fake, settings=settings)

    long = planner.plan("x" * 101, context=None, turn_context=TurnContext("p2a-7a"), catalog=_setup_catalog())
    assert "at most 100 characters" in (long.clarification or "")
    assert fake.history == []

    planner.plan("How is OTIF for CUST_1?", context=None, turn_context=TurnContext("p2a-7b"), catalog=_setup_catalog())
    assert fake.history[0][0].max_completion_tokens == 128


def test_planner_uses_settings_retry_budget_and_interpreter_reservation() -> None:
    settings = Settings(_env_file=None, chatbot_plan_retry_budget=0, chatbot_planner_max_completion_tokens=128)
    bad = _valid_plan_dict()
    bad["plan"][0]["tool"] = "unapproved_tool"
    fake = FakeLLMGateway(canned_responses=[bad, bad, bad])
    planner = Planner(gateway=fake, settings=settings)

    plan = planner.plan("How is OTIF for CUST_1?", context=None, turn_context=TurnContext("p2a-7c"),
                        catalog=_setup_catalog())

    assert plan.outcome is PlanOutcome.RETRY_EXHAUSTED
    assert len(fake.history) == 1
    assert PlannerIntentInterpreter(planner).reservation_tokens("q") == 128 + 256


def test_harness_replan_budget_follows_settings(test_env, monkeypatch):
    gateway = FakeLLMGateway(default_canned_response=_KPI_PLAN)
    store, settings, audit_sink = test_env
    settings = settings.model_copy(update={"chatbot_plan_retry_budget": 1})
    harness, _ = _fault_harness((store, settings, audit_sink), monkeypatch, gateway, [_llm_fault() for _ in range(6)])

    resp = harness.run_turn(_req("p2a-7d"))

    assert resp.is_fallback is True
    assert resp.plan_retries_used == 1
    assert len(gateway.history) == 2


def test_harness_answer_retry_budget_follows_settings(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    for _ in range(3):
        gateway.queue_response(_BAD_ANSWER)
    harness, _ = _harness(test_env, gateway, chatbot_answer_retry_budget=1)

    resp = harness.run_turn(_req("p2a-7e"))

    assert resp.is_fallback is True
    assert resp.answer_retries_used == 1
    assert sum(1 for req, _ in gateway.history if req.role == "answer") == 2


def _big_evidence_store(turn_id: str, count: int = 60) -> EvidenceStore:
    return EvidenceStore(records=tuple(
        TurnEvidenceRecord(
            evidence_id=f"E{i}", turn_id=turn_id, source_step=0, source_tool="kpi_value",
            metric_name=f"Metric_{i}" * 5, kpi_key="otif_pct", value=Decimal(f"{i}.5"), unit="%",
            period_start=date(2026, 1, 1), period_end=date(2026, 1, 31), is_supported=True)
        for i in range(1, count + 1)))


def test_answer_generator_truncates_evidence_at_settings_limit() -> None:
    store = _big_evidence_store("t")
    settings = Settings(_env_file=None, chatbot_max_evidence_bytes=1024)
    gateway = FakeLLMGateway(default_canned_response={"statements": [{"statement_code": "NO_DATA", "evidence_ids": []}]})
    AnswerGenerator(gateway=gateway, settings=settings).generate(AnswerGenerationRequest(
        user_question="q", evidence_store=store, token_catalog=TokenCatalog(), turn_context=TurnContext("t")))

    content = gateway.history[0][0].messages[1]["content"]
    evidence = content.split("<turn_evidence>")[1].split("</turn_evidence>")[0]
    assert "[TRUNCATED]" in evidence
    assert len(evidence.strip().encode("utf-8")) <= 1024


def test_evidence_builder_truncates_at_settings_limit() -> None:
    turn = TurnContext(turn_id="p2a-7g")
    items = tuple(
        AnalyticsEvidenceItem(
            metric_name=f"Metric_{i}" * 5, calculated_value=Decimal(f"{i}.12345"), unit="units",
            date_basis="promised_delivery_date", period_start=date(2026, 1, 1), period_end=date(2026, 1, 31))
        for i in range(60))
    step = ToolExecutionResult(tool="kpi_value", args={"kpi_key": "damage_pct"}, status="SUCCESS", items=items)
    exec_result = PlanExecutionResult(is_success=True, step_results=(step,))

    store = EvidenceBuilder(settings=Settings(_env_file=None, chatbot_max_evidence_bytes=1024)).build(exec_result, turn)

    assert store.total_bytes <= 1024
    assert len(store) < 60
    assert "TRUNCATED_EVIDENCE_SIZE" in [lim.code for lim in store.limitations]


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("chatbot_max_question_length", 501),
        ("chatbot_max_evidence_bytes", 16_385),
        ("chatbot_max_groups_per_tool", 21),
    ],
)
def test_settings_upper_bounds_match_prd_hard_caps(field, invalid_value) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: invalid_value})
    assert Settings(_env_file=None, **{field: invalid_value - 1}) is not None


# --- Item 16: budgets interplay and audit codes ---------------------------------------------------

def _queue(gateway, *responses):
    for response in responses:
        gateway.queue_response(response)


def test_plan_and_answer_retry_budgets_are_independent_and_both_used(test_env):
    gateway = FakeLLMGateway()
    _queue(gateway, _BAD_PLAN, _KPI_PLAN, _BAD_ANSWER, _KPI_ANSWER)
    harness, _ = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-16a"))

    assert resp.is_success is True
    assert resp.plan_retries_used == 1
    assert resp.answer_retries_used == 1
    assert resp.llm_call_count == 4


def test_turn_reaches_six_llm_calls_with_both_budgets_fully_used(test_env):
    gateway = FakeLLMGateway()
    _queue(gateway, _BAD_PLAN, _BAD_PLAN, _KPI_PLAN, _BAD_ANSWER, _BAD_ANSWER, _KPI_ANSWER)
    harness, audit_sink = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-16b"))

    assert resp.is_success is True
    assert resp.llm_call_count == 6
    assert len(gateway.history) == 6
    assert (resp.plan_retries_used, resp.answer_retries_used) == (2, 2)
    assert audit_sink.get_records()[0].llm_call_count == 6


def test_six_call_ceiling_never_dispatches_a_seventh_call(test_env):
    gateway = FakeLLMGateway(default_canned_response=_BAD_ANSWER)
    _queue(gateway, _BAD_PLAN, _BAD_PLAN, _KPI_PLAN)
    harness, _ = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-16c"))

    assert resp.is_fallback is True
    assert resp.rendered_text == CANNOT_CONFIRM_FALLBACK
    assert len(gateway.history) == 6
    assert resp.llm_call_count == 6


def test_lowered_settings_call_cap_stops_before_budget_is_spent(test_env):
    gateway = FakeLLMGateway()
    _queue(gateway, _BAD_PLAN, _BAD_PLAN, _KPI_PLAN, _BAD_ANSWER, _BAD_ANSWER, _KPI_ANSWER)
    harness, _ = _harness(test_env, gateway, chatbot_max_llm_calls_per_turn=5)

    resp = harness.run_turn(_req("p2a-16d"))

    assert resp.is_fallback is True
    assert resp.rendered_text == CANNOT_CONFIRM_FALLBACK
    assert len(gateway.history) == 5


def test_exhausted_executor_replan_budget_is_recorded_in_audit_codes(test_env, monkeypatch):
    gateway = FakeLLMGateway(default_canned_response=_KPI_PLAN)
    harness, audit_sink = _fault_harness(test_env, monkeypatch, gateway, [_llm_fault() for _ in range(6)])

    resp = harness.run_turn(_req("p2a-16e"))

    assert resp.is_fallback is True
    codes = audit_sink.get_records()[0].verifier_reason_codes
    assert "PLAN_RETRY_EXHAUSTED" in codes
    assert "LLM_FAULT" in codes


# --- Item 17: GatewaySchemaError is an LLM fault ----------------------------------------------------

_PROVIDER_PAYLOAD = "provider-payload-zephyr"


def test_planner_retries_after_gateway_schema_error_with_generic_feedback() -> None:
    fake = FakeLLMGateway()
    fake.queue_error(GatewaySchemaError(_PROVIDER_PAYLOAD))
    fake.queue_response(_valid_plan_dict())
    turn = TurnContext("p2a-17a")

    plan = Planner(gateway=fake).plan(
        "How is OTIF for CUST_1 using CARR_1 last month?", context=None, turn_context=turn, catalog=_setup_catalog())

    assert plan.outcome is PlanOutcome.OK
    assert plan.attempts_used == 2
    second_prompt = json.dumps(fake.history[1][0].messages)
    assert "LLM_RESPONSE_INVALID" in second_prompt
    assert _PROVIDER_PAYLOAD not in second_prompt


def test_planner_gateway_schema_errors_exhaust_budget_without_system_error() -> None:
    fake = FakeLLMGateway()
    for _ in range(3):
        fake.queue_error(GatewaySchemaError(_PROVIDER_PAYLOAD))

    plan = Planner(gateway=fake).plan(
        "How is OTIF for CUST_1?", context=None, turn_context=TurnContext("p2a-17b"), catalog=_setup_catalog())

    assert plan.outcome is PlanOutcome.RETRY_EXHAUSTED
    assert len(fake.history) == 3


def test_harness_planner_schema_errors_end_as_rephrase_fallback_not_system_error(test_env):
    gateway = FakeLLMGateway()
    for _ in range(3):
        gateway.queue_error(GatewaySchemaError(_PROVIDER_PAYLOAD))
    harness, _ = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-17c"))

    assert resp.rendered_text == PLAN_RETRY_FALLBACK
    assert resp.plan_retries_used == 2
    assert _PROVIDER_PAYLOAD not in resp.rendered_text


def test_harness_answer_schema_error_is_retried_within_answer_budget(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_error(GatewaySchemaError(_PROVIDER_PAYLOAD))
    gateway.queue_response(_KPI_ANSWER)
    harness, _ = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-17d"))

    assert resp.is_success is True
    assert resp.answer_retries_used == 1
    retry_prompt = json.dumps(gateway.history[2][0].messages)
    assert _PROVIDER_PAYLOAD not in retry_prompt


def test_harness_answer_schema_errors_exhaust_to_cannot_confirm(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    for _ in range(3):
        gateway.queue_error(GatewaySchemaError(_PROVIDER_PAYLOAD))
    harness, _ = _harness(test_env, gateway)

    resp = harness.run_turn(_req("p2a-17e"))

    assert resp.is_fallback is True
    assert resp.rendered_text == CANNOT_CONFIRM_FALLBACK
    assert resp.answer_retries_used == 2


def test_injected_client_is_refused_when_live_groq_is_enabled() -> None:
    live = Settings(_env_file=None, chatbot_live_groq_enabled=True, groq_api_key=SecretStr("test-key"))
    with pytest.raises(GatewayError):
        GroqLLMGateway(settings=live, client=object())


def test_injected_client_allowed_offline_or_with_explicit_test_flag() -> None:
    offline_settings = Settings(_env_file=None, chatbot_live_groq_enabled=False)
    GroqLLMGateway(settings=offline_settings, client=object())
    live = Settings(_env_file=None, chatbot_live_groq_enabled=True, groq_api_key=SecretStr("test-key"))
    GroqLLMGateway(settings=live, client=object(), allow_test_client=True)


# --- Round 2 -----------------------------------------------------------------------------------------

def test_harness_token_bearing_clarification_is_detokenized_once(test_env, monkeypatch):
    catalog = TokenCatalog()
    catalog.register_customer("C1", "Alpha Corp")
    clarify = {
        "interpretation": {"intent": "clarify", "entities": {"customer": "CUST_1"}, "missing_required": ["period"]},
        "plan": [],
        "clarification": "Which period for CUST_1?",
    }
    gateway = FakeLLMGateway()
    gateway.queue_response(clarify)
    harness, audit_sink = _harness(test_env, gateway)
    events = _record_events(monkeypatch, harness)

    resp = harness.run_turn(HarnessRequest(
        user_question="Compare carriers for Alpha Corp.", turn_id="p2a-r2-1", session_context=SessionContext(),
        token_catalog=catalog, known_customers={"C1": "Alpha Corp"}, known_carriers={}))

    assert resp.is_clarification is True
    assert resp.rendered_text == "Which period for Alpha Corp?"
    assert events == ["detokenize"]
    assert audit_sink.get_records()[0].status == "COMPLETED"


def _interpreter(responses, settings=None, turn_calls=None):
    planner = Planner(gateway=FakeLLMGateway(canned_responses=responses), settings=settings)
    return PlannerIntentInterpreter(planner, catalog=_setup_catalog())


def test_interpreter_budget_exhausted_shows_safe_message_not_internal_text(monkeypatch) -> None:
    from supply_chain_analytics.chatbot.resolution import ClarificationNeeded

    bad = _valid_plan_dict()
    bad["plan"][0]["tool"] = "unapproved_tool"
    planner = Planner(gateway=FakeLLMGateway(canned_responses=[bad, bad, bad]))
    interp = PlannerIntentInterpreter(planner, catalog=_setup_catalog())
    real = TurnContext
    monkeypatch.setattr("supply_chain_analytics.chatbot.planner.TurnContext",
                        lambda turn_id: real(turn_id, max_llm_calls=1))

    with pytest.raises(ClarificationNeeded) as exc:
        interp.interpret("How is OTIF for CUST_1 using CARR_1 last month?")

    assert str(exc.value) == CANNOT_CONFIRM_FALLBACK
    assert "Turn budget" not in str(exc.value)


def test_interpreter_retry_exhausted_shows_rephrase_message() -> None:
    from supply_chain_analytics.chatbot.resolution import ClarificationNeeded

    bad = _valid_plan_dict()
    bad["plan"][0]["tool"] = "unapproved_tool"
    interp = _interpreter([bad, bad, bad])
    with pytest.raises(ClarificationNeeded) as exc:
        interp.interpret("How is OTIF for CUST_1 using CARR_1 last month?")
    assert str(exc.value) == PLAN_RETRY_FALLBACK


def test_plan_validator_step_cap_follows_settings() -> None:
    from supply_chain_analytics.chatbot.planner import PlanValidator

    plan = _valid_plan_dict()
    step = plan["plan"][0]
    plan["plan"] = [dict(step), dict(step), dict(step)]
    settings = Settings(_env_file=None, chatbot_max_plan_steps=2)
    res = PlanValidator(settings=settings).validate(
        plan, user_query="How is OTIF for CUST_1 using CARR_1 last month?", catalog=_setup_catalog(),
        session_context=None)
    assert res.is_valid is False
    assert "2" in (res.feedback_for_model or "")


def test_answer_stage_budget_exhaustion_is_audited(test_env):
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    harness, audit_sink = _harness(test_env, gateway, chatbot_max_llm_calls_per_turn=1)

    resp = harness.run_turn(_req("p2a-r2-4"))

    assert resp.rendered_text == CANNOT_CONFIRM_FALLBACK
    assert "TURN_BUDGET_EXCEEDED" in audit_sink.get_records()[0].verifier_reason_codes
