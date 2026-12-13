"""LangGraph runtime agent harness connecting Planner, Validator, Executor, Answer, and FinalVerifier.

Governed by PRD §16.2 and §16.5:
- Sequential orchestration with LangGraph:
  Planner -> PlanValidator -> Executor -> EvidenceBuilder -> Answer -> FinalVerifier -> Render.
- Two independent retry budgets: plan stage (max 2) and answer stage (max 2).
- Hard cap of 6 LLM calls per turn.
- Safe deterministic fallbacks on exhaustion.
- Privacy-safe TurnAuditRecord written for every turn.
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass, replace
from datetime import date
import hashlib
import inspect
import logging
import os
import re
from typing import Any, Callable, Mapping, Sequence, TypedDict

from langchain_core.globals import get_debug
from langchain_core.tracers.context import tracing_v2_callback_var
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langsmith import run_helpers

from supply_chain_analytics.ai.models import TokenUsage
from supply_chain_analytics.chatbot.answer import (
    AnswerGenerationRequest,
    AnswerGenerationResult,
    AnswerGenerator,
)
from supply_chain_analytics.chatbot.answer_templates import detokenize_rendered_text
from supply_chain_analytics.chatbot.audit import (
    AUDIT_STATUSES,
    AuditPrivacyViolationError,
    AuditSinkError,
    AuditRecorder,
    InMemoryAuditSink,
    TurnAuditRecord,
    assert_privacy_safe,
    validate_audit_record,
)
from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.evidence import (
    EvidenceBuilder,
    EvidenceStore,
)
from supply_chain_analytics.chatbot.executor import (
    PlanExecutionInput,
    PlanExecutionResult,
    PlanExecutor,
)
from supply_chain_analytics.chatbot.gateway import (
    LLMGateway,
    TurnBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.interpreter import InterpretationError
from supply_chain_analytics.chatbot.customer_mentions import (
    MAX_CANDIDATES,
    candidates_message,
    match_customer_mention,
    match_reply_to_candidates,
)
from supply_chain_analytics.chatbot.periods import resolve_period_specification
from supply_chain_analytics.chatbot.plant_choice import ROUTE_TOOLS, city_pattern, match_plant_reply, plant_question
from supply_chain_analytics.chatbot.planner import (
    PLAN_RETRY_FALLBACK,
    PlanStep,
    PlanValidationResult,
    PlanOutcome,
    PlanValidator,
    Planner,
    PlannerPlan,
)
from supply_chain_analytics.chatbot.tool_capabilities import CUSTOMER_SCOPABLE_TOOLS
from supply_chain_analytics.chatbot.tokenization import (
    TokenCatalog,
    sanitize_model_feedback,
    tokenize_entities,
)
from supply_chain_analytics.chatbot.verifier import (
    CANNOT_CONFIRM_FALLBACK,
    FinalVerificationRequest,
    FinalVerificationResult,
    FinalVerifier,
)
from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore

logger = logging.getLogger(__name__)

_MAX_EXECUTOR_FEEDBACK_CHARS = 300
_MAX_ANSWER_FEEDBACK_CHARS = 1000

SYSTEM_ERROR_FALLBACK = "A temporary system error occurred. Please try again later."
PLANT_LOOKUP_UNAVAILABLE_MESSAGE = "Please include the plant you are sending from, for example: from Pune."

_TRACING_ENV_VARS = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_HANDLER",
)
# Any other value (including unknown spellings) counts as enabled: fail closed.
_TRACING_OFF_VALUES = frozenset({"", "0", "false", "no", "off"})


def _parse_iso_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def resolve_expected_period(period_info: Any, anchor: date | None) -> tuple[date | None, date | None]:
    """Expected evidence window for the question: explicit dates, else the relative period anchored to the data.

    The anchor is the latest shipment date in the data (operator decision), never the wall clock. Without an anchor
    or a valid relative period there are no expected dates (the period check is skipped, as before).
    """
    if not isinstance(period_info, dict):
        return None, None
    start, end = _parse_iso_date(period_info.get("start_date")), _parse_iso_date(period_info.get("end_date"))
    if start is not None and end is not None:
        return start, end
    relative = period_info.get("relative")
    if not isinstance(relative, str) or anchor is None:
        return None, None
    try:
        spec = resolve_period_specification(relative=relative, clock=lambda: anchor)
    except ValueError:
        return None, None
    return spec.start_date, spec.end_date


def _model_feedback(
    code: str, text: str | None, catalog: TokenCatalog | None, *, max_chars: int, overflow: str
) -> str:
    """Model-bound feedback with the code first; names, resolved IDs and over-long text never pass (PRD §16.5)."""
    body = text or ""
    if body.startswith(f"{code}: "):
        body = body[len(code) + 2:]
    return sanitize_model_feedback(code, body, catalog, max_chars=max_chars, overflow=overflow)


_CUSTOMER_TOKEN_RE = re.compile(r"\bCUST_\d+\b")
_ALL_CUSTOMERS_RE = re.compile(
    r"\b(?:all|every|each)\s+(?:of\s+)?(?:the\s+)?(?:customers?|accounts?)\b|\bportfolio\b|\bacross\s+customers\b",
    re.IGNORECASE,
)
MULTI_CUSTOMER_UNSUPPORTED_MESSAGE = (
    "Questions about several named customers are not supported. Please ask about one customer at a time."
)


def _clear_inherited_customer(plan: PlannerPlan, question: str) -> PlannerPlan:
    """Drop a customer that came only from the session when the question explicitly asks about all customers.

    A customer token that the question itself names is explicit and is kept.
    """
    token = plan.interpretation.entities.get("customer")
    if (not isinstance(token, str) or not _ALL_CUSTOMERS_RE.search(question)
            or re.search(rf"\b{re.escape(token)}\b", question)):
        return plan
    entities = {k: v for k, v in plan.interpretation.entities.items() if k != "customer"}
    steps = tuple(
        PlanStep(tool=st.tool, args={k: v for k, v in st.args.items() if not (k == "customer" and v == token)})
        for st in plan.plan
    )
    return replace(plan, interpretation=replace(plan.interpretation, entities=entities), plan=steps)


def _inject_customer_scope(plan: PlannerPlan, catalog: TokenCatalog | None) -> PlannerPlan:
    """Add the interpreted customer TOKEN to customer-scopable steps that lack a customer arg.

    Deterministic code only: no LLM call and no extra tool step. An existing customer arg is never
    overwritten, and steps that break down by customer (or cannot filter by customer) are left alone.
    """
    token = plan.interpretation.entities.get("customer")
    if not isinstance(token, str) or catalog is None or not catalog.has_token(token):
        return plan
    steps: list[PlanStep] = []
    changed = False
    for step in plan.plan:
        if (
            step.tool in CUSTOMER_SCOPABLE_TOOLS
            and step.args.get("customer") is None
            and step.args.get("dimension") != "customer"
        ):
            steps.append(PlanStep(tool=step.tool, args={**step.args, "customer": token}))
            changed = True
        else:
            steps.append(step)
    return replace(plan, plan=tuple(steps)) if changed else plan


def _assert_tracing_disabled() -> None:
    """Refuse to run while agent tracing could ship prompts to an external service (PRD §16.5).

    Environment variables are read directly (the langsmith helper caches them), and the in-process tracing state
    (global debug, a v2 tracer callback, an enabled tracing context, a current run tree) is checked as well.
    """
    message = "Agent tracing must be disabled for the chatbot."
    for name in _TRACING_ENV_VARS:
        if os.environ.get(name, "").strip().lower() not in _TRACING_OFF_VALUES:
            raise InterpretationError(message)
    if (
        get_debug()
        or tracing_v2_callback_var.get() is not None
        or run_helpers.get_tracing_context().get("enabled")
        or run_helpers.get_current_run_tree() is not None
    ):
        raise InterpretationError(message)


def _graph_recursion_limit(settings: Settings) -> int:
    """Supersteps of the worst-case turn (measured against LangGraph's counting).

    3 node passes per plan attempt, 2 per answer attempt, plus START, evidence builder and render (18 by default).
    """
    return 3 * (settings.chatbot_plan_retry_budget + 1) + 2 * (settings.chatbot_answer_retry_budget + 1) + 3


class HarnessGraphState(TypedDict, total=False):
    turn_id: str
    user_question: str
    tokenized_question: str
    token_catalog: TokenCatalog
    known_carriers: Mapping[str, str]
    session_context: SessionContext
    turn_context: TurnContext
    expected_customer_id: str | None
    expected_period_label: str | None
    expected_period_start: date | None
    expected_period_end: date | None

    # Planner & Validation
    plan_retry_count: int
    plan_feedback: str | None
    executor_feedback: str | None  # code-generated feedback for an LLM-caused executor fault
    planner_max_retries: int | None  # planner-internal retry cap for a re-plan
    fault_reason_codes: tuple[str, ...]
    current_plan: PlannerPlan | None
    plan_validation_result: PlanValidationResult | None
    is_clarification: bool
    is_hostile: bool
    is_rejected_input: bool

    # Execution & Evidence
    plan_execution_result: PlanExecutionResult | None
    evidence_store: EvidenceStore | None

    # Answer & Final Verification
    answer_retry_count: int
    answer_feedback: str | None
    answer_result: AnswerGenerationResult | None
    final_verification_result: FinalVerificationResult | None

    # Final Result
    final_rendered_text: str
    rendered_text_is_tokenized: bool  # verified answer text still holds opaque tokens; render detokenizes it once
    is_success: bool
    is_fallback: bool
    audit_record: TurnAuditRecord | None


@dataclass(frozen=True, slots=True)
class HarnessRequest:
    """Request payload for a single conversational turn in the harness."""

    user_question: str
    turn_id: str
    session_context: SessionContext
    token_catalog: TokenCatalog | None = None
    known_customers: Mapping[str, str] | None = None
    known_carriers: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class HarnessResponse:
    """Response payload produced by the runtime agent harness."""

    rendered_text: str
    is_success: bool
    is_clarification: bool = False
    is_fallback: bool = False
    plan_retries_used: int = 0
    answer_retries_used: int = 0
    audit_record: TurnAuditRecord | None = None
    llm_call_count: int = 0
    token_usage_known: bool = True
    tokens_used: int = 0  # the turn's known provider token total (from TurnContext)
    audit_persisted: bool = True  # False when the audit sink failed; audit_record is then in-memory only


AUDIT_UNAVAILABLE_MESSAGE = (
    "Chat is unavailable because its audit log cannot be written. Local KPI controls remain available."
)


def _assert_sink_accepts_forbidden_texts(sink: Any) -> None:
    """Fail fast at construction when a sink cannot receive ``forbidden_texts`` (never mid-turn after spend)."""
    try:
        parameters = inspect.signature(sink.record_turn).parameters
    except (TypeError, ValueError, AttributeError):
        return
    if "forbidden_texts" in parameters or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return
    raise TypeError("audit_sink.record_turn must accept the forbidden_texts keyword argument.")


class ChatbotHarness:
    """Full runtime agent harness orchestrating agents via LangGraph."""

    def __init__(
        self,
        store: SQLiteOperationalStore | None = None,
        *,
        engine: ReadOnlyAnalyticsEngine | None = None,
        settings: Settings | None = None,
        gateway: LLMGateway | None = None,
        audit_sink: AuditRecorder | None = None,
        data_anchor_provider: Callable[[], date | None] | None = None,
    ) -> None:
        _assert_tracing_disabled()
        self._data_anchor_provider = data_anchor_provider
        if engine is not None:
            self.engine = engine
            self.store = getattr(engine, "store", store)
        elif store is not None:
            self.store = store
            self.engine = ReadOnlyAnalyticsEngine(self.store)
        else:
            raise ValueError("ChatbotHarness requires either a store or an engine.")

        self.settings = settings or get_settings()
        self.audit_sink = audit_sink or InMemoryAuditSink()
        _assert_sink_accepts_forbidden_texts(self.audit_sink)
        self._audit_degraded = False

        if gateway is None:
            from supply_chain_analytics.chatbot.gateway import GroqLLMGateway
            self.gateway = GroqLLMGateway(settings=self.settings)
        else:
            self.gateway = gateway

        self.planner = Planner(gateway=self.gateway, settings=self.settings)
        self.plan_validator = PlanValidator(settings=self.settings)
        self.executor = PlanExecutor(engine=self.engine, settings=self.settings)
        self.evidence_builder = EvidenceBuilder(settings=self.settings)
        self.answer_generator = AnswerGenerator(gateway=self.gateway, settings=self.settings)
        self.final_verifier = FinalVerifier()

        # Build and compile LangGraph state machine
        self._graph = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(HarnessGraphState)

        builder.add_node("planner", self._planner_node)
        builder.add_node("plan_validator", self._plan_validator_node)
        builder.add_node("executor", self._executor_node)
        builder.add_node("evidence_builder", self._evidence_builder_node)
        builder.add_node("answer", self._answer_node)
        builder.add_node("final_verifier", self._final_verifier_node)
        builder.add_node("render", self._render_node)

        builder.add_edge(START, "planner")
        builder.add_edge("planner", "plan_validator")

        builder.add_conditional_edges(
            "plan_validator",
            self._route_plan_validator,
            {
                "executor": "executor",
                "render": "render",
            },
        )

        builder.add_conditional_edges(
            "executor",
            self._route_executor,
            {
                "evidence_builder": "evidence_builder",
                "planner": "planner",
                "render": "render",
            },
        )
        builder.add_edge("evidence_builder", "answer")
        builder.add_edge("answer", "final_verifier")

        builder.add_conditional_edges(
            "final_verifier",
            self._route_final_verifier,
            {
                "answer": "answer",
                "render": "render",
            },
        )

        builder.add_edge("render", END)

        return builder.compile()

    # --- LangGraph Nodes ---

    def _planner_node(self, state: HarnessGraphState) -> dict[str, Any]:
        turn = state["turn_context"]
        question = state["tokenized_question"]
        session = state["session_context"]
        catalog = state["token_catalog"]

        exec_feedback = state.get("executor_feedback")
        retries = state.get("plan_retry_count", 0)
        kwargs: dict[str, Any] = {}
        if exec_feedback:
            kwargs["executor_feedback"] = exec_feedback
            kwargs["max_retries"] = state.get("planner_max_retries")

        try:
            plan = self.planner.plan(
                question,
                context=session,
                turn_context=turn,
                catalog=catalog,
                **kwargs,
            )
            # First planning call: attempts beyond the first are retries; a re-plan is itself a retry.
            used = max(0, plan.attempts_used)
            retries += used if exec_feedback else max(0, used - 1)
            return {
                "current_plan": plan,
                "plan_retry_count": retries,
                "executor_feedback": None,
                "planner_max_retries": None,
                "plan_execution_result": None,
                "plan_validation_result": None,
            }
        except TurnBudgetExceededError:
            return {
                "current_plan": None,
                "is_fallback": True,
                "final_rendered_text": CANNOT_CONFIRM_FALLBACK,
                "fault_reason_codes": ("TURN_BUDGET_EXCEEDED",),
            }
        except Exception as exc:
            logger.error("Planner node execution error: %s", type(exc).__name__)
            return {
                "current_plan": None,
                "is_fallback": True,
                "final_rendered_text": SYSTEM_ERROR_FALLBACK,
            }

    def _data_anchor(self) -> date | None:
        """Latest pickup (shipment) date in the data; None when unavailable (no relative-period dates then)."""
        try:
            if self._data_anchor_provider is not None:
                return self._data_anchor_provider()
            metrics = self.engine.get_freshness().metrics
            pickups = [m.latest_date for m in metrics.values() if m.date_basis == "pickup_date" and m.latest_date]
            return max(pickups) if pickups else None
        except Exception as exc:
            logger.warning("Data anchor unavailable: %s", type(exc).__name__)
            return None

    def _plan_validator_node(self, state: HarnessGraphState) -> dict[str, Any]:
        plan = state.get("current_plan")
        if plan is None:
            return {
                "is_fallback": True,
                "is_success": False,
                "final_rendered_text": state.get("final_rendered_text", PLAN_RETRY_FALLBACK),
            }

        # Branch on the typed outcome, never on message text. The planner's internal budget text is not shown.
        if plan.outcome is PlanOutcome.TURN_BUDGET_EXCEEDED:
            return {
                "is_fallback": True,
                "is_success": False,
                "final_rendered_text": CANNOT_CONFIRM_FALLBACK,
                "fault_reason_codes": ("TURN_BUDGET_EXCEEDED",),
            }
        if plan.outcome is PlanOutcome.RETRY_EXHAUSTED:
            codes = ("PLAN_RETRY_EXHAUSTED", plan.reason_code) if plan.reason_code else ("PLAN_RETRY_EXHAUSTED",)
            return {
                "is_fallback": True,
                "is_success": False,
                "final_rendered_text": PLAN_RETRY_FALLBACK,
                "plan_retry_count": self.settings.chatbot_plan_retry_budget,
                "fault_reason_codes": codes,
            }
        if plan.outcome is PlanOutcome.REJECTED_INPUT:
            # Polite code-generated refusal: a clarification-shaped reply that is not a success and costs no LLM call.
            codes = ("REJECTED_INPUT", plan.reason_code) if plan.reason_code else ("REJECTED_INPUT",)
            return {
                "is_clarification": True,
                "is_success": False,
                "is_rejected_input": True,
                "is_hostile": plan.reason_code == "HOSTILE_INPUT",
                "final_rendered_text": plan.clarification or PLAN_RETRY_FALLBACK,
                "fault_reason_codes": codes,
            }
        if plan.clarification:
            return {
                "is_clarification": True,
                "is_success": True,
                "final_rendered_text": plan.clarification,
                "rendered_text_is_tokenized": True,  # LLM text may carry opaque tokens; render detokenizes once
            }

        # Several named customers cannot be answered (one customer scope per turn): fail closed, never answer for one.
        if len(set(_CUSTOMER_TOKEN_RE.findall(state.get("tokenized_question") or ""))) >= 2:
            return {
                "is_clarification": True,
                "is_success": False,
                "is_rejected_input": True,
                "final_rendered_text": MULTI_CUSTOMER_UNSUPPORTED_MESSAGE,
                "fault_reason_codes": ("REJECTED_INPUT", "MULTI_CUSTOMER_UNSUPPORTED"),
            }

        # If plan has steps and no clarification, it is validly planned
        plan = _clear_inherited_customer(plan, state.get("tokenized_question") or "")
        plan = _inject_customer_scope(plan, state.get("token_catalog"))
        expected_cust = None
        cust_mention = plan.interpretation.entities.get("customer")
        if cust_mention and state.get("token_catalog"):
            expected_cust = state["token_catalog"].get_id(cust_mention) or cust_mention

        plan, plant_ask = self._plant_check(plan, expected_cust, state)
        if plant_ask is not None:
            return plant_ask

        period_info = plan.interpretation.entities.get("period", {})
        expected_period = period_info.get("value") if isinstance(period_info, dict) else None

        expected_start = expected_end = None
        if isinstance(period_info, dict):
            has_dates = (_parse_iso_date(period_info.get("start_date")) is not None
                         and _parse_iso_date(period_info.get("end_date")) is not None)
            anchor = None if has_dates or not period_info.get("relative") else self._data_anchor()
            expected_start, expected_end = resolve_expected_period(period_info, anchor)
            if expected_period is None:
                expected_period = period_info.get("relative")

        val_result = PlanValidationResult(is_valid=True, validated_plan=plan)

        return {
            "current_plan": plan,
            "plan_validation_result": val_result,
            "expected_customer_id": expected_cust,
            "expected_period_label": expected_period,
            "expected_period_start": expected_start,
            "expected_period_end": expected_end,
        }

    def _customer_lanes(self, customer_id: str) -> tuple[tuple[str, str], ...] | None:
        """(origin plant, destination) lanes this customer is shipped on (read-only); None when unavailable."""
        try:
            res = self.engine.execute(AnalyticsQueryRequest(
                operation=AnalyticsOperationType.ROUTE_ANALYSIS,
                filters=AnalyticsFilters(customer_ids=(customer_id,)), limit=1000))
        except Exception as exc:
            logger.warning("Plant lookup unavailable: %s", type(exc).__name__)
            return None
        return tuple((lane.origin, lane.destination) for lane in res.route_analyses if lane.origin)

    def _plant_check(self, plan: PlannerPlan, customer_id: str | None,
                     state: HarnessGraphState) -> tuple[PlannerPlan, dict[str, Any] | None]:
        """CHAT-FIX-2: a carrier step without a plant gets the customer's only plant, or one code question.

        Plant cities can also be destinations (advisor F1), so a city counts as the plant only when it is not
        this customer's destination or the question says "from <city>".
        """
        open_steps = [s for s in plan.plan if s.tool in ROUTE_TOOLS and not s.args.get("origin")]
        if not open_steps or not customer_id:
            return plan, None
        lanes = self._customer_lanes(customer_id)
        if lanes is None:  # advisor F2: never fall through to the multi-route system error
            return plan, {
                "is_clarification": True,
                "is_success": True,
                "final_rendered_text": PLANT_LOOKUP_UNAVAILABLE_MESSAGE,
                "fault_reason_codes": ("PLANT_REQUIRED",),
            }
        plants = tuple(sorted({origin for origin, _ in lanes}))
        if not plants:
            return plan, None
        destinations = {destination.casefold() for _, destination in lanes if destination}
        if any(isinstance(s.args.get("destination"), str)
               and s.args["destination"].strip().casefold() in {p.casefold() for p in plants} - destinations
               for s in open_steps):
            return plan, None  # "to their Pune plant": the executor turns that city into the origin
        question = state.get("user_question") or ""
        named = {p for p in plants if re.search(rf"\bfrom\s+{city_pattern(p)}", question, re.I)
                 or (p.casefold() not in destinations and re.search(city_pattern(p), question, re.I))}
        chosen = plants[0] if len(plants) == 1 else (named.pop() if len(named) == 1 else None)
        if chosen is not None:  # the only plant, or the one plant the question names ("... from Pune")
            steps = tuple(replace(s, args={**s.args, "origin": chosen}) if s in open_steps else s
                          for s in plan.plan)
            return replace(plan, plan=steps), None
        context = state.get("session_context")
        if context is not None:
            context.pending_origin_choice = (state["user_question"], plants)
        return plan, {
            "is_clarification": True,
            "is_success": True,
            "final_rendered_text": plant_question(plants),
            "fault_reason_codes": ("PLANT_REQUIRED",),
        }

    def _route_plan_validator(self, state: HarnessGraphState) -> str:
        if state.get("is_clarification") or state.get("is_fallback"):
            return "render"
        val = state.get("plan_validation_result")
        if val and val.is_valid:
            return "executor"
        return "render"

    def _executor_node(self, state: HarnessGraphState) -> dict[str, Any]:
        plan = state["current_plan"]
        turn = state["turn_context"]
        catalog = state["token_catalog"]

        try:
            input_data = PlanExecutionInput(
                plan=plan,
                catalog=catalog,
                turn_context=turn,
                session_context=state.get("session_context"),
            )
            res = self.executor.execute_plan(input_data)
        except Exception as exc:
            logger.error("Executor node error: %s", type(exc).__name__)
            return self._system_fault_update()

        if res.is_success:
            return {"plan_execution_result": res}

        if res.fault_type == "LLM_FAULT":
            retries = state.get("plan_retry_count", 0)
            budget = self.settings.chatbot_plan_retry_budget
            if retries < budget:
                # The re-plan is itself one retry; the rest of the budget bounds planner-internal retries.
                return {
                    "plan_execution_result": res,
                    "executor_feedback": _model_feedback(
                        str(res.error_code or "LLM_FAULT"),
                        res.feedback_for_model,
                        state.get("token_catalog"),
                        max_chars=_MAX_EXECUTOR_FEEDBACK_CHARS,
                        overflow="generic",
                    ),
                    "planner_max_retries": budget - retries - 1,
                }
            return {
                "plan_execution_result": res,
                "is_fallback": True,
                "is_success": False,
                "final_rendered_text": PLAN_RETRY_FALLBACK,
                "fault_reason_codes": ("PLAN_RETRY_EXHAUSTED", "LLM_FAULT"),
            }

        # SYSTEM_FAULT (or an unclassified failure): never shown to or analysed by an LLM.
        logger.error("Executor system fault: %s", res.error_code)
        return self._system_fault_update(res)

    @staticmethod
    def _system_fault_update(res: PlanExecutionResult | None = None) -> dict[str, Any]:
        text = (res.user_fallback_message if res is not None else None) or SYSTEM_ERROR_FALLBACK
        return {
            "plan_execution_result": None,
            "is_fallback": True,
            "is_success": False,
            "final_rendered_text": text,
            "fault_reason_codes": ("SYSTEM_FAULT",),
        }

    def _route_executor(self, state: HarnessGraphState) -> str:
        if state.get("is_fallback"):
            return "render"
        if state.get("executor_feedback"):
            return "planner"
        return "evidence_builder"

    def _evidence_builder_node(self, state: HarnessGraphState) -> dict[str, Any]:
        exec_res = state.get("plan_execution_result")
        turn = state["turn_context"]

        if exec_res is None:
            store = EvidenceStore()
            return {"evidence_store": store}

        try:
            store = self.evidence_builder.build(
                exec_res, turn, token_catalog=state.get("token_catalog"), known_carriers=state.get("known_carriers"))
            return {"evidence_store": store}
        except Exception as exc:
            logger.error("Evidence builder error: %s", type(exc).__name__)
            return {
                "evidence_store": EvidenceStore(),
                "is_fallback": True,
                "final_rendered_text": SYSTEM_ERROR_FALLBACK,
            }

    def _answer_node(self, state: HarnessGraphState) -> dict[str, Any]:
        if state.get("is_fallback"):
            return {}

        store = state.get("evidence_store", EvidenceStore())
        catalog = state["token_catalog"]
        turn = state["turn_context"]
        q = state["tokenized_question"]
        feedback = state.get("answer_feedback")

        req = AnswerGenerationRequest(
            user_question=q,
            evidence_store=store,
            token_catalog=catalog,
            turn_context=turn,
            previous_feedback=feedback,
        )

        try:
            ans_res = self.answer_generator.generate(req)
            return {"answer_result": ans_res}
        except TurnBudgetExceededError:
            return {
                "answer_result": None,
                "is_fallback": True,
                "final_rendered_text": CANNOT_CONFIRM_FALLBACK,
                "fault_reason_codes": ("TURN_BUDGET_EXCEEDED",),
            }
        except Exception as exc:
            logger.error("Answer node error: %s", type(exc).__name__)
            return {
                "answer_result": None,
                "is_fallback": True,
                "final_rendered_text": SYSTEM_ERROR_FALLBACK,
            }

    def _final_verifier_node(self, state: HarnessGraphState) -> dict[str, Any]:
        if state.get("is_fallback"):
            return {}

        catalog_for_feedback = state.get("token_catalog")
        ans = state.get("answer_result")
        if ans is None or not ans.is_success:
            answer_budget = self.settings.chatbot_answer_retry_budget
            used = state.get("answer_retry_count", 0)
            if used >= answer_budget:
                return {
                    "answer_retry_count": answer_budget,
                    "is_fallback": True,
                    "final_rendered_text": CANNOT_CONFIRM_FALLBACK,
                }
            current_retries = used + 1
            return {
                "answer_retry_count": current_retries,
                "answer_feedback": _model_feedback(
                    (ans.error_code if ans else None) or "ANSWER_FAILED",
                    ans.feedback_for_model if ans else "Answer generation failed.",
                    catalog_for_feedback,
                    max_chars=_MAX_ANSWER_FEEDBACK_CHARS,
                    overflow="truncate",
                ),
            }

        store = state.get("evidence_store", EvidenceStore())
        catalog = state["token_catalog"]
        turn = state["turn_context"]

        req = FinalVerificationRequest(
            statements=ans.statements,
            raw_text=ans.raw_text,
            final_text=ans.final_text,
            evidence_store=store,
            token_catalog=catalog,
            turn_context=turn,
            expected_customer_id=state.get("expected_customer_id"),
            expected_period_label=state.get("expected_period_label"),
            expected_period_start=state.get("expected_period_start"),
            expected_period_end=state.get("expected_period_end"),
        )

        v_res = self.final_verifier.verify(req)
        if v_res.is_valid:
            return {
                "final_verification_result": v_res,
                "final_rendered_text": v_res.safe_rendered_text,
                "rendered_text_is_tokenized": True,
                "is_success": True,
            }
        else:
            retries = state.get("answer_retry_count", 0)
            if retries >= self.settings.chatbot_answer_retry_budget:
                return {
                    "final_verification_result": v_res,
                    "answer_retry_count": self.settings.chatbot_answer_retry_budget,
                    "final_rendered_text": v_res.safe_rendered_text,
                    "rendered_text_is_tokenized": True,
                    "is_fallback": True,
                    "is_success": False,
                }
            return {
                "final_verification_result": v_res,
                "answer_retry_count": retries + 1,
                "answer_feedback": _model_feedback(
                    v_res.reason_codes[0] if v_res.reason_codes else "ANSWER_REJECTED",
                    v_res.feedback_for_model,
                    catalog_for_feedback,
                    max_chars=_MAX_ANSWER_FEEDBACK_CHARS,
                    overflow="truncate",
                ),
            }

    def _route_final_verifier(self, state: HarnessGraphState) -> str:
        if state.get("is_fallback") or state.get("is_success"):
            return "render"
        v_res = state.get("final_verification_result")
        if v_res and v_res.is_valid:
            return "render"
        if state.get("answer_retry_count", 0) <= self.settings.chatbot_answer_retry_budget:
            return "answer"
        return "render"

    def _render_node(self, state: HarnessGraphState) -> dict[str, Any]:
        turn = state["turn_context"]
        tool_names: list[str] = []
        if state.get("current_plan"):
            tool_names = [s.tool for s in state["current_plan"].plan]

        reason_codes: list[str] = list(state.get("fault_reason_codes", ()))
        if state.get("final_verification_result"):
            reason_codes += list(state["final_verification_result"].reason_codes)

        status_str = "COMPLETED"
        if state.get("is_fallback"):
            status_str = "FAILED"
        elif state.get("is_rejected_input") or state.get("is_hostile"):
            status_str = "REJECTED"

        audit_record = TurnAuditRecord(
            turn_id=turn.turn_id,
            session_id=getattr(state.get("session_context"), "session_id", None),
            llm_call_count=turn.llm_call_count,
            tool_names=tuple(tool_names),
            plan_retry_count=state.get("plan_retry_count", 0),
            answer_retry_count=state.get("answer_retry_count", 0),
            verifier_reason_codes=tuple(reason_codes),
            token_usage=TokenUsage(turn.prompt_tokens_used, turn.completion_tokens_used, turn.tokens_used),
            status=status_str,
        )
        audit_record = self._write_audit(
            audit_record,
            forbidden_texts=(
                state.get("user_question", ""),
                state.get("tokenized_question", ""),
                *state["token_catalog"].all_names(),
            ),
        )

        update: dict[str, Any] = {"audit_record": audit_record}
        if state.get("rendered_text_is_tokenized"):
            # The only detokenization in the turn: verified text still holds opaque tokens (PRD §16.5).
            update["final_rendered_text"] = detokenize_rendered_text(
                state["final_rendered_text"], state["token_catalog"]
            )
        return update

    def _write_audit(self, record: TurnAuditRecord, *, forbidden_texts: Sequence[str]) -> TurnAuditRecord:
        """Write the record; a privacy violation is replaced by a redacted record, a sink failure degrades the harness.

        The privacy check runs here before the sink so it does not depend on the sink honouring forbidden_texts.
        A sink I/O failure never fails the turn: the verified answer is delivered, only the class name is logged and
        later turns are refused (see run_turn).
        """
        candidate = record
        try:
            for attempt in (0, 1):
                try:
                    validate_audit_record(candidate)
                    assert_privacy_safe(candidate, forbidden_texts)
                    self.audit_sink.record_turn(candidate, forbidden_texts=forbidden_texts)
                    return candidate
                except AuditPrivacyViolationError:
                    if attempt == 1:
                        break
                    logger.error("Audit record rejected by the privacy check; writing a redacted record")
                    candidate = replace(
                        record,
                        turn_id="redacted-" + hashlib.sha256(str(record.turn_id).encode("utf-8")).hexdigest()[:16],
                        session_id=None,
                        tool_names=(),
                        verifier_reason_codes=("AUDIT_REDACTED",),
                        status=record.status if record.status in AUDIT_STATUSES else "FAILED",
                    )
            validate_audit_record(candidate)
            self.audit_sink.record_turn(candidate)
        except (AuditSinkError, OSError) as exc:
            logger.error("Audit write failed: %s", type(exc).__name__)
            self._audit_degraded = True
        return candidate

    def _invoke_isolated(self, initial_state: HarnessGraphState, limit: int) -> HarnessGraphState:
        """Run the graph with LangSmith tracing explicitly off and no inherited run tree."""
        with run_helpers.tracing_context(enabled=False, parent=False):
            return self._graph.invoke(initial_state, config={"recursion_limit": limit})

    # --- Public API ---

    def run_turn(self, request: HarnessRequest) -> HarnessResponse:
        """Execute a full conversational turn through the compiled LangGraph harness."""
        _assert_tracing_disabled()
        if self._audit_degraded:
            # Fail closed: no tokenization, no LLM call, nothing charged; the in-memory record is not written.
            return HarnessResponse(
                rendered_text=AUDIT_UNAVAILABLE_MESSAGE,
                is_success=False,
                is_fallback=True,
                audit_record=TurnAuditRecord(
                    turn_id=request.turn_id,
                    session_id=getattr(request.session_context, "session_id", None),
                    verifier_reason_codes=("AUDIT_SINK_UNAVAILABLE",),
                    status="FAILED",
                ),
                audit_persisted=False,
            )
        catalog = request.token_catalog or TokenCatalog()
        turn_context = TurnContext(
            turn_id=request.turn_id,
            max_llm_calls=self.settings.chatbot_max_llm_calls_per_turn,
            max_tool_steps=self.settings.chatbot_max_tool_steps_per_turn,
        )

        known_customers = request.known_customers
        if known_customers is None:
            try:
                from supply_chain_analytics.chatbot.contracts import AnalyticsQueryRequest
                res = self.engine.execute(AnalyticsQueryRequest(
                    operation=AnalyticsOperationType.ENTITY_LOOKUP,
                    entity_type="customer",
                    query_text="",
                    limit=1000,
                ))
                known_customers = {
                    str(item.supporting_evidence.cohort_info["entity_id"]): str(item.supporting_evidence.cohort_info["entity_name"])
                    for item in res.items
                    if item.supporting_evidence and "entity_id" in item.supporting_evidence.cohort_info
                }
            except Exception:
                known_customers = {}

        known_carriers = request.known_carriers
        if known_carriers is None:
            try:
                from supply_chain_analytics.chatbot.contracts import AnalyticsQueryRequest
                res = self.engine.execute(AnalyticsQueryRequest(
                    operation=AnalyticsOperationType.ENTITY_LOOKUP,
                    entity_type="carrier",
                    query_text="",
                    limit=1000,
                ))
                known_carriers = {
                    str(item.supporting_evidence.cohort_info["entity_id"]): str(item.supporting_evidence.cohort_info["entity_name"])
                    for item in res.items
                    if item.supporting_evidence and "entity_id" in item.supporting_evidence.cohort_info
                }
            except Exception:
                known_carriers = {}

        # CHAT-FIX-1: customer mentions without the exact catalog name are resolved here, in code.
        user_question = request.user_question
        context = request.session_context
        pending_origin = getattr(context, "pending_origin_choice", None)
        if pending_origin is not None:
            context.pending_origin_choice = None
            original, plants = pending_origin
            plant = match_plant_reply(user_question, plants)
            if plant is not None:
                user_question = f"{original} from {plant}"
        pending = getattr(context, "pending_customer_choice", None)
        if pending is not None:
            context.pending_customer_choice = None
            original, phrase, candidates = pending
            chosen = match_reply_to_candidates(user_question, candidates, known_customers)
            if chosen is not None:
                user_question = original.replace(phrase, known_customers[chosen], 1)
        exact = any(re.search(rf"\b{re.escape(name.strip())}\b", user_question, re.IGNORECASE)
                    for name in known_customers.values() if name.strip())
        if not exact:
            mention = match_customer_mention(user_question, known_customers)
            if len(mention.customer_ids) == 1 and not mention.fuzzy:
                user_question = user_question.replace(mention.phrase, known_customers[mention.customer_ids[0]], 1)
            elif mention.customer_ids and (mention.fuzzy or (len(mention.customer_ids) > 1 and not mention.explicit)):
                if len(mention.customer_ids) <= MAX_CANDIDATES:
                    context.pending_customer_choice = (user_question, mention.phrase, mention.customer_ids)
                record = self._write_audit(
                    TurnAuditRecord(
                        turn_id=turn_context.turn_id,
                        session_id=getattr(context, "session_id", None),
                        llm_call_count=0,
                        verifier_reason_codes=("CUSTOMER_CANDIDATES",),
                        token_usage=TokenUsage(0, 0, 0),
                        status="COMPLETED",
                    ),
                    forbidden_texts=(request.user_question, *known_customers.values()),
                )
                return HarnessResponse(
                    rendered_text=candidates_message(mention.phrase, mention.customer_ids, known_customers,
                                                     fuzzy=mention.fuzzy),
                    is_success=False,
                    is_clarification=True,
                    audit_record=record,
                    llm_call_count=0,
                    token_usage_known=True,
                    tokens_used=0,
                    audit_persisted=not self._audit_degraded,
                )

        # Tokenize entities locally before any prompt
        tokenized_q = tokenize_entities(
            user_question,
            catalog=catalog,
            known_customers=known_customers,
            known_carriers=known_carriers,
        )

        initial_state: HarnessGraphState = {
            "turn_id": request.turn_id,
            "user_question": user_question,
            "tokenized_question": tokenized_q,
            "token_catalog": catalog,
            "known_carriers": known_carriers,
            "session_context": request.session_context,
            "turn_context": turn_context,
            "plan_retry_count": 0,
            "answer_retry_count": 0,
            "is_clarification": False,
            "is_hostile": False,
            "is_fallback": False,
            "is_success": False,
        }

        # Invoke the compiled LangGraph state machine in a fresh context so no ambient tracer or callback applies.
        limit = _graph_recursion_limit(self.settings)
        try:
            final_state = contextvars.Context().run(self._invoke_isolated, initial_state, limit)
        except GraphRecursionError:
            logger.error("Graph step limit reached")
            record = self._write_audit(
                TurnAuditRecord(
                    turn_id=turn_context.turn_id,
                    session_id=getattr(request.session_context, "session_id", None),
                    llm_call_count=turn_context.llm_call_count,
                    verifier_reason_codes=("GRAPH_STEP_LIMIT",),
                    token_usage=TokenUsage(
                        turn_context.prompt_tokens_used, turn_context.completion_tokens_used, turn_context.tokens_used
                    ),
                    status="FAILED",
                ),
                forbidden_texts=(request.user_question, tokenized_q, *catalog.all_names()),
            )
            return HarnessResponse(
                rendered_text=CANNOT_CONFIRM_FALLBACK,
                is_success=False,
                is_fallback=True,
                audit_record=record,
                llm_call_count=turn_context.llm_call_count,
                token_usage_known=turn_context.usage_known,
                tokens_used=turn_context.tokens_used,
                audit_persisted=not self._audit_degraded,
            )

        return HarnessResponse(
            rendered_text=final_state.get("final_rendered_text", CANNOT_CONFIRM_FALLBACK),
            is_success=final_state.get("is_success", False),
            is_clarification=final_state.get("is_clarification", False),
            is_fallback=final_state.get("is_fallback", False),
            plan_retries_used=final_state.get("plan_retry_count", 0),
            answer_retries_used=final_state.get("answer_retry_count", 0),
            audit_record=final_state.get("audit_record"),
            llm_call_count=turn_context.llm_call_count,
            token_usage_known=turn_context.usage_known,
            tokens_used=turn_context.tokens_used,
            audit_persisted=not self._audit_degraded,
        )
