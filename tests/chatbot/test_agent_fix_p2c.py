"""AGENT-FIX-P2C regression tests (import hygiene, tokenization, templates, planner limits)."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

CHATBOT_DIR = Path(__file__).resolve().parents[2] / "src" / "supply_chain_analytics" / "chatbot"


def _imported_names(tree: ast.Module) -> dict[str, int]:
    names: dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                continue
            for alias in node.names:
                names[(alias.asname or alias.name).split(".")[0]] = node.lineno
    return names


def _used_names(tree: ast.Module) -> set[str]:
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # Names inside string annotations count as used.
            try:
                used.update(n.id for n in ast.walk(ast.parse(node.value, mode="eval")) if isinstance(n, ast.Name))
            except SyntaxError:
                pass
    return used


@pytest.mark.parametrize("module", ["harness", "gateway", "verifier"])
def test_module_has_no_unused_top_level_imports(module: str) -> None:
    tree = ast.parse((CHATBOT_DIR / f"{module}.py").read_text(encoding="utf-8"))
    unused = sorted(set(_imported_names(tree)) - _used_names(tree))
    assert unused == []


@pytest.mark.parametrize("module", ["harness", "gateway", "verifier"])
def test_module_imports_precede_executable_code(module: str) -> None:
    tree = ast.parse((CHATBOT_DIR / f"{module}.py").read_text(encoding="utf-8"))
    seen_code = False
    late_imports: list[int] = []
    for index, node in enumerate(tree.body):
        is_docstring = index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if seen_code:
                late_imports.append(node.lineno)
        elif not is_docstring:
            seen_code = True
    assert late_imports == []


# =====================================================================================================
# S4: tokenization false positives (P2-01, P3-03)
# =====================================================================================================
from supply_chain_analytics.chatbot import tokenization as tok
from supply_chain_analytics.chatbot.planner import PlanOutcome
from tests.chatbot.test_agent_fix_p2b import _clar_plan, _run_planner


@pytest.mark.parametrize("text", [
    "Please select a customer from the list.",
    "Select a carrier from the options below.",
    "Which period would you like to select from the calendar?",
    "Select name from the list of customers.",
    "Q3.log volumes rose",
    "support.key accounts grew",
    "Ratio A:/B was stable",
])
def test_normal_english_is_not_flagged_as_forbidden_content(text):
    assert tok.scan_forbidden_content(text) == ()


@pytest.mark.parametrize("text,category", [
    ("SELECT * FROM t", "SQL"),
    ("select id, name from shipments", "SQL"),
    ("SELECT COUNT(*) AS n FROM shipments", "SQL"),
    ("select coalesce(sum(x), 0) from t", "SQL"),
    ("SELECT DISTINCT carrier_id FROM \"shipments\" WHERE x = 1", "SQL"),
    ("select a.id, b.name from a join b on a.id = b.id", "SQL"),
    ("C:/Users/x/y", "PATH"),
    ("D:\\data\\file", "PATH"),
    ("see app.sqlite3", "PATH"),
])
def test_real_sql_and_paths_are_still_flagged(text, category):
    assert category in tok.scan_forbidden_content(text)


def test_planner_accepts_normal_english_clarification_without_retry():
    plan, gateway = _run_planner([_clar_plan("Please select a customer from the list.")])
    assert plan.outcome is PlanOutcome.CLARIFICATION
    assert plan.attempts_used == 1
    assert plan.clarification == "Please select a customer from the list."


# =====================================================================================================
# S6: clarification limits (length and one question)
# =====================================================================================================
from supply_chain_analytics.chatbot.planner import PlanValidator
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_planner import _setup_catalog
from tests.chatbot.test_agent_fix_p2b import _Q


def _validate_clar(text, **settings):
    validator = PlanValidator(settings=Settings(_env_file=None, **settings))
    return validator.validate(_clar_plan(text), _Q, _setup_catalog())


def test_validator_rejects_clarification_longer_than_max_question_length():
    result = _validate_clar("Which period? " + "x" * 60, chatbot_max_question_length=50)
    assert result.is_valid is False and result.error_code == "CLARIFICATION_TOO_LONG"
    assert "xxxx" not in (result.feedback_for_model or "") and "xxxx" not in (result.error_message or "")


def test_validator_accepts_clarification_at_exact_max_length():
    text = ("Which period do you mean?" + " " * 25)[:50]
    assert len(text) == 50
    assert _validate_clar(text, chatbot_max_question_length=50).is_valid is True


@pytest.mark.parametrize("text", [
    "Which period? And which customer?",
    "Which period do you mean?? Really?",
])
def test_validator_rejects_clarification_with_more_than_one_question(text):
    result = _validate_clar(text)
    assert result.is_valid is False and result.error_code == "CLARIFICATION_MULTI_QUESTION"
    assert "customer" not in (result.feedback_for_model or "")


def test_planner_uses_plan_retry_budget_for_over_long_clarification():
    long_text = "Which period do you mean? " + "x" * 600
    plan, gateway = _run_planner([_clar_plan(long_text), _clar_plan("Which period do you mean?")])
    assert plan.outcome is PlanOutcome.CLARIFICATION
    assert plan.attempts_used == 2
    assert "CLARIFICATION_TOO_LONG" in gateway.history[1][0].messages[-1]["content"]
    assert "xxxx" not in gateway.history[1][0].messages[-1]["content"]


def test_planner_exhausts_retries_on_persistent_multi_question_clarification():
    plan, _ = _run_planner([_clar_plan("Which period? Which customer?")] * 3)
    assert plan.outcome is PlanOutcome.RETRY_EXHAUSTED
    assert plan.reason_code == "CLARIFICATION_MULTI_QUESTION"


# =====================================================================================================
# S5: carrier templates read real EvidenceBuilder fields (P2-02, P3-05, P3-13)
# =====================================================================================================
import dataclasses
from datetime import date
from decimal import Decimal

from supply_chain_analytics.chatbot.answer import AnswerStatement
from supply_chain_analytics.chatbot.answer_templates import (
    StatementCode,
    detokenize_rendered_text,
    render_answer,
    render_statement,
)
from supply_chain_analytics.chatbot.carrier_comparison import CarrierMeasure
from supply_chain_analytics.chatbot.carrier_recommendation import recommend
from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType, AnalyticsQueryResult, DataLimitation
from supply_chain_analytics.chatbot.evidence import EvidenceBuilder, EvidenceStore
from supply_chain_analytics.chatbot.executor import PlanExecutionResult, ToolExecutionResult
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.chatbot.verifier import FinalVerificationRequest, FinalVerifier
from supply_chain_analytics.kpi.models import AnalyticsFilters

_RAW_ID = "car-777"
_RAW_NAME = "Blue Dart"
_TURN = "p2c-turn"


def _measure(carrier_id, key, raw, *, eligible=7, evidence_id="m1", stale=False, unit="currency/kg",
             earliest=date(2026, 1, 5), latest=date(2026, 2, 10)):
    return CarrierMeasure(
        evidence_id=evidence_id, policy_version="v1", carrier_id=carrier_id, key=key, raw=Decimal(raw),
        standardized=None, numerator=Decimal(raw), denominator=Decimal(1), eligible=eligible, candidate=eligible,
        unit=unit, origin="A", destination="B", earliest_date=earliest, latest_date=latest, is_stale=stale)


def _build(measures, *, settings=None, catalog=None, known_carriers=None, with_recommendation=True):
    recommendation = recommend(tuple(measures), "cost") if with_recommendation else None
    raw = AnalyticsQueryResult(
        operation=AnalyticsOperationType.COMPARE_CARRIERS, filters_applied=AnalyticsFilters(), items=(),
        comparison=tuple(measures), recommendation=recommendation)
    step = ToolExecutionResult(tool="compare_carriers", args={"carrier": _RAW_ID}, status="SUCCESS", raw_payload=raw)
    builder = EvidenceBuilder(settings=settings or Settings(_env_file=None))
    kwargs = {}
    if catalog is not None:
        kwargs["token_catalog"] = catalog
    if known_carriers is not None:
        kwargs["known_carriers"] = known_carriers
    return builder.build(PlanExecutionResult(is_success=True, step_results=(step,)),
                         TurnContext(turn_id=_TURN), **kwargs)


def _by_kind(store, kind):
    return [r for r in store.records if r.evidence_kind == kind]


def _stmt(code, *ids):
    return AnswerStatement(statement_code=code, evidence_ids=tuple(ids))


def _single_carrier_store(**kw):
    return _build([_measure(_RAW_ID, "freight_cost_per_kg", "12.50", eligible=7)], **kw)


def test_single_rate_reports_shipment_count_from_builder_evidence():
    store = _single_carrier_store()
    record = _by_kind(store, "CARRIER_MEASURE")[0]
    text = render_statement(_stmt(StatementCode.CARRIER_SINGLE_RATE, record.evidence_id), store)
    assert "across 7 shipments" in text


def test_rank_item_reports_count_and_date_range_from_builder_evidence():
    store = _build([_measure("car-1", "freight_cost_per_kg", "10.00", eligible=4, evidence_id="m1"),
                    _measure("car-2", "freight_cost_per_kg", "12.00", eligible=9, evidence_id="m2",
                             earliest=date(2026, 3, 1), latest=date(2026, 3, 31))])
    ranking = _by_kind(store, "CARRIER_RANKING")
    first = next(r for r in ranking if r.details["priority"] == "cost" and r.details["rank"] == 1)
    second = next(r for r in ranking if r.details["priority"] == "cost" and r.details["rank"] == 2)
    assert "latest 4 shipments (2026-01-05 to 2026-02-10)" in render_statement(
        _stmt(StatementCode.CARRIER_RANK_ITEM, first.evidence_id), store)
    assert "latest 9 shipments (2026-03-01 to 2026-03-31)" in render_statement(
        _stmt(StatementCode.CARRIER_RANK_ITEM, second.evidence_id), store)


def test_rank_item_omits_count_phrase_when_evidence_has_no_count():
    store = _build([_measure("car-1", "freight_cost_per_kg", "10.00"),
                    _measure("car-2", "freight_cost_per_kg", "12.00", evidence_id="m2")])
    ranking = next(r for r in _by_kind(store, "CARRIER_RANKING") if r.details["rank"] == 1)
    stripped = dataclasses.replace(ranking, details={
        k: v for k, v in ranking.details.items() if k not in ("shipment_count", "earliest_date", "latest_date")})
    text = render_statement(_stmt(StatementCode.CARRIER_RANK_ITEM, stripped.evidence_id),
                            EvidenceStore(records=(stripped,)))
    assert "10 shipments" not in text and "latest" not in text and text.endswith(".")


def test_stale_warning_uses_builder_latest_date_and_configured_months():
    settings = Settings(_env_file=None, chatbot_carrier_stale_months=9)
    store = _build([_measure(_RAW_ID, "freight_cost_per_kg", "12.50", stale=True, latest=date(2025, 4, 2))],
                   settings=settings)
    record = _by_kind(store, "CARRIER_MEASURE")[0]
    text = render_statement(_stmt(StatementCode.CARRIER_STALE_WARNING, record.evidence_id), store)
    assert "older than 9 months" in text
    assert "2025-04-02" in text and "previous period" not in text


def test_stale_warning_numbers_are_grounded_by_the_record_not_a_literal():
    settings = Settings(_env_file=None, chatbot_carrier_stale_months=9)
    store = _build([_measure(_RAW_ID, "freight_cost_per_kg", "12.50", stale=True, latest=date(2025, 4, 2))],
                   settings=settings)
    record = _by_kind(store, "CARRIER_MEASURE")[0]
    # AGENT-FIX-P2D P3-06: a stale warning is a notice and no longer covers the carrier step by itself, so the
    # answer also carries the fact statement for the same record.
    statements = (_stmt(StatementCode.CARRIER_SINGLE_RATE, record.evidence_id),
                  _stmt(StatementCode.CARRIER_STALE_WARNING, record.evidence_id))
    text = render_answer(statements, store, store.limitations)
    result = FinalVerifier().verify(FinalVerificationRequest(
        statements=statements, raw_text=text, final_text=text, evidence_store=store,
        token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id=_TURN)))
    assert result.is_valid is True, result.reason_codes

    # A hard-coded 6 (the old literal) is no longer a free pass: the record says 9.
    injected = text.replace("9 months", "6 months")
    forged = FinalVerifier().verify(FinalVerificationRequest(
        statements=statements, raw_text=injected, final_text=injected, evidence_store=store,
        token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id=_TURN)))
    assert "NUMERIC_MISMATCH" in forged.reason_codes


def test_carrier_text_holds_token_and_detokenizes_to_name_never_raw_id():
    catalog = TokenCatalog()
    token = catalog.register_carrier(_RAW_ID, _RAW_NAME)
    store = _build([_measure(_RAW_ID, "freight_cost_per_kg", "12.50", stale=True)], catalog=catalog)
    record = _by_kind(store, "CARRIER_MEASURE")[0]
    for code in (StatementCode.CARRIER_SINGLE_RATE, StatementCode.CARRIER_STALE_WARNING):
        text = render_statement(_stmt(code, record.evidence_id), store)
        assert token in text and _RAW_ID not in text and _RAW_NAME not in text
        shown = detokenize_rendered_text(text, catalog)
        assert _RAW_NAME in shown and _RAW_ID not in shown


def test_unmentioned_carrier_gets_a_token_from_known_carriers_and_never_prints_raw_id():
    catalog = TokenCatalog()
    store = _build([_measure("car-1", "freight_cost_per_kg", "10.00"),
                    _measure("car-2", "freight_cost_per_kg", "12.00", evidence_id="m2")],
                   catalog=catalog, known_carriers={"car-1": "Alpha Freight", "car-2": "Beta Cargo"})
    ranking = next(r for r in _by_kind(store, "CARRIER_RANKING") if r.details["rank"] == 1)
    text = render_statement(_stmt(StatementCode.CARRIER_RANK_ITEM, ranking.evidence_id), store)
    assert "car-1" not in text and "Alpha Freight" not in text
    assert "Alpha Freight" in detokenize_rendered_text(text, catalog)


def test_carrier_without_any_token_never_prints_raw_id():
    store = _single_carrier_store()
    record = _by_kind(store, "CARRIER_MEASURE")[0]
    for code in (StatementCode.CARRIER_SINGLE_RATE, StatementCode.CARRIER_STALE_WARNING):
        assert _RAW_ID not in render_statement(_stmt(code, record.evidence_id), store)


def test_float_scientific_notation_digits_are_grounded():
    store = _single_carrier_store()
    record = dataclasses.replace(_by_kind(store, "CARRIER_MEASURE")[0],
                                 evidence_id="E9", turn_id=_TURN, details={"ratio": 1.5e-07})
    statements = (_stmt(StatementCode.KPI_VALUE, "E9"),)
    text = "The ratio was 1.5e-07."
    store = EvidenceStore(records=(record,))
    result = FinalVerifier().verify(FinalVerificationRequest(
        statements=statements, raw_text=text, final_text=text, evidence_store=store,
        token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id=_TURN)))
    assert "NUMERIC_MISMATCH" not in result.reason_codes


def test_repeated_no_data_text_appears_once_in_final_render():
    limitation = DataLimitation(code="NO_DATA", description="Information not available in data.")
    store = EvidenceStore(limitations=(limitation,))
    text = render_answer((_stmt(StatementCode.NO_DATA),), store, store.limitations)
    assert text.count("Information not available in data.") == 1


def test_partial_answer_does_not_repeat_no_data_lines():
    store = _single_carrier_store()
    record = _by_kind(store, "CARRIER_MEASURE")[0]
    statements = (_stmt(StatementCode.NO_DATA), _stmt(StatementCode.NO_DATA),
                  _stmt(StatementCode.CARRIER_SINGLE_RATE, record.evidence_id),
                  _stmt(StatementCode.CARRIER_SINGLE_RATE, "E99"))
    text = render_answer(statements, store, store.limitations)
    result = FinalVerifier().verify(FinalVerificationRequest(
        statements=statements, raw_text=text, final_text=text, evidence_store=store,
        token_catalog=TokenCatalog(), turn_context=TurnContext(turn_id=_TURN)))
    assert result.safe_rendered_text.count("Information not available in data.") <= 1


# =====================================================================================================
# Advisor P2-01: narrowed SELECT pattern must keep flagging operator/quote/CASE/subquery select lists
# =====================================================================================================
@pytest.mark.parametrize("text", [
    "SELECT 'a' FROM orders",
    "SELECT a+b FROM orders",
    "SELECT * FROM (SELECT 1)",
    "SELECT CASE WHEN x>1 THEN 1 END FROM orders",
    "select 'a b' from orders",
    "SELECT a - b AS d, c FROM orders",
])
def test_operator_quote_case_and_subquery_selects_are_still_sql(text):
    assert "SQL" in tok.scan_forbidden_content(text)


def test_adversarial_16kb_input_scans_quickly():
    import time
    for payload in ("SELECT " + "a, " * 5000, "select " + "(" * 8000, "SELECT " + "'" * 16000,
                    "SELECT CASE " + "x " * 8000, "SELECT " + "a-" * 8000, "x-" * 8000, "SELECT " + "a b " * 4000 + "FROM"):
        best = float("inf")
        for _ in range(3):  # best of 3 keeps the linear-time guard stable on a loaded laptop
            started = time.perf_counter()
            tok.scan_forbidden_content(payload[:16384])
            best = min(best, time.perf_counter() - started)
        assert best < 0.25
