"""M2 requests remain M1 validated, session scoped and evidence bound."""
from datetime import date
from unittest.mock import Mock

import pytest

from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.intent import InterpretedIntent, IntentKind, SessionContext
from supply_chain_analytics.chatbot.resolution import ClarificationNeeded, resolve_dates
from supply_chain_analytics.chatbot.contracts import AnalyticsContractError, AnalyticsOperationType, AnalyticsQueryResult
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters


@pytest.mark.parametrize("key", tuple(META))
def test_every_kpi_maps_to_m1(key):
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())
    interpreter = Mock(interpret=Mock(return_value=InterpretedIntent(IntentKind.KPI_VALUE, kpi_key=key)))
    context = SessionContext()
    response = ConversationService(engine, interpreter).submit("KPI?", key, context)
    assert response.plan.request.kpi_key == key
    engine._registry.validate_request.assert_called_once()


def test_month_dates_and_unsupported_period():
    assert resolve_dates(None, None, "last_month", lambda: date(2026, 11, 6)) == (date(2026, 10, 1), date(2026, 10, 31))
    with pytest.raises(ClarificationNeeded):
        resolve_dates(None, None, "last_12_months", date.today)


def test_duplicate_turn_and_session_limit():
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())
    interpreter = Mock(interpret=Mock(return_value=InterpretedIntent(IntentKind.KPI_VALUE, kpi_key="otif_pct")))
    service = ConversationService(engine, interpreter)
    one, two = SessionContext(), SessionContext()
    service.submit("OTIF?", "same", one)
    assert service.submit("OTIF?", "same", one) is one.turns[0]
    assert interpreter.interpret.call_count == 1
    assert not two.turns
    one.clear()
    assert not one.turns and not one.submitted_ids
    assert one.tokens_reserved == 20_000 and one.physical_attempts == 1


def test_budget_blocks_dispatch_and_local_fallback():
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())
    interpreter = Mock()
    context = SessionContext(tokens_reserved=2048)
    service = ConversationService(engine, interpreter, token_budget=2048)
    assert service.submit("OTIF?", "blocked", context).clarification
    interpreter.interpret.assert_not_called()
    assert service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 1, 31), "local", context).evidence
    interpreter.interpret.assert_not_called()


def test_diagnosis_does_not_invent_cause():
    engine = Mock()
    interpreter = Mock(interpret=Mock(return_value=InterpretedIntent(IntentKind.DIAGNOSE, kpi_key="otif_pct")))
    response = ConversationService(engine, interpreter).submit("Why did OTIF drop?", "why", SessionContext())
    assert response.clarification and response.evidence is None
    engine.execute.assert_not_called()


def test_actual_token_reconciliation_and_accounting():
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())

    class FakeInterpreter:
        def __init__(self):
            self.physical_attempts = 0
            self.last_usage_tokens = None

        def interpret(self, question: str):
            self.physical_attempts += 1
            self.last_usage_tokens = 84
            return InterpretedIntent(IntentKind.KPI_VALUE, kpi_key="otif_pct")

    interpreter = FakeInterpreter()
    service = ConversationService(engine, interpreter)
    context = SessionContext()
    response = service.submit("What is OTIF?", "turn-1", context)
    assert not response.clarification
    assert context.tokens_reserved == 84
    assert context.physical_attempts == 1


def test_predispatch_rejection_does_not_consume_tokens_or_attempts():
    engine = Mock()
    from supply_chain_analytics.chatbot.interpreter import InterpretationError

    class FakeInterpreter:
        def __init__(self):
            self.physical_attempts = 0
            self.last_usage_tokens = None

        def interpret(self, question: str):
            # Pre-dispatch rejection: physical attempts not incremented
            raise InterpretationError("Grammar rejected")

    service = ConversationService(engine, FakeInterpreter())
    context = SessionContext()
    response = service.submit("Invalid question", "turn-1", context)
    assert response.clarification
    assert context.tokens_reserved == 0
    assert context.physical_attempts == 0


def test_provider_failure_retains_conservative_token_reservation():
    engine = Mock()
    from supply_chain_analytics.chatbot.interpreter import InterpretationError

    class FakeInterpreter:
        def __init__(self):
            self.physical_attempts = 0
            self.last_usage_tokens = None

        def interpret(self, question: str):
            # Dispatch attempted, but provider failed
            self.physical_attempts += 1
            raise InterpretationError("Provider timeout")

    service = ConversationService(engine, FakeInterpreter())
    context = SessionContext()
    response = service.submit("What is OTIF?", "turn-1", context)
    assert response.clarification
    assert context.tokens_reserved == 20_000
    assert context.physical_attempts == 1


def test_missing_usage_retains_conservative_token_reservation():
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())

    class FakeInterpreter:
        def __init__(self):
            self.physical_attempts = 0
            self.last_usage_tokens = None

        def interpret(self, question: str):
            self.physical_attempts += 1
            self.last_usage_tokens = None  # Provider did not return usage
            return InterpretedIntent(IntentKind.KPI_VALUE, kpi_key="otif_pct")

    service = ConversationService(engine, FakeInterpreter())
    context = SessionContext()
    response = service.submit("What is OTIF?", "turn-1", context)
    assert not response.clarification
    assert context.tokens_reserved == 20_000
    assert context.physical_attempts == 1


def test_downstream_failure_settles_local_and_paid_attempt_once():
    engine = Mock()
    engine._registry.validate_request.side_effect = AnalyticsContractError("unsupported")

    class Interpreter:
        def __init__(self, paid):
            self.paid = paid
            self.physical_attempts = 0
            self.last_usage_tokens = None

        def interpret(self, question):
            if self.paid:
                self.physical_attempts += 1
                self.last_usage_tokens = 30
            return InterpretedIntent(IntentKind.KPI_VALUE, kpi_key="otif_pct")

    context = SessionContext()
    local = ConversationService(engine, Interpreter(False))
    for number in range(3):
        assert local.submit("What is OTIF?", f"local-{number}", context).clarification
    assert context.tokens_reserved == 0 and context.physical_attempts == 0

    paid = ConversationService(engine, Interpreter(True))
    assert paid.submit("How is OTIF doing?", "paid", context).clarification
    assert context.tokens_reserved == 30 and context.physical_attempts == 1
    assert paid.submit("How is OTIF doing?", "paid", context).clarification
    assert context.tokens_reserved == 30 and context.physical_attempts == 1


def test_reported_usage_above_reservation_is_charged_in_full_and_survives_clear():
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())

    class HighUsageInterpreter:
        def __init__(self):
            self.physical_attempts = 0
            self.last_usage_tokens = None

        def interpret(self, question):
            self.physical_attempts += 1
            self.last_usage_tokens = 21_000
            return InterpretedIntent(IntentKind.KPI_VALUE, kpi_key="otif_pct")

    interpreter = HighUsageInterpreter()
    service = ConversationService(engine, interpreter)
    context = SessionContext()
    assert service.submit("How is OTIF doing?", "first", context).evidence is not None
    assert context.tokens_reserved == 21_000 and context.physical_attempts == 1
    context.clear()
    assert context.tokens_reserved == 21_000 and context.physical_attempts == 1
    assert service.submit("How is OTIF doing?", "next", context).clarification
    assert interpreter.physical_attempts == 1


def test_local_question_remains_available_after_provider_budget_exhaustion():
    from supply_chain_analytics.chatbot.interpreter import LocalIntentInterpreter
    engine = Mock()
    engine.execute.return_value = AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, AnalyticsFilters(), ())
    context = SessionContext(tokens_reserved=21_000)
    service = ConversationService(engine, LocalIntentInterpreter(engine))
    assert service.submit("What is OTIF?", "local", context).evidence is not None
    assert context.tokens_reserved == 21_000 and context.physical_attempts == 0


def test_session_isolation_across_independent_contexts():
    from supply_chain_analytics.chatbot.contracts import (
        AnalyticsEvidenceItem, SupportingEvidence, AnalyticsOperationType, AnalyticsQueryResult,
    )

    def mock_execute(req):
        if req.operation == AnalyticsOperationType.ENTITY_LOOKUP:
            item = AnalyticsEvidenceItem(
                metric_name="entity_lookup",
                calculated_value=None,
                unit="dimension",
                date_basis="none",
                supporting_evidence=SupportingEvidence(
                    cohort_info={"entity_id": req.query_text, "entity_name": req.query_text}
                ),
            )
            return AnalyticsQueryResult(AnalyticsOperationType.ENTITY_LOOKUP, AnalyticsFilters(), (item,))
        return AnalyticsQueryResult(AnalyticsOperationType.KPI_VALUE, req.filters, ())

    engine = Mock()
    engine.execute.side_effect = mock_execute
    interpreter = Mock(interpret=Mock(return_value=InterpretedIntent(IntentKind.KPI_VALUE, kpi_key="otif_pct")))
    service = ConversationService(engine, interpreter)

    ctx_a = SessionContext()
    ctx_b = SessionContext()

    service.submit_local("otif_pct", date(2026, 1, 1), date(2026, 1, 31), "turn-a", ctx_a, customer="CUST_A")
    assert ctx_a.customer_id == "CUST_A"
    assert len(ctx_a.turns) == 1

    # ctx_b must remain completely untouched
    assert ctx_b.customer_id is None
    assert ctx_b.carrier_ids == ()
    assert len(ctx_b.turns) == 0
    assert ctx_b.tokens_reserved == 0
    assert ctx_b.physical_attempts == 0

    # Submit on ctx_b with different parameters
    service.submit_local("damage_pct", date(2026, 2, 1), date(2026, 2, 28), "turn-b", ctx_b, customer="CUST_B")
    assert ctx_b.customer_id == "CUST_B"
    assert ctx_a.customer_id == "CUST_A"
    assert ctx_a.responses_by_id["turn-a"] is not ctx_b.responses_by_id["turn-b"]

    # Clear ctx_a: ctx_b must be unaffected
    ctx_a.clear()
    assert len(ctx_a.turns) == 0
    assert len(ctx_b.turns) == 1
    assert ctx_b.customer_id == "CUST_B"

