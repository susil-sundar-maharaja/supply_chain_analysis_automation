"""Tests for milestone AGENT-M9 / PRD §16.5 item 7: Deterministic code FinalVerifier.

PRD §16.5 item 7:
- Final verification (code, no LLM). Before any answer is returned:
  1. Evidence IDs valid and owned by the turn.
  2. Every rendered number exactly equals its evidence value.
  3. Entity and period match the question.
  4. No name or token leak.
  5. No SQL, path, secret, or raw error text.
  6. Every part of the question is covered or flagged as a limitation.
- Failure returns reason code to the LLM as feedback (answer retry budget 2).
- After retries exhausted: verified statements returned with 'information not available in data'
  for the rest; if none verified, fixed 'cannot confirm' fallback returned.
- Reason codes go to the audit record only, never to the user.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import pytest

from supply_chain_analytics.chatbot.answer import AnswerStatement
from supply_chain_analytics.chatbot.answer_templates import StatementCode, render_statement
from supply_chain_analytics.chatbot.contracts import DataLimitation
from supply_chain_analytics.chatbot.evidence import EvidenceStore, TurnEvidenceRecord
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.chatbot.verifier import (
    CANNOT_CONFIRM_FALLBACK,
    FinalVerificationRequest,
    FinalVerificationResult,
    FinalVerifier,
)


@pytest.fixture
def clean_setup():
    turn_ctx = TurnContext(turn_id="turn-verifier-test")
    catalog = TokenCatalog()
    cust_token = catalog.register_customer("c1", "Apex Global")

    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id="turn-verifier-test",
        source_step=1,
        source_tool="kpi_value",
        metric_name="OTIF Rate",
        value=Decimal("94.5"),
        unit="%",
        kpi_key="otif_pct",
        filters={"customer": "c1"},
        is_supported=True,
    )
    store = EvidenceStore(records=(rec,))
    return turn_ctx, store, catalog, cust_token


def test_verifier_passes_clean_verified_answer(clean_setup):
    """Clean statement citing valid E1 passes all PRD §16.5 item 7 checks."""
    turn_ctx, store, catalog, cust_token = clean_setup
    verifier = FinalVerifier()

    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    # AGENT-FIX-P2B: hand-written prose with an ungrounded "30" is now (correctly) a NUMERIC_MISMATCH,
    # so the texts are the deterministic template rendering of the cited statement.
    raw_text = render_statement(stmt, store)
    final_text = raw_text

    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text=raw_text,
        final_text=final_text,
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
        expected_customer_id="c1",
        expected_period_label="last 30 days",
    )
    res = verifier.verify(req)
    assert res.is_valid is True
    assert len(res.verified_statements) == 1
    assert len(res.rejected_statements) == 0
    assert res.reason_codes == ()
    assert "94.5" in res.safe_rendered_text


def test_verifier_catches_unknown_evidence_id(clean_setup):
    """Citing non-existent evidence ID fails closed with UNKNOWN_EVIDENCE_ID."""
    turn_ctx, store, catalog, _ = clean_setup
    verifier = FinalVerifier()

    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E99",))
    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text="OTIF Rate was 90.0% for last 30 days.",
        final_text="OTIF Rate was 90.0% for Apex Global for last 30 days.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert "UNKNOWN_EVIDENCE_ID" in res.reason_codes
    assert len(res.verified_statements) == 0


def test_verifier_catches_cross_turn_leak(clean_setup):
    """Evidence record belonging to a different turn fails closed with CROSS_TURN_EVIDENCE_LEAK."""
    turn_ctx, store, catalog, _ = clean_setup
    foreign_rec = TurnEvidenceRecord(
        evidence_id="E2",
        turn_id="turn-other-user",
        source_step=1,
        source_tool="kpi_value",
        metric_name="OTIF Rate",
        value=Decimal("80.0"),
        unit="%",
        kpi_key="otif_pct",
        is_supported=True,
    )
    store = EvidenceStore(records=store.records + (foreign_rec,))
    verifier = FinalVerifier()

    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E2",))
    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text="OTIF Rate was 80.0%.",
        final_text="OTIF Rate was 80.0%.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert "CROSS_TURN_EVIDENCE_LEAK" in res.reason_codes


def test_verifier_catches_numeric_fabrication(clean_setup):
    """Number in rendered text not present in evidence fails with NUMERIC_MISMATCH."""
    turn_ctx, store, catalog, _ = clean_setup
    verifier = FinalVerifier()

    # Evidence has 94.5, but text claims 99.9%
    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text="OTIF Rate was 99.9% for last 30 days.",
        final_text="OTIF Rate was 99.9% for Apex Global for last 30 days.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert "NUMERIC_MISMATCH" in res.reason_codes


def test_verifier_catches_entity_mismatch(clean_setup):
    """Cited evidence has customer c2 when question requested c1 -> ENTITY_MISMATCH."""
    turn_ctx, store, catalog, _ = clean_setup
    c2_rec = TurnEvidenceRecord(
        evidence_id="E2",
        turn_id="turn-verifier-test",
        source_step=2,
        source_tool="kpi_value",
        metric_name="OTIF Rate",
        value=Decimal("85.0"),
        unit="%",
        kpi_key="otif_pct",
        filters={"customer": "c2"},
        is_supported=True,
    )
    store = EvidenceStore(records=store.records + (c2_rec,))
    verifier = FinalVerifier()

    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E2",))
    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text="OTIF Rate was 85.0%.",
        final_text="OTIF Rate was 85.0%.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
        expected_customer_id="c1",  # mismatch
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert "ENTITY_MISMATCH" in res.reason_codes


def test_verifier_catches_forbidden_content(clean_setup):
    """SQL syntax, system paths, or secrets trigger FORBIDDEN_CONTENT_DETECTED."""
    turn_ctx, store, catalog, _ = clean_setup
    verifier = FinalVerifier()

    forbidden_cases = [
        "SELECT * FROM shipments WHERE id = 1",
        "Error in /home/susil/Projects/supply_chain_analysis_automation/db.sqlite",
        "API key leaked: gsk_1234567890abcdef",
        "Traceback (most recent call last): File 'engine.py', line 45",
    ]
    for text in forbidden_cases:
        stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
        req = FinalVerificationRequest(
            statements=(stmt,),
            raw_text=text,
            final_text=text,
            evidence_store=store,
            token_catalog=catalog,
            turn_context=turn_ctx,
        )
        res = verifier.verify(req)
        assert res.is_valid is False
        assert "FORBIDDEN_CONTENT_DETECTED" in res.reason_codes


def test_verifier_catches_unmapped_token_leak(clean_setup):
    """Unmapped token CUST_999 in output fails with UNKNOWN_TOKEN_LEAK."""
    turn_ctx, store, catalog, _ = clean_setup
    verifier = FinalVerifier()

    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text="OTIF Rate was 94.5% for CUST_999.",
        final_text="OTIF Rate was 94.5% for CUST_999.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert "UNKNOWN_TOKEN_LEAK" in res.reason_codes


def test_verifier_fallback_on_total_rejection(clean_setup):
    """When all statements are rejected, verifier returns safe deterministic cannot-confirm message."""
    turn_ctx, store, catalog, _ = clean_setup
    verifier = FinalVerifier()

    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E99",))
    req = FinalVerificationRequest(
        statements=(stmt,),
        raw_text="OTIF was 90.0%.",
        final_text="OTIF was 90.0%.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert res.safe_rendered_text == CANNOT_CONFIRM_FALLBACK


def test_verifier_partial_verification_retains_valid_parts(clean_setup):
    """Partial verification returns valid statements and substitutes limitation for rejected ones."""
    turn_ctx, store, catalog, _ = clean_setup
    verifier = FinalVerifier()

    valid_stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    invalid_stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E99",))

    req = FinalVerificationRequest(
        statements=(valid_stmt, invalid_stmt),
        raw_text="OTIF Rate was 94.5% for last 30 days.\nOTIF Rate was 90.0% for last 30 days.",
        final_text="OTIF Rate was 94.5% for Apex Global for last 30 days.\nOTIF Rate was 90.0% for last 30 days.",
        evidence_store=store,
        token_catalog=catalog,
        turn_context=turn_ctx,
    )
    res = verifier.verify(req)
    assert res.is_valid is False
    assert len(res.verified_statements) == 1
    assert len(res.rejected_statements) == 1
    assert "94.5" in res.safe_rendered_text
    assert "Information not available in data for the remaining requested items." in res.safe_rendered_text


# --- AGENT-FIX-P1B N1 / N4: entity + period grounding delegated to EvidenceValidator ---

_JAN = (date(2026, 1, 1), date(2026, 1, 31))
_FEB = (date(2026, 2, 1), date(2026, 2, 28))


def _grounding_setup(*, customer, period, tool="kpi_value"):
    turn_ctx = TurnContext(turn_id="turn-verifier-test")
    catalog = TokenCatalog()
    catalog.register_customer("c1", "Apex Global")
    catalog.register_customer("c2", "Beta Holdings")
    rec = TurnEvidenceRecord(
        evidence_id="E1",
        turn_id="turn-verifier-test",
        source_step=0,
        source_tool=tool,
        metric_name="OTIF Rate",
        value=Decimal("94.5"),
        unit="%",
        kpi_key="otif_pct",
        period_start=period[0],
        period_end=period[1],
        filters={"customer": customer},
    )
    return turn_ctx, EvidenceStore(records=(rec,)), catalog


def _verify_grounding(customer, period, *, expected_customer="c1", expected_period=_JAN, tool="kpi_value"):
    turn_ctx, store, catalog = _grounding_setup(customer=customer, period=period, tool=tool)
    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    return FinalVerifier().verify(
        FinalVerificationRequest(
            statements=(stmt,),
            raw_text="OTIF Rate was 94.5%.",
            final_text="OTIF Rate was 94.5%.",
            evidence_store=store,
            token_catalog=catalog,
            turn_context=turn_ctx,
            expected_customer_id=expected_customer,
            expected_period_start=expected_period[0],
            expected_period_end=expected_period[1],
        )
    )


def test_verifier_rejects_evidence_for_a_different_customer():
    res = _verify_grounding("c2", _JAN)
    assert res.is_valid is False
    assert "ENTITY_MISMATCH" in res.reason_codes
    assert len(res.rejected_statements) == 1
    assert res.safe_rendered_text == CANNOT_CONFIRM_FALLBACK


def test_verifier_rejects_matching_customer_with_different_period():
    res = _verify_grounding("c1", _FEB)
    assert res.is_valid is False
    assert res.reason_codes == ("PERIOD_MISMATCH",)
    assert len(res.rejected_statements) == 1


def test_verifier_accepts_matching_customer_and_period():
    res = _verify_grounding("c1", _JAN)
    assert res.is_valid is True
    assert res.reason_codes == ()
    assert len(res.verified_statements) == 1


def test_verifier_accepts_customer_token_form_of_expected_entity():
    """Expected entity given as the opaque token is compared in the resolved-id form."""
    res = _verify_grounding("c1", _JAN, expected_customer="CUST_1")
    assert res.is_valid is True
    assert _verify_grounding("c2", _JAN, expected_customer="CUST_1").reason_codes == ("ENTITY_MISMATCH",)


def test_verifier_exempts_compare_periods_evidence_from_period_equality():
    res = _verify_grounding("c1", _FEB, tool="compare_periods")
    assert res.is_valid is True


def test_verifier_leak_feedback_never_contains_real_entity_name():
    turn_ctx, store, catalog = _grounding_setup(customer="c1", period=_JAN)
    stmt = AnswerStatement(statement_code=StatementCode.KPI_VALUE, evidence_ids=("E1",))
    res = FinalVerifier().verify(
        FinalVerificationRequest(
            statements=(stmt,),
            raw_text="OTIF Rate was 94.5% for Apex Global.",
            final_text="OTIF Rate was 94.5% for Apex Global.",
            evidence_store=store,
            token_catalog=catalog,
            turn_context=turn_ctx,
        )
    )
    assert "ENTITY_LEAK_DETECTED" in res.reason_codes
    assert res.feedback_for_model
    assert "Apex Global" not in res.feedback_for_model
    assert "apex" not in res.feedback_for_model.lower()


def test_verifier_entity_mismatch_feedback_has_no_name_or_resolved_id():
    res = _verify_grounding("c2", _JAN)
    feedback = res.feedback_for_model or ""
    assert "ENTITY_MISMATCH" in feedback
    assert "E1" in feedback
    for forbidden in ("Apex Global", "Beta Holdings", "c1", "c2"):
        assert forbidden not in feedback


# --- AGENT-FIX-P1B follow-up P1-01: evidence-sourced dates are not ungrounded numbers ---

def _render_verify(rec, code, **req_kwargs):
    store = EvidenceStore(records=(rec,))
    stmt = AnswerStatement(statement_code=code, evidence_ids=(rec.evidence_id,))
    text = render_statement(stmt, store)
    return FinalVerifier().verify(
        FinalVerificationRequest(
            statements=(stmt,),
            raw_text=text,
            final_text=text,
            evidence_store=store,
            token_catalog=TokenCatalog(),
            turn_context=TurnContext(turn_id="turn-verifier-test"),
            **req_kwargs,
        )
    )


def _plain_record(**kw):
    base = dict(
        evidence_id="E1", turn_id="turn-verifier-test", source_step=0, source_tool="kpi_breakdown",
        metric_name="OTIF Rate", value=Decimal("90.0"), unit="%", kpi_key="otif_pct",
    )
    base.update(kw)
    return TurnEvidenceRecord(**base)


def test_verifier_accepts_month_dimension_value_date_in_breakdown_item():
    rec = _plain_record(dimension="month", dimension_value="2026-02-01")
    res = _render_verify(rec, StatementCode.KPI_BREAKDOWN_ITEM)
    assert "2026-02-01" in res.safe_rendered_text
    assert res.is_valid is True, res.reason_codes


def test_verifier_accepts_date_range_from_nested_details_in_carrier_rank():
    rec = _plain_record(
        source_tool="recommend_carrier",
        evidence_kind="CARRIER_RANKING",
        details={"rank": 1, "priority": "cost", "metric_value": "90.0", "date_range": "2026-01-05 to 2026-02-10"},
    )
    res = _render_verify(rec, StatementCode.CARRIER_RANK_ITEM)
    assert res.is_valid is True, res.reason_codes


def test_verifier_accepts_date_inside_nested_details_list():
    rec = _plain_record(
        source_tool="recommend_carrier",
        details={"rank": 1, "priority": "cost", "metric_value": "90.0",
                 "date_range": "2026-03-07 to 2026-04-09", "rows": [{"window": {"d": "2026-03-07"}}]},
    )
    assert _render_verify(rec, StatementCode.CARRIER_RANK_ITEM).is_valid is True


def test_verifier_still_flags_fabricated_date_not_in_evidence():
    rec = _plain_record(dimension="month", dimension_value="2026-02-01")
    store = EvidenceStore(records=(rec,))
    stmt = AnswerStatement(statement_code=StatementCode.KPI_BREAKDOWN_ITEM, evidence_ids=("E1",))
    text = "For month 2026-03-15, OTIF Rate was 90.0%."
    res = FinalVerifier().verify(
        FinalVerificationRequest(
            statements=(stmt,), raw_text=text, final_text=text, evidence_store=store,
            token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id="turn-verifier-test"),
        )
    )
    assert res.is_valid is False
    assert "NUMERIC_MISMATCH" in res.reason_codes


# --- AGENT-FIX-P1B follow-up P1-02: unscoped evidence cannot answer a customer question ---

def test_verifier_rejects_unscoped_evidence_when_customer_expected():
    rec = _plain_record(source_tool="kpi_value", filters={})
    res = _render_verify(rec, StatementCode.KPI_VALUE, expected_customer_id="c1")
    assert res.is_valid is False
    assert "ENTITY_MISMATCH" in res.reason_codes
    assert len(res.rejected_statements) == 1
    assert "c1" not in (res.feedback_for_model or "")


def test_verifier_accepts_unscoped_evidence_when_no_customer_expected():
    rec = _plain_record(source_tool="kpi_value", filters={})
    assert _render_verify(rec, StatementCode.KPI_VALUE).is_valid is True


def test_verifier_accepts_customer_scoped_evidence_for_expected_customer():
    rec = _plain_record(source_tool="kpi_value", filters={"customer": "c1"})
    assert _render_verify(rec, StatementCode.KPI_VALUE, expected_customer_id="c1").is_valid is True


# --- AGENT-FIX-P1B P1-03: residual scope failure on a non-scopable tool reads as "not available" ---

def test_verifier_non_scopable_tool_for_customer_question_says_information_not_available():
    rec = _plain_record(source_tool="supply_chain_summary", filters={})
    res = _render_verify(rec, StatementCode.KPI_VALUE, expected_customer_id="c1")
    assert res.is_valid is False
    assert res.reason_codes == ("ENTITY_MISMATCH",)
    assert res.safe_rendered_text == "Information not available in data for the requested entity."


def test_verifier_scopable_tool_entity_mismatch_still_uses_cannot_confirm_fallback():
    rec = _plain_record(source_tool="kpi_value", filters={})
    res = _render_verify(rec, StatementCode.KPI_VALUE, expected_customer_id="c1")
    assert res.safe_rendered_text == CANNOT_CONFIRM_FALLBACK


def test_verifier_normalizes_token_dimension_value_of_customer_rows():
    catalog = TokenCatalog()
    catalog.register_customer("c1", "Apex Global")
    rec = _plain_record(source_tool="customer_delay_ranking", dimension="customer", dimension_value="CUST_1")
    stmt = AnswerStatement(statement_code=StatementCode.KPI_BREAKDOWN_ITEM, evidence_ids=("E1",))
    store = EvidenceStore(records=(rec,))
    text = render_statement(stmt, store)
    res = FinalVerifier().verify(
        FinalVerificationRequest(
            statements=(stmt,), raw_text=text, final_text=text, evidence_store=store, token_catalog=catalog,
            turn_context=TurnContext(turn_id="turn-verifier-test"), expected_customer_id="c1",
        )
    )
    assert res.is_valid is True, res.reason_codes
