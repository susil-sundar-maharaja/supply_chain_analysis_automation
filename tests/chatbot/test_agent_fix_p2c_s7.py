"""AGENT-FIX-P2C S7: question-part coverage in FinalVerifier (PRD 16.5 item 7)."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from supply_chain_analytics.chatbot.answer_templates import StatementCode, render_statement
from supply_chain_analytics.chatbot.evidence import EvidenceStore
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import ChatbotHarness, HarnessRequest
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.chatbot.audit import InMemoryAuditSink
from supply_chain_analytics.chatbot.verifier import (
    CANNOT_CONFIRM_FALLBACK,
    PARTIAL_DATA_LIMITATION,
)
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_agent_fix_p2b import _rec, _stmt, _verify
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

KPI = StatementCode.KPI_VALUE
CODE = "QUESTION_PART_NOT_COVERED"


def _two_steps(**second):
    first = _rec("E1", source_step=0)
    other = _rec("E2", source_step=1, metric_name="Freight", value=Decimal("12.5"), unit="currency/kg",
                 kpi_key="freight_cost_per_kg", **second)
    return first, other


def test_v1_uncovered_second_step_is_rejected_with_partial_answer():
    first, second = _two_steps()
    res = _verify((first, second), (_stmt(KPI, "E1"),), text="OTIF Rate was 94.50%.")
    assert res.is_valid is False
    assert res.reason_codes == (CODE,)
    assert res.verified_statements == (_stmt(KPI, "E1"),)
    assert res.safe_rendered_text == (
        render_statement(_stmt(KPI, "E1"), EvidenceStore(records=(first, second))) + "\n" + PARTIAL_DATA_LIMITATION)
    assert "E2" in res.feedback_for_model
    for leak in ("Freight", "freight_cost_per_kg", "12.5"):
        assert leak not in res.feedback_for_model


def test_v2_both_steps_cited_is_valid():
    first, second = _two_steps()
    assert _verify((first, second), (_stmt(KPI, "E1"), _stmt(KPI, "E2"))).is_valid is True


def test_v3_no_data_next_to_fact_does_not_cover_an_answerable_step():
    first, second = _two_steps()
    res = _verify((first, second), (_stmt(KPI, "E1"), _stmt(StatementCode.NO_DATA)))
    assert res.is_valid is False and CODE in res.reason_codes


def test_v4_step_without_value_is_not_required():
    first, second = _two_steps()
    second = _rec("E2", source_step=1, value=None, metric_name="Freight")
    assert _verify((first, second), (_stmt(KPI, "E1"),)).is_valid is True


def test_v5_step_with_zero_eligible_rows_is_not_required():
    first = _rec("E1", source_step=0)
    second = _rec("E2", source_step=1, details={"eligible_rows": 0})
    assert _verify((first, second), (_stmt(KPI, "E1"),)).is_valid is True


def test_v6_lookup_and_freshness_steps_are_exempt():
    first = _rec("E1", source_step=0)
    lookup = _rec("E2", source_step=1, source_tool="entity_lookup")
    fresh = _rec("E3", source_step=2, source_tool="data_freshness")
    assert _verify((first, lookup, fresh), (_stmt(KPI, "E1"),)).is_valid is True


def test_v7_step_scoped_to_another_customer_is_not_required():
    catalog = TokenCatalog()
    catalog.register_customer("c1", "Apex Global")
    catalog.register_customer("c2", "Beta Holdings")
    first = _rec("E1", source_step=0, filters={"customer": "c1"})
    other = _rec("E2", source_step=1, filters={"customer": "c2"}, metric_name="Freight", value=Decimal("3"))
    res = _verify((first, other), (_stmt(KPI, "E1"),), catalog=catalog, expected_customer_id="c1")
    assert res.is_valid is True, res.reason_codes


def test_v8_identical_duplicate_steps_are_covered_by_either_copy():
    first = _rec("E1", source_step=0)
    twin = _rec("E2", source_step=1)
    assert _verify((first, twin), (_stmt(KPI, "E1"),)).is_valid is True


def test_v9_one_row_of_a_multi_row_step_covers_it():
    first = _rec("E1", source_step=0)
    rows = [_rec(f"E{i}", source_step=1, source_tool="kpi_breakdown", dimension="carrier",
                 dimension_value=f"row{i}", value=Decimal(i)) for i in (2, 3, 4)]
    assert _verify((first, *rows), (_stmt(KPI, "E1"), _stmt(StatementCode.KPI_BREAKDOWN_ITEM, "E3"))).is_valid is True
    missing = _verify((first, *rows), (_stmt(KPI, "E1"),))
    assert CODE in missing.reason_codes


@pytest.mark.parametrize("code", [StatementCode.DATA_LIMITATION, StatementCode.TRUNCATED_EVIDENCE])
def test_v10_notice_only_answer_falls_back_to_cannot_confirm(code):
    first, second = _two_steps()
    res = _verify((first, second), (_stmt(code, "E1"),))
    assert CODE in res.reason_codes
    assert res.safe_rendered_text == CANNOT_CONFIRM_FALLBACK


def test_v11_a_notice_citing_an_answerable_step_does_not_cover_it():
    first, second = _two_steps()
    res = _verify((first, second), (_stmt(KPI, "E1"), _stmt(StatementCode.DATA_LIMITATION, "E2")))
    assert res.is_valid is False and CODE in res.reason_codes


def test_v12_coverage_is_not_reported_when_a_statement_was_rejected():
    first, second = _two_steps()
    bad = _rec("E3", source_step=0, source_tool="diagnose_kpi", metric_name="Finding", value=None, unit="",
               evidence_kind="FINDING", details={"summary": "see /etc/passwd now"})
    res = _verify((first, second, bad), (_stmt(KPI, "E1"), _stmt(StatementCode.DIAGNOSTIC_FACT, "E3")))
    assert res.rejected_statements and CODE not in res.reason_codes


def test_v13_lone_no_data_keeps_its_own_code_only():
    res = _verify((_rec("E1", source_step=0),), (_stmt(StatementCode.NO_DATA),))
    assert res.reason_codes == ("NO_DATA_WITH_EVIDENCE",)


def test_v14_feedback_lists_at_most_five_evidence_ids():
    first = _rec("E1", source_step=0)
    rows = [_rec(f"E{i}", source_step=1, source_tool="kpi_breakdown", dimension="carrier",
                 dimension_value=f"r{i}", value=Decimal(i)) for i in range(2, 9)]
    res = _verify((first, *rows), (_stmt(KPI, "E1"),))
    listed = [t for t in res.feedback_for_model.replace(",", " ").replace(".", " ").split()
              if t.startswith("E") and t[1:].isdigit()]
    assert 1 <= len(listed) <= 5
    assert "Evil" not in res.feedback_for_model


def test_v15_record_of_another_turn_is_not_required():
    first = _rec("E1", source_step=0)
    foreign = _rec("E2", source_step=1, turn_id="another-turn")
    assert _verify((first, foreign), (_stmt(KPI, "E1"),)).is_valid is True


# ---- harness -----------------------------------------------------------------------------------
_PLAN = {
    "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
    "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}},
             {"tool": "kpi_value", "args": {"kpi_key": "freight_cost_per_kg"}}],
    "clarification": None,
}
_ONLY_E1 = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]}
_BOTH = {"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]},
                        {"statement_code": "KPI_VALUE", "evidence_ids": ["E2"]}]}


def _harness(permanent_db, answers):
    store, _ = permanent_db
    gateway = FakeLLMGateway()
    gateway.queue_response(_PLAN)
    for answer in answers:
        gateway.queue_response(answer)
    sink = InMemoryAuditSink()
    harness = ChatbotHarness(store=store, settings=Settings(chatbot_live_groq_enabled=False),
                             gateway=gateway, audit_sink=sink)
    return harness, gateway, sink


def _run(harness, turn_id):
    return harness.run_turn(HarnessRequest(
        user_question="What are OTIF and freight cost per kg?", turn_id=turn_id, session_context=SessionContext()))


def test_h1_skipped_part_is_retried_then_succeeds(permanent_db):
    harness, _, _ = _harness(permanent_db, [_ONLY_E1, _BOTH])
    resp = _run(harness, "s7-h1")
    assert resp.is_success is True and resp.answer_retries_used == 1 and resp.llm_call_count == 3


def test_h2_persistent_skip_returns_partial_answer_and_audits_the_code(permanent_db):
    harness, _, sink = _harness(permanent_db, [_ONLY_E1] * 3)
    resp = _run(harness, "s7-h2")
    assert resp.is_fallback is True and resp.is_success is False
    assert resp.rendered_text.endswith(PARTIAL_DATA_LIMITATION)
    assert resp.answer_retries_used == 2 and resp.llm_call_count == 4
    record = sink.get_records()[0]
    assert record.status == "FAILED" and CODE in record.verifier_reason_codes


def test_h3_retry_feedback_is_code_only(permanent_db):
    harness, gateway, _ = _harness(permanent_db, [_ONLY_E1, _BOTH])
    _run(harness, "s7-h3")
    prompts = [req.messages for req, _ in gateway.history if req.role == "answer"]
    text = json.dumps(prompts[1])
    start = text.find("<feedback_from_validator>")
    assert start >= 0 and CODE in text[start:]


# ---- advisor P2-02: step signature must include the filters --------------------------------------
def _carrier_steps_store(second_carrier="car-2"):
    from supply_chain_analytics.chatbot.contracts import AnalyticsEvidenceItem, SupportingEvidence
    from supply_chain_analytics.chatbot.evidence import EvidenceBuilder
    from supply_chain_analytics.chatbot.executor import PlanExecutionResult, ToolExecutionResult
    from supply_chain_analytics.chatbot.gateway import TurnContext

    def step(carrier):
        item = AnalyticsEvidenceItem(
            metric_name="Freight", calculated_value=Decimal("12.5"), unit="currency/kg",
            date_basis="promised_delivery_date", supporting_evidence=SupportingEvidence(eligible_rows=5, excluded_rows=0))
        return ToolExecutionResult(tool="kpi_value", args={"kpi_key": "freight_cost_per_kg", "carrier": carrier},
                                   status="SUCCESS", items=(item,))

    result = PlanExecutionResult(is_success=True, step_results=(step("car-1"), step(second_carrier)))
    return EvidenceBuilder(settings=Settings(_env_file=None)).build(result, TurnContext(turn_id="turn-p2b"))


def _verify_store(store, *ids):
    from supply_chain_analytics.chatbot.verifier import FinalVerificationRequest, FinalVerifier
    stmts = tuple(_stmt(KPI, i) for i in ids)
    from supply_chain_analytics.chatbot.answer_templates import render_answer
    text = render_answer(stmts, store, store.limitations)
    return FinalVerifier().verify(FinalVerificationRequest(
        statements=stmts, raw_text=text, final_text=text, evidence_store=store, token_catalog=TokenCatalog(),
        turn_context=__import__("supply_chain_analytics.chatbot.gateway", fromlist=["TurnContext"]).TurnContext(
            turn_id="turn-p2b")))


def test_two_carriers_with_identical_values_need_one_citation_each():
    store = _carrier_steps_store()
    assert store.evidence_ids == ("E1", "E2")
    res = _verify_store(store, "E1")
    assert res.is_valid is False and CODE in res.reason_codes
    assert _verify_store(store, "E1", "E2").is_valid is True


def test_exact_duplicate_steps_still_share_one_citation():
    store = _carrier_steps_store(second_carrier="car-1")
    assert _verify_store(store, "E1").is_valid is True
