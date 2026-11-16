"""Session turn orchestration over the approved M1 operation registry."""
from __future__ import annotations

from datetime import date
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import sqlite3
from typing import Any, Callable

from supply_chain_analytics.chatbot.contracts import AnalyticsContractError, AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.intent import ConversationResponse, InterpretedIntent, IntentKind, SessionContext, ValidatedAnalyticsPlan
from supply_chain_analytics.chatbot.interpreter import IntentInterpreter, InterpretationError
from supply_chain_analytics.chatbot.periods import PeriodSpecification, resolve_period_specification
from supply_chain_analytics.chatbot.resolution import ClarificationNeeded, resolve_dates, resolve_entity, resolve_existing_id
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension, TrendInterval
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore


MAX_TURNS = 40
SESSION_TOKEN_BUDGET = 20_000
RESERVE_PER_TURN = 2048


@dataclass(frozen=True)
class _BorrowedStore(SQLiteOperationalStore):
    connection: sqlite3.Connection | None = None

    @contextmanager
    def transaction(self, *, write: bool = False):
        if write or self.connection is None or not self.connection.in_transaction:
            raise RuntimeError("The analytical snapshot is closed or write protected")
        yield self.connection


def _get_int(obj: Any, attr: str) -> int | None:
    val = getattr(obj, attr, None)
    return val if isinstance(val, int) and type(val) is int else None


class ConversationService:
    def __init__(self, engine: ReadOnlyAnalyticsEngine, interpreter: IntentInterpreter | None,
                 *, clock: Callable[[], date] = date.today, max_turns: int = MAX_TURNS,
                 token_budget: int = SESSION_TOKEN_BUDGET) -> None:
        self.engine = engine
        self.interpreter = interpreter
        self.clock = clock
        self.max_turns = max_turns
        self.token_budget = token_budget

    def submit(self, question: str, turn_id: str, context: SessionContext) -> ConversationResponse:
        if turn_id in context.submitted_ids:
            return context.responses_by_id[turn_id]
        if not question.strip() or len(question) > 2000:
            return ConversationResponse("Enter a question of at most 2,000 characters.", clarification=True)
        if len(context.turns) >= self.max_turns:
            return ConversationResponse("Session turn limit reached. Local KPI controls remain available.", clarification=True)

        if self.interpreter is None:
            context.submitted_ids.add(turn_id)
            response = ConversationResponse("Use the local KPI controls.", clarification=True)
            context.turns.append(response)
            context.question_texts.append(question)
            context.responses_by_id[turn_id] = response
            return response

        try:
            reservation_method = getattr(type(self.interpreter), "reservation_tokens", None)
            reserved = (reservation_method(self.interpreter, question)
                        if callable(reservation_method) else RESERVE_PER_TURN)
            if type(reserved) is not int or reserved < 0:
                raise InterpretationError("The request budget could not be validated.")
        except (ClarificationNeeded, InterpretationError) as exc:
            response = ConversationResponse(str(exc), clarification=True)
            context.submitted_ids.add(turn_id)
            context.turns.append(response)
            context.question_texts.append(question)
            context.responses_by_id[turn_id] = response
            return response
        except (AnalyticsContractError, ValueError):
            response = ConversationResponse("That filter or analytical operation is unsupported.", clarification=True)
            context.submitted_ids.add(turn_id)
            context.turns.append(response)
            context.question_texts.append(question)
            context.responses_by_id[turn_id] = response
            return response
        if reserved > 0 and context.tokens_reserved + reserved > self.token_budget:
            return ConversationResponse("Session token budget reached. Local KPI controls remain available.", clarification=True)

        context.submitted_ids.add(turn_id)
        context.tokens_reserved += reserved
        prev_attempts = _get_int(self.interpreter, "physical_attempts")
        interpreted = False

        try:
            try:
                intent = self.interpreter.interpret(question, context=context)
            except TypeError:
                intent = self.interpreter.interpret(question)
            interpreted = True

            if intent.kind in (IntentKind.CLARIFY, IntentKind.UNSUPPORTED):
                raise ClarificationNeeded("Please specify a supported KPI, date period, and optional customer or carrier.")
            if isinstance(self.engine, ReadOnlyAnalyticsEngine):
                with self.engine._store.transaction(write=False) as db:
                    borrowed = _BorrowedStore(self.engine._store.path, self.engine._store.root,
                        self.engine._store.scratch_root, self.engine._store.journal_mode,
                        self.engine._store.busy_timeout_ms, db)
                    response = self._execute_intent(intent, context, ReadOnlyAnalyticsEngine(borrowed))
            else:
                response = self._execute_intent(intent, context, self.engine)
        except (ClarificationNeeded, InterpretationError, AnalyticsContractError, ValueError) as exc:
            response = ConversationResponse(str(exc) if isinstance(exc, (ClarificationNeeded, InterpretationError))
                                            else "That filter or analytical operation is unsupported.", clarification=True)
        finally:
            new_attempts = _get_int(self.interpreter, "physical_attempts")
            attempts = (max(0, new_attempts - prev_attempts)
                        if new_attempts is not None and prev_attempts is not None
                        else int(interpreted))
            context.physical_attempts += attempts
            if attempts == 0:
                context.tokens_reserved -= reserved
            else:
                usage = _get_int(self.interpreter, "last_usage_tokens")
                if usage is None or usage < 0:
                    # An unknown billable amount must stop later provider calls.
                    context.tokens_reserved = max(context.tokens_reserved, self.token_budget)
                else:
                    # Known usage is charged in full, including budget overruns.
                    context.tokens_reserved += usage - reserved
        context.turns.append(response)
        context.question_texts.append(question)
        context.responses_by_id[turn_id] = response
        return response

    def submit_local(self, key: str, start: date, end: date, turn_id: str,
                     context: SessionContext, *, customer: str | None = None,
                     carrier: str | None = None) -> ConversationResponse:
        """Deterministic selection needs no provider or token reservation."""
        if turn_id in context.responses_by_id:
            return context.responses_by_id[turn_id]
        if len(context.turns) >= self.max_turns:
            return ConversationResponse("Session turn limit reached.", clarification=True)
        if key not in META or start > end:
            return ConversationResponse("Select a supported KPI and valid dates.", clarification=True)
        intent = InterpretedIntent(IntentKind.KPI_VALUE, kpi_key=key,
                                   customer=customer, carriers=(carrier,) if carrier else (),
                                   start_date=start.isoformat(), end_date=end.isoformat())
        try:
            if isinstance(self.engine, ReadOnlyAnalyticsEngine):
                with self.engine._store.transaction(write=False) as db:
                    store = self.engine._store
                    borrowed = _BorrowedStore(store.path, store.root, store.scratch_root,
                                              store.journal_mode, store.busy_timeout_ms, db)
                    response = self._execute_intent(intent, context, ReadOnlyAnalyticsEngine(borrowed))
            else:
                response = self._execute_intent(intent, context, self.engine)
        except ClarificationNeeded as exc:
            response = ConversationResponse(str(exc), clarification=True)
        except (AnalyticsContractError, ValueError):
            response = ConversationResponse("The local selection is unsupported.", clarification=True)
        context.submitted_ids.add(turn_id)
        context.responses_by_id[turn_id] = response
        context.turns.append(response)
        context.question_texts.append(None)
        return response

    def submit_local_comparison(self, customer: str, carriers: tuple[str, str], start: date,
                                end: date, turn_id: str, context: SessionContext, *,
                                priority: str = "balanced", currency_confirmed: bool = False,
                                weights: dict[str, Decimal] | None = None) -> ConversationResponse:
        """Deterministic M3 control; provider and token budgets are untouched."""
        if turn_id in context.responses_by_id:
            return context.responses_by_id[turn_id]
        if len(context.turns) >= self.max_turns:
            return ConversationResponse("Session turn limit reached.", clarification=True)
        try:
            with self.engine._store.transaction(write=False) as db:
                store = self.engine._store
                borrowed = _BorrowedStore(store.path, store.root, store.scratch_root,
                                          store.journal_mode, store.busy_timeout_ms, db)
                engine = ReadOnlyAnalyticsEngine(borrowed)
                customer_id = resolve_entity(engine, "customer", customer)
                carrier_ids = tuple(resolve_entity(engine, "carrier", c) for c in carriers)
                if carrier_ids[0] == carrier_ids[1]:
                    raise ClarificationNeeded("Choose two distinct carriers.")
                filters = AnalyticsFilters(customer_ids=(customer_id,), carrier_ids=carrier_ids,
                                           start_date=start, end_date=end)
                request = AnalyticsQueryRequest(AnalyticsOperationType.COMPARE_CARRIERS,
                    filters=filters, priority=priority,
                    common_currency_confirmed=currency_confirmed, weights=weights)
                evidence = engine.execute(request)
                response = ConversationResponse("Historical carrier comparison below.",
                    ValidatedAnalyticsPlan(request, IntentKind.COMPARE_CARRIERS), evidence)
        except (ClarificationNeeded, AnalyticsContractError, ValueError) as exc:
            response = ConversationResponse(str(exc), clarification=True)
        context.submitted_ids.add(turn_id)
        context.responses_by_id[turn_id] = response
        context.turns.append(response)
        context.question_texts.append(None)
        return response

    def submit_local_diagnostic(self, key: str, start: date, end: date, turn_id: str,
                                context: SessionContext, *, customer: str | None = None,
                                dimension: str | None = None,
                                relative: str | None = None) -> ConversationResponse:
        """Deterministic M4 diagnostic control; provider and token budgets are untouched."""
        if turn_id in context.responses_by_id:
            return context.responses_by_id[turn_id]
        if len(context.turns) >= self.max_turns:
            return ConversationResponse("Session turn limit reached.", clarification=True)
        if key not in META or (relative is None and start > end):
            return ConversationResponse("Select a supported KPI and valid dates.", clarification=True)

        try:
            with self.engine._store.transaction(write=False) as db:
                store = self.engine._store
                borrowed = _BorrowedStore(store.path, store.root, store.scratch_root,
                                          store.journal_mode, store.busy_timeout_ms, db)
                engine = ReadOnlyAnalyticsEngine(borrowed)
                customer_id = resolve_entity(engine, "customer", customer) if customer else None
                if relative:
                    period_spec = resolve_period_specification(relative=relative, clock=self.clock)
                    start, end = period_spec.start_date, period_spec.end_date
                else:
                    period_spec = resolve_period_specification(start=start, end=end, clock=self.clock)

                filters = AnalyticsFilters(customer_ids=(customer_id,) if customer_id else (),
                                           start_date=start, end_date=end)
                dim = BreakdownDimension(dimension) if dimension else None
                request = AnalyticsQueryRequest(
                    operation=AnalyticsOperationType.DIAGNOSE_KPI,
                    kpi_key=key,
                    filters=filters,
                    dimension=dim,
                    period_spec=period_spec,
                )
                evidence = engine.execute(request)
                response = ConversationResponse(
                    "Deterministic diagnostic evidence and corrective checks below.",
                    ValidatedAnalyticsPlan(request, IntentKind.DIAGNOSE),
                    evidence,
                )
                context.customer_id = customer_id
                context.start_date, context.end_date = start.isoformat(), end.isoformat()
                context.period_spec = period_spec
                context.relative_period = relative
        except (ClarificationNeeded, AnalyticsContractError, ValueError) as exc:
            response = ConversationResponse(str(exc), clarification=True)

        context.submitted_ids.add(turn_id)
        context.responses_by_id[turn_id] = response
        context.turns.append(response)
        context.question_texts.append(None)
        return response

    def _execute_intent(self, intent, context, engine) -> ConversationResponse:
        customer = (resolve_entity(engine, "customer", intent.customer) if intent.customer
                    else resolve_existing_id(engine, "customer", context.customer_id) if context.customer_id else None)
        carriers = (tuple(resolve_entity(engine, "carrier", name) for name in intent.carriers) if intent.carriers
                    else tuple(resolve_existing_id(engine, "carrier", identifier) for identifier in context.carrier_ids))
        inherited = tuple(key for key, explicit, stored in (("customer", intent.customer, context.customer_id),
            ("carrier", intent.carriers, context.carrier_ids), ("dates", intent.start_date or intent.relative_period, context.start_date or context.relative_period)) if not explicit and stored)

        period_spec: PeriodSpecification | None = None
        if intent.relative_period:
            period_spec = resolve_period_specification(relative=intent.relative_period, clock=self.clock)
            start, end = period_spec.start_date, period_spec.end_date
        elif intent.start_date and intent.end_date:
            period_spec = resolve_period_specification(start=intent.start_date, end=intent.end_date, clock=self.clock)
            start, end = period_spec.start_date, period_spec.end_date
        elif intent.start_date or intent.end_date:
            start, end = resolve_dates(intent.start_date, intent.end_date, None, self.clock)
        else:
            if context.period_spec is not None:
                period_spec = context.period_spec
                start, end = period_spec.start_date, period_spec.end_date
            elif context.relative_period:
                period_spec = resolve_period_specification(relative=context.relative_period, clock=self.clock)
                start, end = period_spec.start_date, period_spec.end_date
            elif context.start_date and context.end_date:
                start, end = date.fromisoformat(context.start_date), date.fromisoformat(context.end_date)
                period_spec = resolve_period_specification(start=start, end=end, clock=self.clock)
            else:
                start, end = None, None

        filters = AnalyticsFilters(start_date=start, end_date=end,
                                   customer_ids=(customer,) if customer else (), carrier_ids=carriers)
        if intent.kind in (IntentKind.COMPARE_CARRIERS, IntentKind.RECOMMEND_CARRIER):
            if len(carriers) != 2:
                raise ClarificationNeeded("Please name two distinct carriers for comparison.")
            if not customer or start is None or end is None:
                raise ClarificationNeeded("Select one customer and explicit start and end dates.")
            op = AnalyticsOperationType.COMPARE_CARRIERS
        elif intent.kind == IntentKind.DIAGNOSE:
            if start is None or end is None:
                raise ClarificationNeeded("Please specify a period (e.g. 'for last month' or explicit dates) to diagnose KPI movement.")
            op = AnalyticsOperationType.DIAGNOSE_KPI
        elif intent.kind == IntentKind.BREAKDOWN:
            op = AnalyticsOperationType.KPI_BREAKDOWN
        elif intent.kind == IntentKind.TREND:
            op = AnalyticsOperationType.KPI_TREND
        elif intent.kind == IntentKind.CARRIER_RANKING:
            op = AnalyticsOperationType.CARRIER_RANKING
        elif intent.kind == IntentKind.ROUTE_ANALYSIS:
            op = AnalyticsOperationType.ROUTE_ANALYSIS
        elif intent.kind == IntentKind.CUSTOMER_DELAY_RANKING:
            op = AnalyticsOperationType.CUSTOMER_DELAY_RANKING
        elif intent.kind == IntentKind.CUSTOMER_FREIGHT_RANKING:
            op = AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING
        elif intent.kind == IntentKind.SUPPLY_CHAIN_SUMMARY:
            op = AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY
        else:
            op = AnalyticsOperationType.KPI_VALUE

        new_ops = (
            AnalyticsOperationType.CARRIER_METRICS,
            AnalyticsOperationType.COMPARE_CARRIERS,
            AnalyticsOperationType.CARRIER_RANKING,
            AnalyticsOperationType.ROUTE_ANALYSIS,
            AnalyticsOperationType.CUSTOMER_DELAY_RANKING,
            AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING,
            AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY,
        )
        effective_kpi = intent.kpi_key or (context.kpi_key if op not in new_ops else None)
        if effective_kpi and not intent.kpi_key:
            inherited = inherited + ("kpi",)
        if op not in new_ops and effective_kpi not in META:
            raise ClarificationNeeded("Which of the twenty supported KPIs do you mean?")
        request = AnalyticsQueryRequest(operation=op, kpi_key=effective_kpi, filters=filters,
            dimension=BreakdownDimension(intent.dimension) if intent.dimension else None,
            interval=TrendInterval.MONTH if op == AnalyticsOperationType.KPI_TREND else None,
            priority=intent.priority,
            period_spec=period_spec)
        engine._registry.validate_request(request)
        evidence = engine.execute(request)
        plan = ValidatedAnalyticsPlan(request, intent.kind, inherited)
        context.customer_id, context.carrier_ids = customer, carriers
        context.start_date, context.end_date = (start.isoformat() if start else None), (end.isoformat() if end else None)
        context.period_spec = period_spec
        context.relative_period = intent.relative_period or (context.relative_period if "dates" in inherited else None)
        context.kpi_key = effective_kpi
        context.last_intent = intent
        if intent.kind == IntentKind.DIAGNOSE:
            message = "Deterministic diagnostic evidence and corrective checks below."
        elif intent.kind == IntentKind.CARRIER_RANKING:
            message = "Carrier ranking analysis below."
        elif intent.kind == IntentKind.ROUTE_ANALYSIS:
            message = "Route performance and cost analysis below."
        elif intent.kind == IntentKind.CUSTOMER_DELAY_RANKING:
            message = "Customer delivery delay ranking below."
        elif intent.kind == IntentKind.CUSTOMER_FREIGHT_RANKING:
            message = "Customer freight spending ranking below."
        elif intent.kind == IntentKind.SUPPLY_CHAIN_SUMMARY:
            message = "Supply chain performance summary below."
        else:
            message = "Authoritative KPI evidence is shown below."
        if inherited:
            message += " Inherited scope: " + ", ".join(inherited) + "."
        return ConversationResponse(message, plan, evidence)
