"""AGENT-FIX-P2D advisor round 1 fixes (P2-01, P2-02, P2-03, P3-01)."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from supply_chain_analytics.chatbot.contracts import FreshnessMetadata, MetricFreshness
from supply_chain_analytics.chatbot.evidence import EvidenceStore
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot.harness import ChatbotHarness, _clear_inherited_customer
from supply_chain_analytics.chatbot.intent import IntentKind
from supply_chain_analytics.chatbot.planner import PlanStep, PlannerInterpretation, PlannerPlan
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.chatbot.tool_capabilities import TOOL_ARGUMENT_NAMES
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_agent_fix_p2b import _rec
from tests.chatbot.test_agent_fix_p2d import _run_step
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401


# ---- P2-01: feedback names the declared arguments (static), never the offending key or value ---------------
def test_r1_undeclared_argument_feedback_lists_declared_names_only(permanent_db):
    store, _ = permanent_db
    res = _run_step(store, "kpi_value", {"kpi_key": "otif_pct", "evil_key_xyz": "secret-value-123"})
    assert res.error_code == "INVALID_ARGUMENT"
    for name in sorted(TOOL_ARGUMENT_NAMES["kpi_value"]):
        assert name in res.feedback_for_model
    assert "evil_key_xyz" not in res.feedback_for_model and "secret-value-123" not in res.feedback_for_model
    assert "evil_key_xyz" not in res.error_message


# ---- P2-02: the entity safety net scans entity-bearing fields only -----------------------------------------
def _named_catalog():
    catalog = TokenCatalog()
    catalog.register_customer("C0001", "Delivery")
    return catalog


def test_r1_common_word_entity_name_does_not_redact_a_metric_line():
    rec = _rec("E1", metric_name="On-Time Delivery %", filters={"customer": "C0001"})
    text = EvidenceStore(records=(rec,)).format_for_context(_named_catalog())
    assert "On-Time Delivery %" in text and "customer=CUST_1" in text


def test_r1_raw_id_in_an_entity_field_is_still_redacted():
    rec = _rec("E1", metric_name="OTIF", dimension="plant", dimension_value="C0001")
    text = EvidenceStore(records=(rec,)).format_for_context(_named_catalog())
    assert "C0001" not in text and "[E1]" in text


def test_r1_catalog_name_in_an_entity_value_is_still_redacted():
    rec = _rec("E1", metric_name="OTIF", value="Delivery", unit="")
    text = EvidenceStore(records=(rec,)).format_for_context(_named_catalog())
    assert "= Delivery" not in text and "[E1]" in text


# ---- P2-03: anchor = latest pickup (shipment) date, not the max over every KPI date column -----------------
def _harness_with_freshness(metrics, engine_raises=False):
    def get_freshness():
        if engine_raises:
            raise RuntimeError("boom")
        return FreshnessMetadata(None, None, None, None, None, False, date(2026, 6, 1), metrics=metrics)
    engine = SimpleNamespace(get_freshness=get_freshness)
    return ChatbotHarness(engine=engine, settings=Settings(_env_file=None), gateway=FakeLLMGateway())


def _metric(key, basis, latest):
    return MetricFreshness(key, basis, "v", date(2026, 1, 1), latest, 5, latest is not None)


def test_r1_anchor_is_latest_pickup_date_not_latest_business_date():
    metrics = {
        "total_freight_cost": _metric("total_freight_cost", "pickup_date", date(2026, 2, 10)),
        "freight_cost_per_kg": _metric("freight_cost_per_kg", "pickup_date", date(2026, 2, 9)),
        "otif_pct": _metric("otif_pct", "promised_delivery_date", date(2026, 6, 1)),
    }
    assert _harness_with_freshness(metrics)._data_anchor() == date(2026, 2, 10)


def test_r1_anchor_unavailable_without_pickup_data_or_on_error():
    only_promised = {"otif_pct": _metric("otif_pct", "promised_delivery_date", date(2026, 6, 1))}
    assert _harness_with_freshness(only_promised)._data_anchor() is None
    assert _harness_with_freshness({}, engine_raises=True)._data_anchor() is None


# ---- P3-01: whole-token matching for inherited-customer detection ------------------------------------------
def _plan(customer):
    return PlannerPlan(PlannerInterpretation(IntentKind.KPI_VALUE, {"customer": customer}),
                       (PlanStep("kpi_value", {"kpi_key": "otif_pct", "customer": customer}),))


def test_r1_cust_1_is_not_found_inside_cust_12():
    cleared = _clear_inherited_customer(_plan("CUST_1"), "OTIF across all customers incl CUST_12")
    assert "customer" not in cleared.interpretation.entities
    assert "customer" not in cleared.plan[0].args


def test_r1_explicit_whole_token_is_still_kept():
    kept = _clear_inherited_customer(_plan("CUST_12"), "OTIF across all customers incl CUST_12")
    assert kept.interpretation.entities["customer"] == "CUST_12"
