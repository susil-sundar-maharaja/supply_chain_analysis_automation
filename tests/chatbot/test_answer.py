"""Tests for milestone AGENT-M7: Answer generation, JSON schema, Python templates, detokenization.

PRD §16.2–§16.5:
- Answer LLM returns JSON {statement_code, evidence_ids} entries only.
- No free sentences, arbitrary numbers, or entity names from LLM.
- Python renders English from templates deterministically.
- LLM sees opaque tokens (CUST_1, CARR_1); code detokenizes only at final render.
- Real entity names in LLM output trigger EntityLeakError.
- Unknown tokens in LLM output fail validation.
- NO_DATA answered deterministically as 'Information not available in data.'
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import pytest

from supply_chain_analytics.chatbot.answer import (
    ANSWER_JSON_SCHEMA,
    AnswerGenerationRequest,
    AnswerGenerationResult,
    AnswerGenerator,
    AnswerStatement,
)
from supply_chain_analytics.chatbot.answer_templates import (
    STATEMENT_CATALOG,
    StatementCode,
    detokenize_rendered_text,
    render_answer,
    render_statement,
)
from supply_chain_analytics.chatbot.contracts import DataLimitation
from supply_chain_analytics.chatbot.evidence import (
    EvidenceStore,
    TurnEvidenceRecord,
)
from supply_chain_analytics.chatbot.gateway import (
    FakeLLMGateway,
    TurnBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.chatbot.tokenization import EntityLeakError, TokenCatalog
from supply_chain_analytics.config.settings import Settings


def _create_sample_evidence_store(turn_id: str = "turn_001") -> EvidenceStore:
    """Fixture helper producing diverse evidence records across KPI domains."""
    records = (
        TurnEvidenceRecord(
            evidence_id="E1",
            turn_id=turn_id,
            source_step=0,
            source_tool="kpi_value",
            metric_name="OTIF Percentage",
            kpi_key="otif_pct",
            value=Decimal("92.50"),
            unit="%",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            is_supported=True,
            details={"numerator": "925", "denominator": "1000"},
        ),
        TurnEvidenceRecord(
            evidence_id="E2",
            turn_id=turn_id,
            source_step=1,
            source_tool="compare_periods",
            metric_name="OTIF Percentage",
            kpi_key="otif_pct",
            value=Decimal("92.50"),
            unit="%",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            is_supported=True,
            details={
                "comparison_value": "95.00",
                "absolute_change": "-2.50",
                "percentage_change": "-2.63",
            },
        ),
        TurnEvidenceRecord(
            evidence_id="E3",
            turn_id=turn_id,
            source_step=2,
            source_tool="kpi_breakdown",
            metric_name="Delivery Delay",
            kpi_key="average_delivery_delay",
            value=Decimal("1.25"),
            unit="days",
            dimension="customer",
            dimension_value="CUST_1",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            is_supported=True,
        ),
        TurnEvidenceRecord(
            evidence_id="E4",
            turn_id=turn_id,
            source_step=3,
            source_tool="diagnose_kpi",
            metric_name="OTIF Shortfall Fact",
            kpi_key="otif_pct",
            value=None,
            unit="",
            evidence_kind="FACT",
            is_supported=True,
            details={"summary": "OTIF fell below target due to transit delays on North Route."},
        ),
        TurnEvidenceRecord(
            evidence_id="E5",
            turn_id=turn_id,
            source_step=3,
            source_tool="diagnose_kpi",
            metric_name="Transit Congestion Hypothesis",
            kpi_key="otif_pct",
            value=None,
            unit="",
            evidence_kind="HYPOTHESIS",
            is_supported=False,
            details={"possible_factor": "Seasonal fog or border checkpoint delays."},
        ),
        TurnEvidenceRecord(
            evidence_id="E6",
            turn_id=turn_id,
            source_step=3,
            source_tool="diagnose_kpi",
            metric_name="Action Recommendation",
            kpi_key="otif_pct",
            value=None,
            unit="",
            evidence_kind="RECOMMENDATION",
            is_supported=True,
            details={
                "action_id": "ACT_001",
                "suggested_investigation": "Audit carrier dispatch logs on North Route",
                "accountable_role": "Logistics Lead",
                "measurement_window_days": 14,
            },
        ),
        TurnEvidenceRecord(
            evidence_id="E7",
            turn_id=turn_id,
            source_step=4,
            source_tool="carrier_ranking",
            metric_name="Carrier Recommendation",
            value=Decimal("14.50"),
            unit="currency/kg",
            filters={"carrier": "CARR_1", "priority": "cost"},
            is_supported=True,
            details={
                "carrier_token": "CARR_1",
                "rank": 1,
                "priority": "cost",
                "metric_value": "14.50",
                "shipment_count": 10,
                "date_range": "2026-01-05 to 2026-01-28",
            },
        ),
        TurnEvidenceRecord(
            evidence_id="E8",
            turn_id=turn_id,
            source_step=4,
            source_tool="carrier_ranking",
            metric_name="Stale Rate Warning",
            value=None,
            unit="",
            filters={"carrier": "CARR_2"},
            is_supported=True,
            details={
                "carrier_token": "CARR_2",
                "latest_shipment_date": "2025-05-10",
                "stale_months": 6,
            },
        ),
        TurnEvidenceRecord(
            evidence_id="E9",
            turn_id=turn_id,
            source_step=4,
            source_tool="carrier_ranking",
            metric_name="Cautionary Vehicle Note",
            value=None,
            unit="",
            is_supported=True,
            details={
                "note": "Direct comparison may not be like-for-like due to differing vehicle types.",
            },
        ),
        TurnEvidenceRecord(
            evidence_id="E10",
            turn_id=turn_id,
            source_step=4,
            source_tool="carrier_ranking",
            metric_name="Estimated Total Cost",
            value=Decimal("7250.00"),
            unit="currency",
            filters={"carrier": "CARR_1"},
            is_supported=True,
            details={
                "carrier_token": "CARR_1",
                "quantity_kg": "500",
                "cost_per_kg": "14.50",
                "estimated_total": "7250.00",
            },
        ),
    )
    return EvidenceStore(records=records, total_bytes=2048)


def test_answer_json_schema_shape() -> None:
    """The Answer JSON schema enforces statements array with statement_code and evidence_ids only."""
    assert ANSWER_JSON_SCHEMA["type"] == "object"
    assert "statements" in ANSWER_JSON_SCHEMA["properties"]
    assert "statements" in ANSWER_JSON_SCHEMA["required"]
    item_props = ANSWER_JSON_SCHEMA["properties"]["statements"]["items"]["properties"]
    assert "statement_code" in item_props
    assert "evidence_ids" in item_props
    # Prohibit arbitrary commentary or computed numbers in schema
    assert "commentary" not in item_props
    assert "answer_text" not in item_props
    assert "computed_value" not in item_props


def test_render_kpi_value_template() -> None:
    """KPI_VALUE template deterministically renders metric, value, unit, and period from evidence."""
    store = _create_sample_evidence_store()
    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    text = render_statement(stmt, store)
    assert text == "OTIF Percentage was 92.50% from 2026-01-01 to 2026-01-31."


def test_render_kpi_comparison_template() -> None:
    """KPI_COMPARISON template renders absolute and percentage changes deterministically."""
    store = _create_sample_evidence_store()
    stmt = AnswerStatement(statement_code=StatementCode.KPI_COMPARISON, evidence_ids=("E2",))
    text = render_statement(stmt, store)
    assert "OTIF Percentage" in text
    assert "changed by -2.50" in text
    assert "-2.63%" in text


def test_render_kpi_breakdown_template_with_token() -> None:
    """KPI_BREAKDOWN template renders dimensional slice preserving opaque tokens."""
    store = _create_sample_evidence_store()
    stmt = AnswerStatement(statement_code=StatementCode.KPI_BREAKDOWN_ITEM, evidence_ids=("E3",))
    text = render_statement(stmt, store)
    assert "customer CUST_1" in text
    assert "Delivery Delay was 1.25 days" in text


def test_render_diagnostic_fact_and_hypothesis() -> None:
    """Diagnostic templates distinguish verified facts from possible hypotheses (PRD §16.5 item 5)."""
    store = _create_sample_evidence_store()
    
    # Supported fact
    stmt_fact = AnswerStatement(statement_code=StatementCode.DIAGNOSTIC_FACT, evidence_ids=("E4",))
    text_fact = render_statement(stmt_fact, store)
    assert text_fact.startswith("Observed finding:")
    assert "OTIF fell below target due to transit delays on North Route." in text_fact

    # Hypothesis (status: possible hypothesis; must never be claimed as confirmed cause)
    stmt_hyp = AnswerStatement(statement_code=StatementCode.DIAGNOSTIC_HYPOTHESIS, evidence_ids=("E5",))
    text_hyp = render_statement(stmt_hyp, store)
    assert text_hyp.startswith("Possible contributing factor:")
    assert "Seasonal fog or border checkpoint delays." in text_hyp


def test_render_diagnostic_action() -> None:
    """Diagnostic action template renders accountable role and measurement window from catalog."""
    store = _create_sample_evidence_store()
    stmt_act = AnswerStatement(statement_code=StatementCode.DIAGNOSTIC_ACTION, evidence_ids=("E6",))
    text_act = render_statement(stmt_act, store)
    assert text_act == "Recommended investigation: Audit carrier dispatch logs on North Route (Accountable: Logistics Lead, follow up within 14 days)."


def test_render_carrier_recommendation_rules_prd16_3() -> None:
    """Carrier recommendation templates render PRD §16.3 primary metric, warnings, notes, and estimates."""
    store = _create_sample_evidence_store()

    # 1. Primary ranking
    stmt_rank = AnswerStatement(statement_code=StatementCode.CARRIER_RANK_ITEM, evidence_ids=("E7",))
    text_rank = render_statement(stmt_rank, store)
    assert "Rank 1 carrier for cost is CARR_1 at 14.50 currency/kg" in text_rank
    assert "based on latest 10 shipments" in text_rank

    # 2. Stale rate warning
    stmt_stale = AnswerStatement(statement_code=StatementCode.CARRIER_STALE_WARNING, evidence_ids=("E8",))
    text_stale = render_statement(stmt_stale, store)
    assert "Rate evidence for carrier CARR_2 is older than 6 months" in text_stale
    assert "2025-05-10" in text_stale

    # 3. Differing vehicle types note
    stmt_note = AnswerStatement(statement_code=StatementCode.CARRIER_VEHICLE_NOTE, evidence_ids=("E9",))
    text_note = render_statement(stmt_note, store)
    assert "Direct comparison may not be like-for-like due to differing vehicle types." in text_note

    # 4. History-based estimated total
    stmt_est = AnswerStatement(statement_code=StatementCode.CARRIER_ESTIMATED_TOTAL, evidence_ids=("E10",))
    text_est = render_statement(stmt_est, store)
    assert "History-based estimated freight for 500 kg with CARR_1 is 7250.00 currency" in text_est
    assert "(estimate only, not a formal quote)" in text_est


def test_render_no_data_and_limitations() -> None:
    """Empty store or missing evidence yields clean 'Information not available in data'."""
    empty_store = EvidenceStore()
    stmt = AnswerStatement(statement_code=StatementCode.NO_DATA, evidence_ids=())
    text = render_statement(stmt, empty_store)
    assert text == "Information not available in data."


def test_detokenize_at_final_render() -> None:
    """Opaque tokens (CUST_1, CARR_1) are detokenized strictly at the final render step."""
    catalog = TokenCatalog()
    catalog.register_customer("cust_42", "Acme Industries")
    catalog.register_carrier("carr_07", "FastFreight Logistics")

    raw_text = "Top carrier for customer CUST_1 is CARR_1 with rate 14.50 currency/kg."
    rendered = detokenize_rendered_text(raw_text, catalog)
    assert rendered == "Top carrier for customer Acme Industries is FastFreight Logistics with rate 14.50 currency/kg."


def test_answer_generator_end_to_end_with_fake_gateway() -> None:
    """AnswerGenerator dispatches through FakeLLMGateway, validates schema, renders templates, and detokenizes."""
    catalog = TokenCatalog()
    cust_token = catalog.register_customer("c_01", "Beta Manufacturing")
    carr_token = catalog.register_carrier("cr_01", "Speedy Cargo")

    store = _create_sample_evidence_store()
    settings = Settings()

    # Canned structured response from Answer LLM (codes and evidence IDs only)
    canned_payload = {
        "statements": [
            {"statement_code": StatementCode.KPI_VALUE, "evidence_ids": ["E1"]},
            {"statement_code": StatementCode.CARRIER_RANK_ITEM, "evidence_ids": ["E7"]},
        ]
    }
    fake_gateway = FakeLLMGateway(default_canned_response=canned_payload)

    turn = TurnContext(turn_id="turn_answer_001")
    generator = AnswerGenerator(gateway=fake_gateway, settings=settings)

    req = AnswerGenerationRequest(
        user_question=f"What was OTIF and best carrier for customer {cust_token}?",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn,
    )

    result = generator.generate(req)

    assert result.is_success is True
    assert len(result.statements) == 2
    assert result.statements[0].statement_code == StatementCode.KPI_VALUE
    assert result.statements[1].statement_code == StatementCode.CARRIER_RANK_ITEM

    # AGENT-FIX-P2A item 5: the generator never detokenizes; the harness render step does, once, after verification.
    assert "CARR_1" in result.raw_text
    assert "Speedy Cargo" not in result.final_text
    assert result.final_text == result.raw_text
    assert "92.50%" in result.final_text
    assert turn.llm_call_count == 1


def test_answer_generator_anti_leak_fails_closed() -> None:
    """If real customer or carrier names leak in LLM output, AnswerGenerator rejects it."""
    catalog = TokenCatalog()
    catalog.register_customer("c_99", "Secret Corporation")

    store = _create_sample_evidence_store()
    settings = Settings()

    # Malicious or buggy LLM output leaking real name in statement_code or evidence_ids
    leaked_payload = {
        "statements": [
            {"statement_code": StatementCode.KPI_VALUE, "evidence_ids": ["E1", "Secret Corporation"]},
        ]
    }
    fake_gateway = FakeLLMGateway(default_canned_response=leaked_payload)

    turn = TurnContext(turn_id="turn_answer_leak")
    generator = AnswerGenerator(gateway=fake_gateway, settings=settings)

    req = AnswerGenerationRequest(
        user_question="Check OTIF",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn,
    )

    result = generator.generate(req)
    assert result.is_success is False
    assert result.error_code == "ENTITY_LEAK_DETECTED"
    assert "cannot confirm" in result.final_text.lower() or "sorry" in result.final_text.lower()


def test_answer_generator_budget_exhaustion() -> None:
    """When per-turn LLM call budget is exhausted, AnswerGenerator fails closed."""
    catalog = TokenCatalog()
    store = _create_sample_evidence_store()
    settings = Settings()
    fake_gateway = FakeLLMGateway()

    turn = TurnContext(turn_id="turn_answer_budget", llm_call_count=6)  # Cap is 6
    generator = AnswerGenerator(gateway=fake_gateway, settings=settings)

    req = AnswerGenerationRequest(
        user_question="Check OTIF",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn,
    )

    with pytest.raises(TurnBudgetExceededError):
        generator.generate(req)


def test_answer_generator_unknown_token_rejected_as_leak() -> None:
    """An unknown entity token in Answer LLM output is rejected as a leak (PRD §16.5 item 6)."""
    catalog = TokenCatalog()
    catalog.register_customer("c_01", "Acme")  # Registered as CUST_1
    
    store = _create_sample_evidence_store()
    settings = Settings()
    # LLM hallucinates CUST_99 which is not registered in this turn's catalog
    fake_gateway = FakeLLMGateway(
        default_canned_response={
            "statements": [
                {"statement_code": StatementCode.KPI_VALUE, "evidence_ids": ["E1", "CUST_99"]},
            ]
        }
    )

    turn = TurnContext(turn_id="turn_answer_unknown_tok")
    generator = AnswerGenerator(gateway=fake_gateway, settings=settings)

    req = AnswerGenerationRequest(
        user_question="Check OTIF",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn,
    )

    result = generator.generate(req)
    assert result.is_success is False
    assert result.error_code == "UNKNOWN_TOKEN_LEAK"
    assert "cannot confirm" in result.final_text.lower() or "sorry" in result.final_text.lower()


def test_answer_generator_unknown_statement_code_rejected() -> None:
    """Unapproved statement codes not in catalog are rejected (PRD §16.5 item 6)."""
    catalog = TokenCatalog()
    store = _create_sample_evidence_store()
    settings = Settings()
    fake_gateway = FakeLLMGateway(
        default_canned_response={
            "statements": [
                {"statement_code": "INVENTED_CODE_XYZ", "evidence_ids": ["E1"]},
            ]
        }
    )

    turn = TurnContext(turn_id="turn_answer_bad_code")
    generator = AnswerGenerator(gateway=fake_gateway, settings=settings)

    req = AnswerGenerationRequest(
        user_question="Check OTIF",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn,
    )

    result = generator.generate(req)
    assert result.is_success is False
    assert result.error_code == "UNKNOWN_STATEMENT_CODE"


def test_answer_generator_includes_validator_feedback() -> None:
    """Previous validator feedback is included in prompt for internal retry loop."""
    catalog = TokenCatalog()
    store = _create_sample_evidence_store()
    settings = Settings()
    fake_gateway = FakeLLMGateway(
        default_canned_response={
            "statements": [
                {"statement_code": StatementCode.KPI_VALUE, "evidence_ids": ["E1"]},
            ]
        }
    )

    turn = TurnContext(turn_id="turn_answer_fb")
    generator = AnswerGenerator(gateway=fake_gateway, settings=settings)

    req = AnswerGenerationRequest(
        user_question="Check OTIF",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn,
        previous_feedback="Evidence E99 not found. Cite existing evidence only.",
    )

    generator.generate(req)
    assert len(fake_gateway.history) == 1
    req_sent = fake_gateway.history[0][0]
    user_prompt = req_sent.messages[1]["content"]
    assert "<feedback_from_validator>" in user_prompt
    assert "Evidence E99 not found" in user_prompt


def test_render_all_statement_codes_no_crash() -> None:
    """Every approved statement code in STATEMENT_CATALOG renders without crashing even on minimal evidence."""
    store = _create_sample_evidence_store()
    for code in StatementCode:
        stmt = AnswerStatement(statement_code=code, evidence_ids=("E1",))
        text = render_statement(stmt, store)
        assert isinstance(text, str)
        assert len(text) > 0



# --- AGENT-FIX-P1B N3/N4: no real entity names in logs or retry feedback ---

def test_answer_generator_leak_log_and_feedback_never_contain_real_name(caplog) -> None:
    import logging

    catalog = TokenCatalog()
    catalog.register_customer("c_99", "Secret Corporation")
    leaked_payload = {
        "statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1", "Secret Corporation"]}]
    }
    generator = AnswerGenerator(gateway=FakeLLMGateway(default_canned_response=leaked_payload), settings=Settings())
    req = AnswerGenerationRequest(
        user_question="Check OTIF",
        evidence_store=_create_sample_evidence_store(),
        token_catalog=catalog,
        turn_context=TurnContext(turn_id="turn_answer_leak_log"),
    )

    with caplog.at_level(logging.DEBUG):
        result = generator.generate(req)

    assert result.error_code == "ENTITY_LEAK_DETECTED"
    assert "Secret Corporation" not in caplog.text
    assert "Secret Corporation" not in (result.feedback_for_model or "")
