from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from streamlit.testing.v1 import AppTest

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryResult,
    CorrectiveActionItem,
    DiagnosticFinding,
    FindingLabel,
    SupportingEvidence,
)
from supply_chain_analytics.chatbot.intent import ConversationResponse
from supply_chain_analytics.chatbot.interpreter import InterpretationError
from supply_chain_analytics.dashboard import ai_adapter, chat_adapter, queries
from supply_chain_analytics.kpi.models import AnalyticsFilters


APP_PATH = Path(__file__).resolve().parents[2] / "src" / "supply_chain_analytics" / "dashboard" / "app.py"


@pytest.fixture
def ai_page(dashboard_query_stubs, monkeypatch):
    run_id = uuid4()
    monkeypatch.setattr(ai_adapter, "eligible_run_id", lambda: run_id)
    monkeypatch.setattr(queries, "get_customer_options", lambda: (("C-1", "Customer One"),))
    monkeypatch.setattr(queries, "get_product_category_options", lambda: ("Category One",))
    monkeypatch.setattr(queries, "get_plant_options", lambda: (("P-1", "Plant One"),))
    monkeypatch.setattr(queries, "get_warehouse_options", lambda: (("W-1", "Warehouse One"),))
    monkeypatch.setattr(queries, "get_carrier_options", lambda: (("CAR-1", "Carrier One"),))
    return {"run_id": run_id}


def _open_page():
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    app.switch_page("pages/ai_insights.py").run()
    assert not app.exception
    return app


def test_no_run_is_safe_and_stops(dashboard_query_stubs, monkeypatch):
    monkeypatch.setattr(ai_adapter, "eligible_run_id", lambda: None)
    app = _open_page()
    assert app.title[0].value == "AI Insights"
    assert any("No analytically ready run" in item.value for item in app.info)
    assert not app.chat_input
    assert not app.exception


def test_chat_interface_renders_pure_chatbot_and_forms_are_removed(ai_page):
    app = _open_page()
    assert not app.exception
    assert app.title[0].value == "AI Insights"

    # Visible page must contain chat input
    assert len(app.chat_input) == 1
    assert app.chat_input[0].placeholder == "Ask a supply chain question"

    # Removed from visible UI:
    # 1. Analytical filter forms, carrier comparison forms, deterministic diagnosis forms, local KPI forms
    form_buttons = [b for b in app.button if b.key and "FormSubmitter" in b.key]
    assert len(form_buttons) == 0

    # 2. KPI selection controls (selectboxes)
    assert len(app.selectbox) == 0

    # 3. Multiselect filters
    assert len(app.multiselect) == 0

    # 4. Batch insight generation controls
    assert not any(b.label == "Generate Insights" for b in app.button)

    # 5. Raw internal KPI tables
    assert len(app.table) == 0


def _live_harness_stub(monkeypatch, message):
    """Enable live dispatch but replace the harness with an offline stub (no provider, no sockets)."""
    from supply_chain_analytics.chatbot.harness import HarnessResponse

    class StubHarness:
        settings = SimpleNamespace(chatbot_max_question_length=500)

        def __init__(self):
            self.questions = []

        def run_turn(self, request):
            self.questions.append(request.user_question)
            return HarnessResponse(rendered_text=message, is_success=True, llm_call_count=2)

    harness = StubHarness()
    monkeypatch.setattr(chat_adapter, "configured_harness", lambda: harness)
    monkeypatch.setattr(
        chat_adapter,
        "get_settings",
        lambda: SimpleNamespace(
            groq_api_key=SecretStr("fake-only"),
            chatbot_live_groq_enabled=True,
            chatbot_max_turns=40,
            chatbot_session_token_budget=20_000,
        ),
    )
    return harness


def test_chat_submission_uses_mocked_provider_and_updates_history(ai_page, monkeypatch):
    harness = _live_harness_stub(monkeypatch, "The otif_pct was 94.50 percent.")

    app = _open_page()
    app.chat_input[0].set_value("How is OTIF doing?").run()
    assert not app.exception

    # Conversation state updated through the harness
    context = app.session_state["chatbot_m2_context"]
    assert len(context.turns) == 1
    assert harness.questions == ["How is OTIF doing?"]

    # User question and harness answer in chat
    rendered_md = " ".join(item.value for item in app.markdown)
    assert "How is OTIF doing?" in rendered_md
    assert "94.50 percent" in rendered_md
    assert len(app.table) == 0


def test_chat_state_survives_normal_streamlit_rerun(ai_page, monkeypatch):
    harness = _live_harness_stub(monkeypatch, "The otif_pct was 92.00 percent.")

    app = _open_page()
    app.chat_input[0].set_value("Check OTIF").run()
    assert not app.exception
    assert len(app.session_state["chatbot_m2_context"].turns) == 1

    # Execute normal rerun
    app.run()
    assert not app.exception
    # Turns remain preserved and the harness is not called again
    assert len(app.session_state["chatbot_m2_context"].turns) == 1
    assert harness.questions == ["Check OTIF"]
    rendered_md = " ".join(item.value for item in app.markdown)
    assert "Check OTIF" in rendered_md


def test_supported_chatbot_diagnostic_and_findings_render_cleanly(ai_page, monkeypatch):
    finding = DiagnosticFinding(
        label=FindingLabel.FACT,
        summary="OTIF dropped by 5 percentage points due to late shipments.",
        metric_name="otif_pct",
        date_basis="actual_delivery_date",
        evidence_ids=("kpi:otif_pct",),
        eligible_rows=100,
    )
    action = CorrectiveActionItem(
        action_id="ACT-01",
        observed_issue="Delivery delay spike",
        evidence_ids=("kpi:otif_pct",),
        possible_contributing_factor="Carrier dispatch delays",
        suggested_investigation="Review carrier dispatch exceptions",
        accountable_role="Logistics Manager",
        follow_up_kpi="otif_pct",
        measurement_window_days=14,
    )
    result = AnalyticsQueryResult(
        operation=AnalyticsOperationType.DIAGNOSE_KPI,
        filters_applied=AnalyticsFilters(),
        items=(),
        findings=(finding,),
        actions=(action,),
    )

    class MockConversationService:
        def submit(self, question, turn_id, context):
            resp = ConversationResponse("Diagnostic evidence below.", evidence=result)
            context.turns.append(resp)
            context.question_texts.append(question)
            return resp

    monkeypatch.setattr(chat_adapter, "chat_conversation", lambda: MockConversationService())

    app = _open_page()
    app.chat_input[0].set_value("Why is OTIF declining?").run()
    assert not app.exception

    rendered_md = " ".join(item.value for item in app.markdown)
    assert "OTIF dropped by 5 percentage points" in rendered_md
    assert "Delivery delay spike" in rendered_md
    assert "Review carrier dispatch exceptions" in rendered_md
    # Raw tables should be completely absent
    assert len(app.table) == 0


def test_enabled_chat_without_key_fails_safely(ai_page, monkeypatch):
    monkeypatch.setattr(
        chat_adapter,
        "get_settings",
        lambda: SimpleNamespace(
            groq_api_key=None,
            chatbot_live_groq_enabled=True,
            chatbot_max_turns=40,
            chatbot_session_token_budget=20_000,
        ),
    )
    monkeypatch.setattr(chat_adapter, "configured_store", lambda: object())
    monkeypatch.setattr(chat_adapter, "ReadOnlyAnalyticsEngine", lambda store: object())
    with pytest.raises(InterpretationError, match="configured Groq key"):
        chat_adapter.chat_conversation()


def test_conversation_service_is_built_once_per_session_across_questions(ai_page, monkeypatch):
    harness = _live_harness_stub(monkeypatch, "The otif_pct was 94.50 percent.")
    builds = []
    original = chat_adapter.configured_harness
    monkeypatch.setattr(chat_adapter, "configured_harness", lambda: builds.append(1) or original())

    app = _open_page()
    app.chat_input[0].set_value("How is OTIF doing?").run()
    app.chat_input[0].set_value("And on-time delivery?").run()
    assert not app.exception

    assert harness.questions == ["How is OTIF doing?", "And on-time delivery?"]
    assert len(builds) == 1


def test_session_conversation_rebuilds_only_when_live_gate_flag_changes(monkeypatch):
    built = []
    flag = {"live": False}
    monkeypatch.setattr(chat_adapter, "live_dispatch_enabled", lambda: flag["live"])
    monkeypatch.setattr(chat_adapter, "chat_conversation", lambda: built.append(flag["live"]) or object())
    state: dict = {}

    first = chat_adapter.session_conversation(state)
    assert chat_adapter.session_conversation(state) is first
    assert built == [False]

    flag["live"] = True
    second = chat_adapter.session_conversation(state)
    assert second is not first
    assert chat_adapter.session_conversation(state) is second
    assert built == [False, True]
