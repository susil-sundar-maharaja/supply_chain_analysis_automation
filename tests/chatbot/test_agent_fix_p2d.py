"""AGENT-FIX-P2D regression tests (verifier signature, compare_periods, trend periods, action claims, arg schema...)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from supply_chain_analytics.chatbot.answer_templates import StatementCode
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.executor import PlanExecutionInput, PlanExecutor
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.intent import IntentKind
from supply_chain_analytics.chatbot.planner import PlanStep, PlannerInterpretation, PlannerPlan
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.chatbot.evidence import (
    CandidateClaim, EvidenceStore, EvidenceValidationInput, EvidenceValidator)
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.audit import InMemoryAuditSink
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import ChatbotHarness, resolve_expected_period
import ast

from tests.chatbot.test_agent_fix_p2c import CHATBOT_DIR, _imported_names, _used_names
from tests.chatbot.test_agent_fix_p2b import _TURN, _rec, _stmt, _verify
from tests.chatbot.test_harness import (  # noqa: F401
    _customer_request, _scope_harness, _trend_plan, test_env)
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

KPI = StatementCode.KPI_VALUE


# ---- S2 (P3-16): None-valued filters do not make identical steps distinct --------------------------------
def test_s2_none_valued_filter_does_not_split_identical_duplicate_steps():
    first = _rec("E1", source_step=0, filters={})
    twin = _rec("E2", source_step=1, filters={"customer": None})
    res = _verify((first, twin), (_stmt(KPI, "E1"),))
    assert res.is_valid is True, res.reason_codes


def _run_step(store, tool, args):
    executor = PlanExecutor(engine=ReadOnlyAnalyticsEngine(store), settings=Settings(_env_file=None))
    plan = PlannerPlan(PlannerInterpretation(IntentKind.UNSUPPORTED, {}), (PlanStep(tool, args),))
    return executor.execute_plan(
        PlanExecutionInput(plan=plan, catalog=TokenCatalog(), turn_context=TurnContext(turn_id="p2d")))


# ---- S3 (h): compare_periods evaluates the current AND the baseline window --------------------------------
_CMP = {"kpi_key": "otif_pct", "current_start": "2026-01-01", "current_end": "2026-01-31",
        "baseline_start": "2025-12-01", "baseline_end": "2025-12-31"}


def test_s3_compare_periods_returns_records_for_current_and_baseline_windows(permanent_db):
    store, _ = permanent_db
    res = _run_step(store, "compare_periods", dict(_CMP))
    assert res.is_success, res.error_code
    periods = [(i.period_start, i.period_end) for i in res.step_results[0].items]
    assert periods == [(date(2026, 1, 1), date(2026, 1, 31)), (date(2025, 12, 1), date(2025, 12, 31))]


@pytest.mark.parametrize("missing", ["current_start", "current_end", "baseline_start", "baseline_end"])
def test_s3_compare_periods_without_a_complete_window_pair_is_an_invalid_argument(permanent_db, missing):
    store, _ = permanent_db
    args = {k: v for k, v in _CMP.items() if k != missing}
    res = _run_step(store, "compare_periods", args)
    assert (res.is_success, res.fault_type, res.error_code) == (False, "LLM_FAULT", "INVALID_ARGUMENT")


def test_s3_compare_periods_with_an_unparseable_date_is_an_invalid_argument(permanent_db):
    store, _ = permanent_db
    res = _run_step(store, "compare_periods", {**_CMP, "baseline_start": "not-a-date"})
    assert (res.fault_type, res.error_code) == ("LLM_FAULT", "INVALID_ARGUMENT")
    assert "not-a-date" not in (res.feedback_for_model or "")


def _validate(records, claim, *, period=(date(2026, 1, 1), date(2026, 3, 31))):
    return EvidenceValidator().validate(EvidenceValidationInput(
        claims=[claim], evidence_store=EvidenceStore(records=tuple(records)), turn_context=TurnContext(turn_id=_TURN),
        expected_period_start=period[0], expected_period_end=period[1]))


# ---- S4: trend buckets inside the requested period are valid evidence -------------------------------------
@pytest.mark.parametrize("tool", ["kpi_trend", "all_kpi_trends"])
def test_s4_trend_bucket_inside_requested_period_is_accepted(tool):
    bucket = _rec("E1", source_tool=tool, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28))
    assert _validate((bucket,), CandidateClaim(claim_id="C1", evidence_ids=("E1",))).is_valid is True


@pytest.mark.parametrize("tool", ["kpi_trend", "all_kpi_trends"])
def test_s4_trend_bucket_outside_requested_period_is_still_rejected(tool):
    bucket = _rec("E1", source_tool=tool, period_start=date(2025, 12, 1), period_end=date(2025, 12, 31))
    res = _validate((bucket,), CandidateClaim(claim_id="C1", evidence_ids=("E1",)))
    assert res.error_codes == ("PERIOD_MISMATCH",)


def test_s4_non_trend_tool_with_a_sub_period_is_still_rejected():
    rec = _rec("E1", source_tool="kpi_breakdown", period_start=date(2026, 2, 1), period_end=date(2026, 2, 28))
    assert _validate((rec,), CandidateClaim(claim_id="C1", evidence_ids=("E1",))).error_codes == ("PERIOD_MISMATCH",)


# ---- S5 (e): an ACTION claim needs at least one catalog recommendation among its cited records ------------
def _action_rec(eid):
    return _rec(eid, source_tool="diagnose_kpi", evidence_kind="RECOMMENDATION", details={"action_id": "A1"})


def test_s5_action_claim_citing_recommendation_plus_finding_is_accepted():
    finding = _rec("E2", source_tool="diagnose_kpi", evidence_kind="FINDING")
    claim = CandidateClaim(claim_id="C1", evidence_ids=("E1", "E2"), claim_type="ACTION")
    assert _validate((_action_rec("E1"), finding), claim, period=(None, None)).is_valid is True


def test_s5_action_claim_citing_only_findings_is_unauthorized():
    finding = _rec("E2", source_tool="diagnose_kpi", evidence_kind="FINDING")
    claim = CandidateClaim(claim_id="C1", evidence_ids=("E2",), claim_type="ACTION")
    res = _validate((finding,), claim, period=(None, None))
    assert res.error_codes == ("UNAUTHORIZED_ACTION",)


def test_s5_other_cited_records_still_get_their_checks_with_an_action_claim():
    other_turn = _rec("E2", source_tool="diagnose_kpi", turn_id="another-turn")
    claim = CandidateClaim(claim_id="C1", evidence_ids=("E1", "E2"), claim_type="ACTION")
    res = _validate((_action_rec("E1"), other_turn), claim, period=(None, None))
    assert res.error_codes == ("CROSS_TURN_EVIDENCE_LEAK",)


# ---- S6 (a): arguments outside the tool's declared schema are rejected -----------------------------------
def test_s6_unknown_argument_key_is_rejected_without_echoing_it(permanent_db):
    store, _ = permanent_db
    res = _run_step(store, "kpi_value", {"kpi_key": "otif_pct", "evil_filter_xyz": "secret-value-123"})
    assert (res.is_success, res.fault_type, res.error_code) == (False, "LLM_FAULT", "INVALID_ARGUMENT")
    for text in (res.error_message, res.feedback_for_model):
        assert "kpi_value" in text
        assert "evil_filter_xyz" not in text and "secret-value-123" not in text


def test_s6_tool_without_declared_arguments_rejects_any_argument(permanent_db):
    store, _ = permanent_db
    res = _run_step(store, "data_freshness", {"customer": "C1"})
    assert (res.fault_type, res.error_code) == ("LLM_FAULT", "INVALID_ARGUMENT")


def test_s6_none_valued_declared_arguments_still_execute(permanent_db):
    store, _ = permanent_db
    res = _run_step(store, "kpi_value", {"kpi_key": "otif_pct", "customer": None, "start_date": None})
    assert res.is_success is True


# ---- S8 (d): an explicit "all customers" question must not inherit the session customer ------------------
def _all_customers_request(turn_id, question="What is the OTIF trend across all customers?"):
    request = _customer_request(turn_id, question=question)
    # The UI keeps the active customer of turn 1 in the session; turn 2 starts with it set.
    request.session_context.customer_id = "CUST_1"
    return request


def test_s8_all_customers_question_is_not_scoped_to_the_session_customer(test_env):
    inherited = _trend_plan(args={"kpi_key": "otif_pct", "interval": "month", "customer": "CUST_1"}, customer="CUST_1")
    harness, seen = _scope_harness(test_env, inherited)
    resp = harness.run_turn(_all_customers_request("turn-p2d-s8a"))
    assert seen["args"] == [{"kpi_key": "otif_pct", "interval": "month"}]
    assert resp.is_success is True, resp.rendered_text


def test_s8_all_customers_question_without_inherited_customer_stays_portfolio_wide(test_env):
    portfolio = _trend_plan(customer=None)
    harness, seen = _scope_harness(test_env, portfolio)
    resp = harness.run_turn(_all_customers_request("turn-p2d-s8b"))
    assert seen["args"] == [{"kpi_key": "otif_pct", "interval": "month"}]
    assert resp.is_success is True, resp.rendered_text


def test_s8_follow_up_without_all_customers_wording_still_inherits_the_session_customer(test_env):
    inherited = _trend_plan(customer="CUST_1")
    harness, seen = _scope_harness(test_env, inherited)
    harness.run_turn(_all_customers_request("turn-p2d-s8c", question="And what is the OTIF trend now?"))
    assert seen["args"] == [{"kpi_key": "otif_pct", "interval": "month", "customer": "CUST_1"}]


# ---- S8 (c): two named customers are not supported and stay fail-closed -----------------------------------
def test_s8_question_naming_two_customers_is_never_answered_for_only_one_of_them(test_env):
    one_of_two = _trend_plan(customer="CUST_1")
    harness, seen = _scope_harness(test_env, one_of_two, answers=3)
    resp = harness.run_turn(_customer_request(
        "turn-p2d-s8d", question="Compare the OTIF trend for Alpha Corp and Beta Corp."))
    assert resp.is_success is False
    assert "not supported" in resp.rendered_text and "one customer at a time" in resp.rendered_text
    assert "args" not in seen  # nothing was executed


# ---- S9 (f): relative-only periods are anchored to the latest shipment date in the data -------------------
def test_s9_last_month_resolves_against_the_data_anchor_not_the_wall_clock():
    assert resolve_expected_period({"relative": "last_month"}, date(2026, 3, 15)) == (
        date(2026, 2, 1), date(2026, 2, 28))


def test_s9_explicit_dates_win_over_the_anchor():
    info = {"relative": "last_month", "start_date": "2026-01-01", "end_date": "2026-01-31"}
    assert resolve_expected_period(info, date(2026, 3, 15)) == (date(2026, 1, 1), date(2026, 1, 31))


@pytest.mark.parametrize("info,anchor", [
    ({"relative": "last_month"}, None),       # no anchor available: today's behaviour (no expected dates)
    ({"relative": "not_a_period"}, date(2026, 3, 15)),
    ({}, date(2026, 3, 15)),
    (None, date(2026, 3, 15)),
])
def test_s9_without_anchor_or_valid_relative_no_expected_dates(info, anchor):
    assert resolve_expected_period(info, anchor) == (None, None)


def _relative_period_turn(test_env, anchor, step_start, step_end, turn_id):
    store, settings, audit_sink = test_env
    plan = {
        "interpretation": {"intent": "kpi_value", "missing_required": [],
                           "entities": {"kpi_key": "otif_pct", "period": {"relative": "last_month"}}},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct", "start_date": step_start, "end_date": step_end}}],
        "clarification": None,
    }
    gateway = FakeLLMGateway()
    gateway.queue_response(plan)
    for _ in range(3):
        gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]})
    harness = ChatbotHarness(store=store, settings=settings, gateway=gateway, audit_sink=audit_sink,
                             data_anchor_provider=lambda: anchor)
    resp = harness.run_turn(_customer_request(turn_id, question="What was the OTIF rate last month?"))
    return resp, audit_sink.get_records()[0]


def test_s9_evidence_outside_the_anchored_last_month_is_rejected(test_env):
    # anchor 2026-03-15 -> last month is February; the plan queried January.
    resp, record = _relative_period_turn(test_env, date(2026, 3, 15), "2026-01-01", "2026-01-31", "turn-p2d-s9a")
    assert resp.is_success is False
    assert "PERIOD_MISMATCH" in record.verifier_reason_codes


def test_s9_evidence_for_the_anchored_last_month_is_accepted(test_env):
    # anchor 2026-02-10 -> last month is January, which is what the plan queried.
    resp, record = _relative_period_turn(test_env, date(2026, 2, 10), "2026-01-01", "2026-01-31", "turn-p2d-s9b")
    assert "PERIOD_MISMATCH" not in record.verifier_reason_codes
    assert resp.is_success is True, resp.rendered_text


# ---- S11: P3-06 notices, P3-09 catalog descriptions, P3-12 unused imports ---------------------------------
@pytest.mark.parametrize("code", [StatementCode.CARRIER_STALE_WARNING, StatementCode.CARRIER_EXCLUDED_NOTICE])
def test_s11_carrier_notices_alone_do_not_cover_an_answerable_carrier_step(code):
    first = _rec("E1", source_step=0)
    carrier = _rec("E2", source_step=1, source_tool="carrier_metrics", metric_name="Carrier cost",
                   value=Decimal("4.2"), unit="currency/kg", kpi_key=None)
    res = _verify((first, carrier), (_stmt(KPI, "E1"), _stmt(code, "E2")))
    assert "QUESTION_PART_NOT_COVERED" in res.reason_codes


def test_s11_catalog_descriptions_follow_the_configured_stale_window():
    from supply_chain_analytics.chatbot.answer_templates import build_statement_catalog

    catalog = build_statement_catalog(Settings(_env_file=None, chatbot_carrier_stale_months=3))
    stale = catalog[StatementCode.CARRIER_STALE_WARNING].description
    assert "3 months" in stale and "6 months" not in stale
    assert "10 shipments" not in catalog[StatementCode.CARRIER_RANK_ITEM].description


@pytest.mark.parametrize("module", ["audit", "planner"])
def test_s11_module_has_no_unused_top_level_imports(module):
    tree = ast.parse((CHATBOT_DIR / f"{module}.py").read_text(encoding="utf-8"))
    assert sorted(set(_imported_names(tree)) - _used_names(tree)) == []
