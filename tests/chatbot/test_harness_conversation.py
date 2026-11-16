"""Tests for AGENT-FIX-P0: HarnessConversationService session policy and dashboard wiring."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from supply_chain_analytics.ai.models import TokenUsage
from supply_chain_analytics.chatbot.audit import InMemoryAuditSink, TurnAuditRecord
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import ChatbotHarness, HarnessRequest, HarnessResponse
from supply_chain_analytics.chatbot.harness_conversation import HarnessConversationService
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.interpreter import LocalIntentInterpreter
from supply_chain_analytics.config.settings import Settings, get_settings
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

TURN_LIMIT_MSG = "Session turn limit reached. Local KPI controls remain available."
BUDGET_MSG = "Session token budget reached. Local KPI controls remain available."


class StubHarness:
    """Boundary stub: records calls and returns a scripted HarnessResponse or raises."""

    def __init__(self, response: HarnessResponse | Exception | None = None) -> None:
        self.settings = SimpleNamespace(chatbot_max_question_length=500)
        self.response = response if response is not None else HarnessResponse(
            rendered_text="stub answer", is_success=True, llm_call_count=2,
            audit_record=TurnAuditRecord(turn_id="t", token_usage=TokenUsage(80, 40, 120)),
        )
        self.requests: list[HarnessRequest] = []

    def run_turn(self, request: HarnessRequest) -> HarnessResponse:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_duplicate_turn_id_returns_cached_response() -> None:
    harness = StubHarness()
    service = HarnessConversationService(harness)
    ctx = SessionContext()
    first = service.submit("What is OTIF?", "t1", ctx)
    second = service.submit("What is OTIF?", "t1", ctx)
    assert second is first
    assert len(harness.requests) == 1
    assert len(ctx.turns) == 1


@pytest.mark.parametrize("question", ["", "   \n", "x" * 501])
def test_invalid_length_rejected_without_recording(question: str) -> None:
    harness = StubHarness()
    service = HarnessConversationService(harness)
    ctx = SessionContext()
    resp = service.submit(question, "t1", ctx)
    assert resp.message == "Enter a question of at most 500 characters."
    assert resp.clarification is True
    assert harness.requests == []
    assert ctx.turns == [] and ctx.question_texts == [] and ctx.submitted_ids == set()


def test_boundary_length_500_is_accepted() -> None:
    harness = StubHarness()
    resp = HarnessConversationService(harness).submit("x" * 500, "t1", SessionContext())
    assert resp.message == "stub answer"


def test_turn_limit_refused_before_harness() -> None:
    harness = StubHarness()
    service = HarnessConversationService(harness, max_turns=2)
    ctx = SessionContext()
    service.submit("q1", "t1", ctx)
    service.submit("q2", "t2", ctx)
    resp = service.submit("q3", "t3", ctx)
    assert resp.message == TURN_LIMIT_MSG and resp.clarification is True
    assert len(harness.requests) == 2
    assert len(ctx.turns) == 2 and "t3" not in ctx.submitted_ids


def test_budget_refusal_before_harness() -> None:
    harness = StubHarness()
    service = HarnessConversationService(harness, token_budget=3000)
    ctx = SessionContext(tokens_reserved=1000)  # 1000 + 2048 reserve > 3000
    resp = service.submit("q", "t1", ctx)
    assert resp.message == BUDGET_MSG and resp.clarification is True
    assert harness.requests == []
    assert ctx.turns == []


def test_known_usage_is_charged_and_attempts_counted() -> None:
    harness = StubHarness()
    ctx = SessionContext()
    HarnessConversationService(harness).submit("q", "t1", ctx)
    assert ctx.tokens_reserved == 120
    assert ctx.physical_attempts == 2


def test_unknown_usage_exhausts_budget_and_blocks_next_turn() -> None:
    harness = StubHarness(HarnessResponse(rendered_text="a", is_success=True, llm_call_count=1,
                                          token_usage_known=False))
    service = HarnessConversationService(harness, token_budget=20_000)
    ctx = SessionContext()
    first = service.submit("q1", "t1", ctx)
    assert first.message == "a"
    assert ctx.tokens_reserved == 20_000
    second = service.submit("q2", "t2", ctx)
    assert second.message == BUDGET_MSG
    assert len(harness.requests) == 1


def test_harness_exception_exhausts_budget_and_reraises() -> None:
    harness = StubHarness(RuntimeError("boom"))
    service = HarnessConversationService(harness, token_budget=20_000)
    ctx = SessionContext()
    with pytest.raises(RuntimeError, match="boom"):
        service.submit("q", "t1", ctx)
    assert ctx.tokens_reserved == 20_000
    assert service.submit("q2", "t2", ctx).message == BUDGET_MSG


def test_clarification_flag_passes_through() -> None:
    harness = StubHarness(HarnessResponse(rendered_text="Which customer?", is_success=True,
                                          is_clarification=True, llm_call_count=1))
    resp = HarnessConversationService(harness).submit("q", "t1", SessionContext())
    assert resp.clarification is True and resp.message == "Which customer?"


def test_end_to_end_with_real_harness_and_fake_gateway(permanent_db) -> None:
    store, _ = permanent_db
    settings = Settings(chatbot_live_groq_enabled=False)
    gateway = FakeLLMGateway()
    gateway.queue_response({
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
        "clarification": None,
    })
    gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=InMemoryAuditSink())
    service = HarnessConversationService(harness)
    ctx = SessionContext()

    resp = service.submit("What is the OTIF rate?", "turn-e2e", ctx)

    assert "otif_pct was" in resp.message
    assert ctx.turns == [resp]
    assert ctx.question_texts == ["What is the OTIF rate?"]
    assert ctx.tokens_reserved == 120  # two FakeLLMGateway calls at 60 tokens each
    assert ctx.physical_attempts == 2


def _live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "true")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_testdummy1234567890abcdef")
    get_settings.cache_clear()


def test_chat_conversation_live_uses_harness_and_builds_no_groq_client(monkeypatch, permanent_db) -> None:
    import groq
    from supply_chain_analytics.dashboard import chat_adapter

    def forbidden(*args, **kwargs):
        raise AssertionError("A Groq client must not be constructed")

    monkeypatch.setattr(groq, "Groq", forbidden)
    store, _ = permanent_db
    _live_env(monkeypatch)
    try:
        harness = ChatbotHarness(store=store, settings=get_settings(), gateway=FakeLLMGateway())
        monkeypatch.setattr(chat_adapter, "configured_harness", lambda: harness)
        service = chat_adapter.chat_conversation()
        assert isinstance(service, HarnessConversationService)
        settings = get_settings()
        assert service.max_turns == settings.chatbot_max_turns
        assert service.token_budget == settings.chatbot_session_token_budget
    finally:
        get_settings.cache_clear()


def test_chat_conversation_disabled_keeps_local_interpreter(monkeypatch) -> None:
    from supply_chain_analytics.dashboard import chat_adapter

    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "false")
    get_settings.cache_clear()
    try:
        service = chat_adapter.chat_conversation()
        assert isinstance(service, ConversationService)
        assert isinstance(service.interpreter, LocalIntentInterpreter)
    finally:
        get_settings.cache_clear()


def test_known_usage_without_audit_record_is_still_charged() -> None:
    harness = StubHarness(HarnessResponse(rendered_text="a", is_success=True, llm_call_count=2,
                                          audit_record=None, token_usage_known=True, tokens_used=75))
    ctx = SessionContext()
    HarnessConversationService(harness).submit("q", "t1", ctx)
    assert ctx.tokens_reserved == 75


def test_real_harness_response_reports_turn_token_total(permanent_db) -> None:
    store, _ = permanent_db
    gateway = FakeLLMGateway()
    gateway.queue_response({
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
        "clarification": None,
    })
    gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=Settings(chatbot_live_groq_enabled=False),
                             gateway=gateway, audit_sink=InMemoryAuditSink())
    result = harness.run_turn(HarnessRequest(user_question="What is the OTIF rate?", turn_id="t-tok",
                                             session_context=SessionContext()))
    assert result.token_usage_known is True
    assert result.tokens_used == 120  # two FakeLLMGateway calls at 60 tokens each
