"""Tests for milestone AGENT-M9 / PRD §16.2 & §16.5: LangGraph Runtime Agent Harness.

PRD §16.2 & §16.5:
- LangGraph graph wiring: Planner -> PlanValidator -> Executor -> EvidenceBuilder -> Answer -> FinalVerifier -> Render.
- Two independent retry budgets: plan stage (max 2) and answer stage (max 2).
- Hard cap of 6 LLM calls per turn.
- Safe deterministic fallbacks on exhaustion.
- Privacy-safe TurnAuditRecord written for every turn.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import pytest

from supply_chain_analytics.chatbot.audit import InMemoryAuditSink
from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway, TurnContext
from supply_chain_analytics.chatbot.harness import (
    ChatbotHarness,
    HarnessRequest,
    HarnessResponse,
)
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401


@pytest.fixture
def test_env(permanent_db):
    store, _ = permanent_db
    settings = Settings(
        chatbot_live_groq_enabled=False,
        chatbot_per_turn_max_llm_calls=6,
        chatbot_max_plan_steps=5,
        chatbot_max_tool_steps_per_turn=8,
    )
    audit_sink = InMemoryAuditSink()
    return store, settings, audit_sink


def test_harness_happy_path_kpi_query(test_env):
    """End-to-end LangGraph execution of a standard KPI query."""
    store, settings, audit_sink = test_env

    # Setup FakeLLMGateway responses
    plan_json = {
        "interpretation": {
            "intent": "kpi_value",
            "entities": {
                "kpi_key": "otif_pct",
            },
            "missing_required": [],
        },
        "plan": [
            {
                "tool": "kpi_value",
                "args": {
                    "kpi_key": "otif_pct",
                },
            }
        ],
        "clarification": None,
    }

    answer_json = {
        "statements": [
            {
                "statement_code": "KPI_VALUE",
                "evidence_ids": ["E1"],
            }
        ]
    }

    gateway = FakeLLMGateway()
    gateway.queue_response(plan_json)
    gateway.queue_response(answer_json)

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    catalog = TokenCatalog()
    catalog.register_customer("C-1", "Customer")
    session = SessionContext()

    req = HarnessRequest(
        user_question="What is the OTIF rate?",
        turn_id="turn-harness-1",
        session_context=session,
        token_catalog=catalog,
    )

    resp: HarnessResponse = harness.run_turn(req)

    assert resp.is_success is True
    assert "otif_pct was" in resp.rendered_text
    assert resp.is_fallback is False

    # Verify audit record was emitted cleanly
    records = audit_sink.get_records()
    assert len(records) == 1
    assert records[0].turn_id == "turn-harness-1"
    assert records[0].llm_call_count == 2  # 1 planner + 1 answer
    assert records[0].verifier_reason_codes == ()


def test_harness_planner_retry_on_invalid_step(test_env):
    """Planner fails validation on step 1, receives feedback, recovers on retry 1."""
    store, settings, audit_sink = test_env

    # 1st planner call: emits forbidden SQL tool
    invalid_plan = {
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "raw_sql_query", "args": {"sql": "SELECT 1"}}],
        "clarification": None,
    }

    # 2nd planner call: corrects to allowlisted tool
    valid_plan = {
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
        "clarification": None,
    }

    answer_json = {
        "statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]
    }

    gateway = FakeLLMGateway()
    gateway.queue_response(invalid_plan)
    gateway.queue_response(valid_plan)
    gateway.queue_response(answer_json)

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    session = SessionContext()
    req = HarnessRequest(
        user_question="Show OTIF rate.",
        turn_id="turn-harness-2",
        session_context=session,
    )

    resp = harness.run_turn(req)
    assert resp.is_success is True
    assert "otif_pct was" in resp.rendered_text
    assert resp.plan_retries_used == 1

    records = audit_sink.get_records()
    assert len(records) == 1
    assert records[0].llm_call_count == 3  # 2 planner + 1 answer


def test_harness_planner_retry_exhaustion_fallback(test_env):
    """Planner repeatedly emits invalid plans; after 2 retries (3 calls), safe fallback is returned."""
    store, settings, audit_sink = test_env

    invalid_plan = {
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "unknown_tool", "args": {}}],
        "clarification": None,
    }

    gateway = FakeLLMGateway()
    gateway.queue_response(invalid_plan)
    gateway.queue_response(invalid_plan)
    gateway.queue_response(invalid_plan)

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    session = SessionContext()

    req = HarnessRequest(
        user_question="Show OTIF.",
        turn_id="turn-harness-3",
        session_context=session,
    )

    resp = harness.run_turn(req)
    assert resp.is_fallback is True
    assert resp.rendered_text == "Sorry, I couldn't understand, please rephrase."
    assert resp.plan_retries_used == 2


def test_harness_answer_retry_on_bad_evidence(test_env):
    """Answer LLM cites non-existent evidence ID; FinalVerifier loops back; succeeds on retry."""
    store, settings, audit_sink = test_env

    plan_json = {
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
        "clarification": None,
    }

    # 1st answer call: cites non-existent E99
    bad_answer = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E99"]}]}

    # 2nd answer call: cites valid E1
    good_answer = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]}

    gateway = FakeLLMGateway()
    gateway.queue_response(plan_json)
    gateway.queue_response(bad_answer)
    gateway.queue_response(good_answer)

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    session = SessionContext()

    req = HarnessRequest(
        user_question="Show OTIF rate.",
        turn_id="turn-harness-4",
        session_context=session,
    )

    resp = harness.run_turn(req)
    assert resp.is_success is True
    assert "otif_pct was" in resp.rendered_text
    assert resp.answer_retries_used == 1


def test_harness_answer_retry_exhaustion_cannot_confirm(test_env):
    """Answer LLM repeatedly fails verification; safe 'cannot confirm' fallback is returned."""
    store, settings, audit_sink = test_env

    plan_json = {
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
        "clarification": None,
    }

    bad_answer = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E99"]}]}

    gateway = FakeLLMGateway()
    gateway.queue_response(plan_json)
    gateway.queue_response(bad_answer)
    gateway.queue_response(bad_answer)
    gateway.queue_response(bad_answer)

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    session = SessionContext()

    req = HarnessRequest(
        user_question="Show OTIF.",
        turn_id="turn-harness-5",
        session_context=session,
    )

    resp = harness.run_turn(req)
    assert resp.is_fallback is True
    assert "cannot confirm" in resp.rendered_text
    assert resp.answer_retries_used == 2


def test_harness_turn_budget_hard_cap(test_env):
    """When the turn budget of 6 LLM calls is reached, harness stops and returns safe fallback."""
    store, settings, audit_sink = test_env

    # Configure gateway to exhaust budget
    gateway = FakeLLMGateway()
    for _ in range(6):
        gateway.queue_response({"interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []}, "plan": [{"tool": "bad", "args": {}}], "clarification": None})

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    session = SessionContext()
    req = HarnessRequest(user_question="Show OTIF.", turn_id="turn-harness-budget", session_context=session)
    resp = harness.run_turn(req)

    assert resp.is_fallback is True
    assert "cannot confirm" in resp.rendered_text or "Sorry" in resp.rendered_text


def test_harness_clarification_flow(test_env):
    """Planner emits clarification; graph routes directly to render without executor or answer calls."""
    store, settings, audit_sink = test_env

    clarify_plan = {
        "interpretation": {
            "intent": "clarify",
            "entities": {"customer": "CUST_1"},
            "missing_required": ["route"],
        },
        "plan": [],
        "clarification": "Which shipping route would you like to analyze?",
    }

    gateway = FakeLLMGateway()
    gateway.queue_response(clarify_plan)

    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    session = SessionContext()
    req = HarnessRequest(
        user_question="Compare carriers for Customer.",
        turn_id="turn-harness-clarify",
        session_context=session,
    )
    resp = harness.run_turn(req)

    assert resp.is_clarification is True
    assert resp.rendered_text == "Which shipping route would you like to analyze?"

    records = audit_sink.get_records()
    assert len(records) == 1
    assert records[0].llm_call_count == 1
    assert len(records[0].tool_names) == 0


def test_chat_adapter_configured_harness(monkeypatch):
    """chat_adapter.configured_harness respects gating and configuration."""
    from supply_chain_analytics.dashboard import chat_adapter
    from supply_chain_analytics.chatbot.interpreter import InterpretationError
    from supply_chain_analytics.config.settings import get_settings

    # 1. Disabled live Groq
    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "false")
    get_settings.cache_clear()
    with pytest.raises(InterpretationError, match="Conversational provider dispatch is disabled"):
        chat_adapter.configured_harness()

    # 2. Enabled live Groq without key
    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "true")
    monkeypatch.setenv("GROQ_API_KEY", "")
    get_settings.cache_clear()
    with pytest.raises(InterpretationError, match="Conversational interpretation needs a configured Groq key"):
        chat_adapter.configured_harness()

    # 3. Enabled live Groq with key
    monkeypatch.setenv("GROQ_API_KEY", "gsk_testdummy1234567890abcdef")
    monkeypatch.setattr(chat_adapter, "configured_store", lambda: object())
    monkeypatch.setattr(chat_adapter, "ReadOnlyAnalyticsEngine", lambda store: object())
    get_settings.cache_clear()
    harness = chat_adapter.configured_harness()
    assert isinstance(harness, ChatbotHarness)
    get_settings.cache_clear()


def test_configured_harness_passes_settings_object_to_groq_gateway(monkeypatch):
    """AGENT-FIX-P0: the live gateway must receive Settings, not the bare SecretStr key."""
    from supply_chain_analytics.dashboard import chat_adapter
    from supply_chain_analytics.config.settings import Settings, get_settings

    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "true")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_testdummy1234567890abcdef")
    monkeypatch.setattr(chat_adapter, "configured_store", lambda: object())
    monkeypatch.setattr(chat_adapter, "ReadOnlyAnalyticsEngine", lambda store: object())
    get_settings.cache_clear()
    try:
        harness = chat_adapter.configured_harness()
        assert isinstance(harness.gateway.settings, Settings)
        assert harness.gateway.settings.chatbot_live_groq_enabled is True
    finally:
        get_settings.cache_clear()



# --- AGENT-FIX-P0: tracing guard, token usage, response usage fields ---

TRACING_VARS = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_HANDLER")


@pytest.fixture
def no_tracing_env(monkeypatch):
    for name in TRACING_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("var", TRACING_VARS)
@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", "On"])
def test_tracing_env_blocks_harness_construction(test_env, no_tracing_env, var, value):
    from supply_chain_analytics.chatbot.interpreter import InterpretationError

    store, settings, audit_sink = test_env
    no_tracing_env.setenv(var, value)
    with pytest.raises(InterpretationError, match="Agent tracing must be disabled") as info:
        ChatbotHarness(store=store, settings=settings, gateway=FakeLLMGateway(), audit_sink=audit_sink)
    assert value.strip() not in str(info.value).replace("Agent tracing must be disabled for the chatbot.", "")


@pytest.mark.parametrize("value", ["false", "0", "", "no", "off"])
def test_falsy_tracing_env_is_allowed(test_env, no_tracing_env, value):
    store, settings, audit_sink = test_env
    for name in TRACING_VARS:
        no_tracing_env.setenv(name, value)
    ChatbotHarness(store=store, settings=settings, gateway=FakeLLMGateway(), audit_sink=audit_sink)


def test_tracing_enabled_after_construction_blocks_run_turn(test_env, no_tracing_env):
    from supply_chain_analytics.chatbot.interpreter import InterpretationError

    store, settings, audit_sink = test_env
    gateway = FakeLLMGateway()
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    no_tracing_env.setenv("LANGSMITH_TRACING", "true")
    with pytest.raises(InterpretationError, match="Agent tracing must be disabled"):
        harness.run_turn(HarnessRequest(user_question="OTIF?", turn_id="t-trace", session_context=SessionContext()))
    assert gateway.history == []


def _happy_gateway() -> FakeLLMGateway:
    gateway = FakeLLMGateway()
    gateway.queue_response({
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
        "clarification": None,
    })
    gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]})
    return gateway


def test_audit_record_token_usage_and_response_usage_fields(test_env, no_tracing_env):
    store, settings, audit_sink = test_env
    harness = ChatbotHarness(store=store, settings=settings, gateway=_happy_gateway(), audit_sink=audit_sink)
    resp = harness.run_turn(HarnessRequest(
        user_question="What is the OTIF rate?", turn_id="t-usage", session_context=SessionContext()))

    # FakeLLMGateway default usage is 40 prompt + 20 completion = 60 per call; two calls.
    usage = audit_sink.get_records()[0].token_usage
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (80, 40, 120)
    assert resp.llm_call_count == 2
    assert resp.token_usage_known is True


# --- AGENT-FIX-P1 slice P1-B: executor fault handling (PRD §16.5) ---

_KPI_PLAN = {
    "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
    "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
    "clarification": None,
}
_KPI_ANSWER = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]}


def _fault_result(fault_type, **kw):
    from supply_chain_analytics.chatbot.executor import PlanExecutionResult

    return PlanExecutionResult(is_success=False, fault_type=fault_type, **kw)


def _fault_harness(test_env, monkeypatch, gateway, faults):
    """Harness whose executor returns the given fault results in order, then runs for real."""
    store, settings, audit_sink = test_env
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    real = harness.executor.execute_plan
    queue = list(faults)

    def fake_execute(input_data):
        if queue:
            return queue.pop(0)
        return real(input_data)

    monkeypatch.setattr(harness.executor, "execute_plan", fake_execute)
    return harness, audit_sink


def _req(turn_id):
    return HarnessRequest(user_question="What is the OTIF rate?", turn_id=turn_id, session_context=SessionContext())


def _llm_fault():
    return _fault_result(
        "LLM_FAULT", error_code="INVALID_ARGUMENT", error_message="internal detail", feedback_for_model="Provide kpi_key."
    )


def test_harness_llm_fault_replans_with_feedback_then_succeeds(test_env, monkeypatch):
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response(_KPI_ANSWER)
    harness, _ = _fault_harness(test_env, monkeypatch, gateway, [_llm_fault()])

    resp = harness.run_turn(_req("turn-p1b-1"))

    assert resp.is_success is True
    assert resp.plan_retries_used == 1
    planner_calls = [req for req, _ in gateway.history if req.role == "planner"]
    assert len(planner_calls) == 2
    second = " ".join(m["content"] for m in planner_calls[1].messages)
    assert "INVALID_ARGUMENT: Provide kpi_key." in second
    assert "internal detail" not in second


def test_harness_llm_fault_feedback_never_carries_entity_names_or_ids(test_env, monkeypatch):
    """Executor feedback echoing a real name or resolved database ID is replaced before the Planner sees it."""
    from supply_chain_analytics.chatbot.tokenization import TokenCatalog

    catalog = TokenCatalog()
    catalog.register_customer("C-0042", "Acme Industries")
    leaky = _fault_result(
        "LLM_FAULT",
        error_code="INVALID_ARGUMENT",
        error_message="internal detail",
        feedback_for_model="Argument validation error: customer 'C-0042' (Acme Industries) not allowed",
    )
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response(_KPI_ANSWER)
    harness, _ = _fault_harness(test_env, monkeypatch, gateway, [leaky])

    harness.run_turn(HarnessRequest(
        user_question="What is the OTIF rate?", turn_id="turn-p1-leak", session_context=SessionContext(),
        token_catalog=catalog, known_customers={"C-0042": "Acme Industries"}, known_carriers={},
    ))

    planner_calls = [req for req, _ in gateway.history if req.role == "planner"]
    assert len(planner_calls) == 2
    second = " ".join(m["content"] for m in planner_calls[1].messages)
    assert "INVALID_ARGUMENT" in second
    assert "Acme" not in second
    assert "C-0042" not in second


def test_harness_repeated_llm_fault_falls_back_within_budget(test_env, monkeypatch):
    gateway = FakeLLMGateway(default_canned_response=_KPI_PLAN)
    harness, _ = _fault_harness(test_env, monkeypatch, gateway, [_llm_fault() for _ in range(6)])

    resp = harness.run_turn(_req("turn-p1b-2"))

    assert resp.is_fallback is True
    assert resp.rendered_text == "Sorry, I couldn't understand, please rephrase."
    assert resp.plan_retries_used == 2
    assert resp.llm_call_count <= 6
    assert all(req.role == "planner" for req, _ in gateway.history)
    assert len(gateway.history) == 3  # 1 initial plan + 2 re-plans (shared budget of 2)


def test_harness_system_fault_never_reaches_llm(test_env, monkeypatch):
    gateway = FakeLLMGateway(default_canned_response=_KPI_PLAN)
    fault = _fault_result(
        "SYSTEM_FAULT",
        error_code="DB_DOWN",
        error_message="SECRET-DB-TRACE",
        user_fallback_message="A temporary system error occurred. Please try again later.",
    )
    harness, audit_sink = _fault_harness(test_env, monkeypatch, gateway, [fault])

    resp = harness.run_turn(_req("turn-p1b-3"))

    assert resp.is_fallback is True
    assert resp.rendered_text == "A temporary system error occurred. Please try again later."
    assert "SECRET-DB-TRACE" not in resp.rendered_text
    assert [req.role for req, _ in gateway.history] == ["planner"]
    for req, _ in gateway.history:
        assert "SECRET-DB-TRACE" not in json.dumps(req.messages)
    rec = audit_sink.get_records()[0]
    assert "SYSTEM_FAULT" in rec.verifier_reason_codes
    assert rec.status == "FAILED"
    assert "SECRET-DB-TRACE" not in repr(rec)


def test_harness_executor_exception_is_system_fault(test_env, monkeypatch):
    gateway = FakeLLMGateway(default_canned_response=_KPI_PLAN)
    harness, audit_sink = _fault_harness(test_env, monkeypatch, gateway, [])

    def boom(_input):
        raise RuntimeError("SECRET-EXC")

    monkeypatch.setattr(harness.executor, "execute_plan", boom)
    resp = harness.run_turn(_req("turn-p1b-4"))

    assert resp.rendered_text == "A temporary system error occurred. Please try again later."
    assert [req.role for req, _ in gateway.history] == ["planner"]
    assert "SYSTEM_FAULT" in audit_sink.get_records()[0].verifier_reason_codes


def test_harness_no_data_is_valid_result_not_a_fault(test_env, monkeypatch):
    from supply_chain_analytics.chatbot.executor import PlanExecutionResult

    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response({"statements": [{"statement_code": "NO_DATA", "evidence_ids": []}]})
    no_data = PlanExecutionResult(is_success=True, is_no_data=True)
    harness, _ = _fault_harness(test_env, monkeypatch, gateway, [no_data])

    resp = harness.run_turn(_req("turn-p1b-5"))

    assert resp.is_fallback is False
    assert resp.plan_retries_used == 0
    assert [req.role for req, _ in gateway.history].count("planner") == 1
    assert "Information not available in data." in resp.rendered_text


# --- AGENT-FIX-P1B: entity grounding (N1), safe logging (N3), safe retry feedback (N4) ---

_WRONG_CUSTOMER_PLAN = {
    # The question names CUST_2 (Beta Corp) but the plan queries CUST_1 (Alpha Corp, DB id C1).
    "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct", "customer": "CUST_2"}, "missing_required": []},
    "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct", "customer": "CUST_1"}}],
    "clarification": None,
}


def _two_customer_request(turn_id):
    catalog = TokenCatalog()
    catalog.register_customer("C1", "Alpha Corp")
    catalog.register_customer("C2", "Beta Corp")
    return HarnessRequest(
        user_question="What is the OTIF rate for Beta Corp?",
        turn_id=turn_id,
        session_context=SessionContext(),
        token_catalog=catalog,
        known_customers={"C1": "Alpha Corp", "C2": "Beta Corp"},
        known_carriers={},
    )


def test_harness_wrong_customer_answer_is_not_shown_as_valid(test_env):
    store, settings, audit_sink = test_env
    gateway = FakeLLMGateway()
    gateway.queue_response(_WRONG_CUSTOMER_PLAN)
    for _ in range(3):
        gateway.queue_response(_KPI_ANSWER)
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    resp = harness.run_turn(_two_customer_request("turn-p1b-n1d"))

    assert resp.is_success is False
    assert resp.is_fallback is True
    assert "cannot confirm" in resp.rendered_text
    assert "otif_pct was" not in resp.rendered_text
    assert "ENTITY_MISMATCH" in audit_sink.get_records()[0].verifier_reason_codes


def _feedback_section(messages) -> str:
    text = json.dumps(messages)
    start = text.find("<feedback_from_validator>")
    return "" if start < 0 else text[start:]


def test_harness_answer_retry_prompt_carries_no_real_name_or_resolved_id(test_env):
    store, settings, audit_sink = test_env
    gateway = FakeLLMGateway()
    gateway.queue_response(_WRONG_CUSTOMER_PLAN)
    for _ in range(3):
        gateway.queue_response(_KPI_ANSWER)
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    harness.run_turn(_two_customer_request("turn-p1b-n4"))

    answer_prompts = [req.messages for req, _ in gateway.history if req.role == "answer"]
    assert len(answer_prompts) >= 2
    retry_feedback = _feedback_section(answer_prompts[1])
    assert "ENTITY_MISMATCH" in retry_feedback
    for forbidden in ("Alpha Corp", "Beta Corp", "C1", "C2"):
        assert forbidden not in retry_feedback
    for messages in answer_prompts:
        assert "Alpha Corp" not in json.dumps(messages)
        assert "Beta Corp" not in json.dumps(messages)


_SECRET_FRAGMENT = "quarterly-margin-secret Zephyr Dynamics"


@pytest.mark.parametrize("stage", ["planner", "executor", "evidence", "answer"])
def test_harness_node_exception_logs_class_name_only(test_env, caplog, monkeypatch, stage):
    import logging

    store, settings, audit_sink = test_env
    gateway = FakeLLMGateway()
    gateway.queue_response(_KPI_PLAN)
    gateway.queue_response(_KPI_ANSWER)
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    def boom(*_args, **_kwargs):
        raise RuntimeError(_SECRET_FRAGMENT)

    target = {
        "planner": (harness.planner, "plan"),
        "executor": (harness.executor, "execute_plan"),
        "evidence": (harness.evidence_builder, "build"),
        "answer": (harness.answer_generator, "generate"),
    }[stage]
    monkeypatch.setattr(target[0], target[1], boom)

    with caplog.at_level(logging.DEBUG):
        harness.run_turn(_req(f"turn-p1b-n3-{stage}"))

    assert "RuntimeError" in caplog.text
    assert "quarterly-margin-secret" not in caplog.text
    assert "Zephyr Dynamics" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_harness_ranking_row_of_another_customer_is_not_shown_as_valid(test_env):
    """Customer-row tools cannot be filtered by customer: a row for C1 must not answer a question about C2.

    (P1-03 injection now scopes kpi_value-style plans that omit the customer, so the wrong-scope
    case is exercised with a ranking tool whose rows are other customers.)
    """
    store, settings, audit_sink = test_env
    plan = {
        "interpretation": {"intent": "customer_delay_ranking", "entities": {"customer": "CUST_2"}, "missing_required": []},
        "plan": [{"tool": "customer_delay_ranking", "args": {}}],
        "clarification": None,
    }
    gateway = FakeLLMGateway()
    gateway.queue_response(plan)
    for _ in range(3):
        gateway.queue_response({"statements": [{"statement_code": "KPI_BREAKDOWN_ITEM", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    resp = harness.run_turn(_two_customer_request("turn-p1b-p102"))

    assert resp.is_success is False
    assert "Information not available in data" in resp.rendered_text
    assert "ENTITY_MISMATCH" in audit_sink.get_records()[0].verifier_reason_codes


# --- AGENT-FIX-P1B P1-03: deterministic customer-scope injection at plan validation ---

def _scope_harness(test_env, plan, answers=1):
    store, settings, audit_sink = test_env
    gateway = FakeLLMGateway()
    gateway.queue_response(plan)
    for _ in range(answers):
        gateway.queue_response({"statements": [{"statement_code": "KPI_TREND_POINT", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)
    seen = {}
    real = harness.executor.execute_plan

    def spy(input_data):
        seen["args"] = [dict(step.args) for step in input_data.plan.plan]
        seen["turn"] = input_data.turn_context
        return real(input_data)

    harness.executor.execute_plan = spy
    return harness, seen


def _customer_request(turn_id, question="What is the OTIF trend for Alpha Corp?"):
    catalog = TokenCatalog()
    catalog.register_customer("C1", "Alpha Corp")
    catalog.register_customer("C2", "Beta Corp")
    return HarnessRequest(
        user_question=question, turn_id=turn_id, session_context=SessionContext(),
        token_catalog=catalog, known_customers={"C1": "Alpha Corp", "C2": "Beta Corp"}, known_carriers={},
    )


def _trend_plan(args=None, tool="kpi_trend", customer="CUST_1"):
    return {
        "interpretation": {"intent": "trend", "entities": {"kpi_key": "otif_pct", "customer": customer}, "missing_required": []},
        "plan": [{"tool": tool, "args": args if args is not None else {"kpi_key": "otif_pct", "interval": "month"}}],
        "clarification": None,
    }


def test_harness_injects_customer_token_into_scopable_step_and_answer_verifies(test_env):
    harness, seen = _scope_harness(test_env, _trend_plan())
    resp = harness.run_turn(_customer_request("turn-p103-a"))
    assert seen["args"] == [{"kpi_key": "otif_pct", "interval": "month", "customer": "CUST_1"}]
    assert resp.is_success is True, resp.rendered_text
    assert resp.is_fallback is False


def test_harness_does_not_overwrite_existing_customer_arg(test_env):
    """The question is about CUST_2 but the plan already scopes the step to CUST_1 (C1 has data).

    Injection must keep CUST_1, and the verifier must then reject the evidence as ENTITY_MISMATCH
    (an unknown second customer would only give a plain NO_DATA and prove nothing).
    """
    plan = _trend_plan(args={"kpi_key": "otif_pct", "interval": "month", "customer": "CUST_1"}, customer="CUST_2")
    harness, seen = _scope_harness(test_env, plan, answers=3)
    resp = harness.run_turn(_customer_request("turn-p103-b", question="What is the OTIF trend for Beta Corp?"))
    assert seen["args"][0]["customer"] == "CUST_1"  # conflicting arg kept; never silently rewritten
    assert resp.is_success is False
    assert "ENTITY_MISMATCH" in harness.audit_sink.get_records()[0].verifier_reason_codes


def test_harness_does_not_inject_customer_into_customer_dimension_breakdown(test_env):
    plan = _trend_plan(args={"kpi_key": "otif_pct", "dimension": "customer"}, tool="kpi_breakdown")
    harness, seen = _scope_harness(test_env, plan, answers=3)
    harness.run_turn(_customer_request("turn-p103-c"))
    assert "customer" not in seen["args"][0]


def test_harness_does_not_inject_customer_into_tool_without_customer_filter(test_env):
    plan = _trend_plan(args={"entity_type": "customer", "query_text": ""}, tool="entity_lookup")
    harness, seen = _scope_harness(test_env, plan, answers=3)
    harness.run_turn(_customer_request("turn-p103-c2"))
    assert "customer" not in seen["args"][0]


def test_harness_injection_adds_no_llm_call_and_no_tool_step(test_env):
    harness, seen = _scope_harness(test_env, _trend_plan())
    resp = harness.run_turn(_customer_request("turn-p103-d"))
    assert resp.llm_call_count == 2  # one planner call + one answer call, as without injection
    assert seen["turn"].tool_step_count == 1
    assert len(seen["args"]) == 1


def test_harness_ranking_row_of_another_customer_is_rejected_even_when_plan_passes_customer_arg(test_env):
    """A customer arg on a tool that ignores it (customer_delay_ranking) is refused (AGENT-FIX-P2D S6): the executor
    rejects arguments the tool schema does not declare, so portfolio rows can never look scoped through it."""
    store, settings, audit_sink = test_env
    plan = {
        "interpretation": {"intent": "customer_delay_ranking", "entities": {"customer": "CUST_2"}, "missing_required": []},
        "plan": [{"tool": "customer_delay_ranking", "args": {"customer": "CUST_2"}}],
        "clarification": None,
    }
    gateway = FakeLLMGateway()
    gateway.queue_response(plan)
    for _ in range(3):
        gateway.queue_response({"statements": [{"statement_code": "KPI_BREAKDOWN_ITEM", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    resp = harness.run_turn(_two_customer_request("turn-p104"))

    assert resp.is_success is False
    assert "ENTITY_MISMATCH" not in audit_sink.get_records()[0].verifier_reason_codes
    assert "INVALID_SCHEMA" in audit_sink.get_records()[0].verifier_reason_codes


def test_harness_ranking_row_of_another_customer_is_rejected_when_plan_has_no_customer_arg(test_env):
    """Portfolio ranking rows are judged by their own customer, not by a (missing) customer filter."""
    store, settings, audit_sink = test_env
    plan = {
        "interpretation": {"intent": "customer_delay_ranking", "entities": {"customer": "CUST_2"}, "missing_required": []},
        "plan": [{"tool": "customer_delay_ranking", "args": {}}],
        "clarification": None,
    }
    gateway = FakeLLMGateway()
    gateway.queue_response(plan)
    for _ in range(3):
        gateway.queue_response({"statements": [{"statement_code": "KPI_BREAKDOWN_ITEM", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink)

    resp = harness.run_turn(_two_customer_request("turn-p104b"))

    assert resp.is_success is False
    assert "ENTITY_MISMATCH" in audit_sink.get_records()[0].verifier_reason_codes
