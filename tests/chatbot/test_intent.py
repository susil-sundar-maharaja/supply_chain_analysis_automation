"""M2 interpretation fails closed on untrusted model output."""
import json
from unittest.mock import Mock

import pytest

from supply_chain_analytics.chatbot.intent import IntentKind
from supply_chain_analytics.chatbot.interpreter import InterpretationError, LocalIntentInterpreter, parse_intent, prepare_question
from supply_chain_analytics.chatbot.resolution import ClarificationNeeded


def payload(**changes):
    value = dict(kind="kpi_value", kpi_key="otif_pct", customer=None, carriers=[],
                 start_date="2026-10-01", end_date="2026-10-31", relative_period=None, dimension=None)
    value.update(changes)
    return json.dumps(value)


def test_valid_intent_and_rejected_extra_sql():
    assert parse_intent(payload()).kind == IntentKind.KPI_VALUE
    with pytest.raises(InterpretationError):
        parse_intent(payload(sql="DROP TABLE customers"))


@pytest.mark.parametrize("content", ["not JSON", payload(kpi_key="invented"), payload(carriers=["A", "B", "C"]),
                                      payload(start_date="2026-10-01", end_date=None), payload(relative_period="last_12_months")])
def test_invalid_intents(content):
    with pytest.raises(InterpretationError):
        parse_intent(content)


def test_supported_local_wording_and_unsupported_cause():
    interpreter = LocalIntentInterpreter(engine=None)
    assert interpreter.interpret("What is OTIF for last month?").relative_period == "last_month"
    assert interpreter.interpret("Show freight cost per kg.").kpi_key == "freight_cost_per_kg"
    with pytest.raises(InterpretationError):
        interpreter.interpret("What caused OTIF to drop?")
    with pytest.raises(ClarificationNeeded):
        interpreter.interpret("How is OTIF doing?")


def test_private_entity_is_resolved_locally_and_replaced_by_opaque_token():
    from supply_chain_analytics.chatbot.contracts import AnalyticsEvidenceItem, AnalyticsOperationType, AnalyticsQueryResult, SupportingEvidence
    from supply_chain_analytics.kpi.models import AnalyticsFilters

    engine = Mock()
    def lookup(request):
        entries = {"customer": (("C-1", "Customer X"),),
                   "carrier": (("CAR-A", "Carrier A"), ("CAR-B", "Carrier B"))}
        items = tuple(AnalyticsEvidenceItem("entity_lookup", None, "text", "none",
            supporting_evidence=SupportingEvidence(cohort_info={"entity_id": identifier, "entity_name": name}))
            for identifier, name in entries[request.entity_type])
        return AnalyticsQueryResult(AnalyticsOperationType.ENTITY_LOOKUP, AnalyticsFilters(), items)
    engine.execute.side_effect = lookup

    prepared = prepare_question("How is OTIF doing for customer X?", engine)
    assert prepared.outbound == "status kpi otif_pct all_dates customer CUSTOMER_1"
    assert prepared.intent.customer == "C-1"
    assert "X" not in prepared.outbound and "C-1" not in prepared.outbound
    assert prepare_question("Compare Carrier A and Carrier B.", engine).intent.carriers == ("CAR-A", "CAR-B")
    with pytest.raises(ClarificationNeeded):
        prepare_question("What is OTIF for Customer Missing?", engine)
