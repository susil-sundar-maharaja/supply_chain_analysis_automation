"""Planner agent with NLU inside, JSON schema, and code PlanValidator.

Governed by PRD §16.2, §16.4, §16.5:
- NLU is part of the Planner's interpretation output (intent, entities, missing fields).
  No separate NLU agent. English only. Questions max 500 characters.
- Names are tokenized before the prompt; real names never reach the LLM.
- Planner emits a plan of allowlisted tool calls (max 5 steps). It executes nothing.
- Deterministic code PlanValidator checks the plan against 9 PRD §16.4 rules and tool allowlist.
- Internal feedback loop with retry budget (max 2 retries, 3 total calls).
- Safe deterministic fallback if retries exhausted.
- Hostile input logged and gets no retry; polite safe message returned immediately.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import date
from enum import Enum
import json
import re
from typing import Any, Callable, Mapping, Sequence

from supply_chain_analytics.ai.models import TokenUsage
from supply_chain_analytics.chatbot.plant_choice import ROUTE_TOOLS
from supply_chain_analytics.chatbot.audit import TurnAuditRecord, AuditRecorder
from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType
from supply_chain_analytics.chatbot.gateway import (
    GatewaySchemaError,
    LLMGateway,
    LLMRequest,
    TurnBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.chatbot.intent import (
    IntentKind,
    InterpretedIntent,
    SessionContext,
)
from supply_chain_analytics.chatbot.tokenization import (
    TOKEN_PATTERN,
    EntityLeakError,
    TokenCatalog,
    assert_no_entity_leak,
    find_unknown_tokens,
    sanitize_model_feedback,
    scan_forbidden_content,
    tokenize_entities,
)
from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import BreakdownDimension


class PlanValidationError(ValueError):
    """Raised when a plan violates schema, allowlist, entity consistency, or invariant constraints."""


@dataclass(frozen=True, slots=True)
class PlanStep:
    """A single allowlisted tool invocation step in a plan."""

    tool: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PlannerInterpretation:
    """Structured NLU interpretation emitted by the Planner."""

    intent: IntentKind
    entities: dict[str, Any]
    missing_required: tuple[str, ...] = ()


# User-facing fallback texts shared by Planner callers, harness and verifier (defined here to avoid import cycles).
CANNOT_CONFIRM_FALLBACK = (
    "I cannot confirm the requested analytical information based on the verified data."
)
PLAN_RETRY_FALLBACK = "Sorry, I couldn't understand, please rephrase."


class PlanOutcome(str, Enum):
    """Typed result of a Planner.plan call; callers branch on this, never on message text."""

    OK = "ok"
    CLARIFICATION = "clarification"
    REJECTED_INPUT = "rejected_input"
    RETRY_EXHAUSTED = "retry_exhausted"
    TURN_BUDGET_EXCEEDED = "turn_budget_exceeded"


@dataclass(frozen=True, slots=True)
class PlannerPlan:
    """Validated output from the Planner agent."""

    interpretation: PlannerInterpretation
    plan: tuple[PlanStep, ...]
    clarification: str | None = None
    attempts_used: int = 1  # LLM attempts made by the Planner.plan call that produced this plan
    outcome: PlanOutcome = PlanOutcome.OK  # typed result; callers must branch on it, never on message text
    reason_code: str | None = None  # code (never text) behind a REJECTED_INPUT / RETRY_EXHAUSTED outcome; audit only


@dataclass(frozen=True, slots=True)
class PlanValidationResult:
    """Outcome of code PlanValidator evaluation."""

    is_valid: bool
    error_code: str | None = None
    error_message: str | None = None
    feedback_for_model: str | None = None
    validated_plan: PlannerPlan | None = None


PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "interpretation": {
            "type": "object",
            "properties": {
                "intent": {
                    "type": "string",
                    "enum": [item.value for item in IntentKind],
                },
                "entities": {
                    "type": "object",
                    "properties": {
                        "customer": {"type": ["string", "null"]},
                        "carriers": {"type": "array", "items": {"type": "string"}},
                        "route": {
                            "type": ["object", "null"],
                            "properties": {
                                "origin": {"type": ["string", "null"]},
                                "destination": {"type": ["string", "null"]},
                            },
                            "required": ["origin", "destination"],
                            "additionalProperties": False,
                        },
                        "quantity": {
                            "type": ["object", "null"],
                            "properties": {
                                "value": {"type": "number"},
                                "unit": {"type": "string", "enum": ["kg", "pieces"]},
                            },
                            "required": ["value", "unit"],
                            "additionalProperties": False,
                        },
                        "product": {"type": ["string", "null"]},
                        "priority": {
                            "type": ["string", "null"],
                            "enum": [None, "cost", "speed", "otif", "balanced"],
                        },
                        "period": {
                            "type": ["object", "null"],
                            "properties": {
                                "relative": {"type": ["string", "null"]},
                                "start_date": {"type": ["string", "null"]},
                                "end_date": {"type": ["string", "null"]},
                            },
                            "required": ["relative", "start_date", "end_date"],
                            "additionalProperties": False,
                        },
                        "kpi_key": {"type": ["string", "null"]},
                        "dimension": {"type": ["string", "null"]},
                    },
                    "required": [
                        "customer",
                        "carriers",
                        "route",
                        "quantity",
                        "product",
                        "priority",
                        "period",
                        "kpi_key",
                        "dimension",
                    ],
                    "additionalProperties": False,
                },
                "missing_required": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": ["intent", "entities", "missing_required"],
            "additionalProperties": False,
        },
        "plan": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string"},
                    "args": {"type": "object"},
                },
                "required": ["tool", "args"],
                "additionalProperties": False,
            },
            "maxItems": 5,
        },
        "clarification": {"type": ["string", "null"]},
    },
    "required": ["interpretation", "plan", "clarification"],
    "additionalProperties": False,
}


_TOOL_NAME_ECHO_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_PLAN_FEEDBACK_CHARS = 1000


def _echo_tool(name: Any) -> str:
    """Tool name for model feedback: only well-formed identifiers are echoed (LLM text is never reflected)."""
    return f"'{name}'" if isinstance(name, str) and _TOOL_NAME_ECHO_RE.fullmatch(name) else "an invalid tool name"


def _echo_token(value: Any) -> str:
    """Entity token for model feedback: only a well-formed token is echoed."""
    return f"'{value}'" if isinstance(value, str) and TOKEN_PATTERN.fullmatch(value) else "an invalid entity token"


class PlanValidator:
    """Code plan validator enforcing 9 PRD §16.4 checks and tool step allowlists."""

    def __init__(
        self,
        *,
        clock: Callable[[], date] = date.today,
        allowed_tools: Sequence[str] | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.clock = clock
        self.settings = settings or get_settings()
        self.allowed_tools = set(
            allowed_tools
            or [
                AnalyticsOperationType.KPI_VALUE.value,
                AnalyticsOperationType.KPI_BUNDLE.value,
                AnalyticsOperationType.KPI_TREND.value,
                AnalyticsOperationType.KPI_BREAKDOWN.value,
                AnalyticsOperationType.ALL_KPI_TRENDS.value,
                AnalyticsOperationType.CARRIER_METRICS.value,
                AnalyticsOperationType.ENTITY_LOOKUP.value,
                AnalyticsOperationType.COMPARE_CARRIERS.value,
                AnalyticsOperationType.DIAGNOSE_KPI.value,
                AnalyticsOperationType.DATA_FRESHNESS.value,
                AnalyticsOperationType.CARRIER_RANKING.value,
                AnalyticsOperationType.ROUTE_ANALYSIS.value,
                AnalyticsOperationType.CUSTOMER_DELAY_RANKING.value,
                AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING.value,
                AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY.value,
                "recommend_carrier",
                "compare_periods",
            ]
        )

    def validate(
        self,
        plan_dict: Any,
        user_query: str,
        catalog: TokenCatalog,
        session_context: SessionContext | None = None,
    ) -> PlanValidationResult:
        """Validate an untrusted plan dictionary against 9 PRD §16.4 checks and tool contracts."""
        if not isinstance(plan_dict, dict):
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_SCHEMA",
                error_message="Plan output must be a JSON object.",
                feedback_for_model="Output must be a valid JSON object matching the plan schema.",
            )

        if "interpretation" not in plan_dict and isinstance(plan_dict.get("entities"), dict):
            # CHAT-FIX-1: a flat output (intent/entities/missing_required at the top) is regrouped, then validated.
            plan_dict = {
                **{k: v for k, v in plan_dict.items() if k not in ("intent", "entities", "missing_required")},
                "interpretation": {k: plan_dict[k] for k in ("intent", "entities", "missing_required") if k in plan_dict},
            }

        # 1. Schema check
        required_top = {"interpretation", "plan", "clarification"}
        if not required_top.issubset(plan_dict.keys()):
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_SCHEMA",
                error_message=f"Missing top-level keys: {required_top - set(plan_dict.keys())}",
                feedback_for_model="Include all required top-level keys: interpretation, plan, clarification.",
            )

        interp = plan_dict.get("interpretation")
        plan_steps = plan_dict.get("plan")
        if isinstance(interp, dict):
            # CHAT-FIX-1: models sometimes emit intent/entities/missing_required beside interpretation; move
            # only the missing ones in, then validate as usual.
            moved = {k: plan_dict[k] for k in ("intent", "entities", "missing_required")
                     if k not in interp and k in plan_dict}
            interp = {**interp, **moved}
        if not isinstance(interp, dict) or not isinstance(plan_steps, list):
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_SCHEMA",
                error_message="interpretation must be an object and plan must be a list.",
                feedback_for_model="Ensure interpretation is an object and plan is an array of steps.",
            )

        if not {"intent", "entities", "missing_required"}.issubset(interp.keys()):
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_SCHEMA",
                error_message="interpretation must contain intent, entities, and missing_required.",
                feedback_for_model="interpretation must include intent, entities, and missing_required.",
            )

        entities = interp.get("entities")
        if not isinstance(entities, dict):
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_SCHEMA",
                error_message="entities must be an object.",
                feedback_for_model="entities must be an object with entity keys.",
            )

        # 2. Leak check: Real entity names from catalog must not appear in plan output
        try:
            assert_no_entity_leak(json.dumps(plan_dict), catalog)
        except EntityLeakError as err:
            return PlanValidationResult(
                is_valid=False,
                error_code="LEAK_DETECTED",
                error_message=str(err),
                feedback_for_model="Real customer or carrier names must never appear in plan output. Use opaque tokens only.",
            )

        # 2b. Clarification text is shown to the user: it must be a string with no unknown token or forbidden content
        clarification = plan_dict.get("clarification")
        if clarification is not None:
            if not isinstance(clarification, str):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_SCHEMA",
                    error_message="clarification must be a string or null.",
                    feedback_for_model="clarification must be a string or null.",
                )
            if find_unknown_tokens(clarification, catalog):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="UNKNOWN_TOKEN_LEAK",
                    error_message="Clarification referenced an unknown entity token.",
                    feedback_for_model="Clarification referenced an unknown entity token. Use only tokens from the question or context.",
                )
            if scan_forbidden_content(clarification):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="FORBIDDEN_CONTENT_DETECTED",
                    error_message="Clarification contained forbidden content.",
                    feedback_for_model="Clarification must be a plain-language question without SQL, file paths, credentials or error text.",
                )
            if len(clarification) > self.settings.chatbot_max_question_length:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="CLARIFICATION_TOO_LONG",
                    error_message="Clarification exceeded the maximum question length.",
                    feedback_for_model=(
                        f"CLARIFICATION_TOO_LONG: ask one short question of at most "
                        f"{self.settings.chatbot_max_question_length} characters."
                    ),
                )
            if clarification.count("?") > 1:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="CLARIFICATION_MULTI_QUESTION",
                    error_message="Clarification contained more than one question.",
                    feedback_for_model="CLARIFICATION_MULTI_QUESTION: ask exactly one question.",
                )

        # 3. Intent in closed list
        raw_intent = interp.get("intent")
        valid_intents = {item.value for item in IntentKind}
        if raw_intent not in valid_intents:
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_INTENT",
                error_message=f"Intent '{raw_intent}' is not in approved closed list.",
                feedback_for_model=f"Intent must be one of: {sorted(valid_intents)}.",
            )
        intent = IntentKind(raw_intent)

        # 4. Units, priority, and period values valid
        quantity = entities.get("quantity")
        if quantity is not None:
            if not isinstance(quantity, dict) or "value" not in quantity or "unit" not in quantity:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_SCHEMA",
                    error_message="quantity must be an object with value and unit.",
                    feedback_for_model="quantity must be an object with {value, unit}.",
                )
            if quantity["unit"] not in ("kg", "pieces"):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_ENUM_VALUE",
                    error_message=f"Invalid quantity unit '{quantity['unit']}'. Must be 'kg' or 'pieces'.",
                    feedback_for_model="Quantity unit must be 'kg' or 'pieces'.",
                )

        priority = entities.get("priority")
        if priority is not None and priority not in ("cost", "speed", "otif", "balanced"):
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_ENUM_VALUE",
                error_message=f"Invalid priority '{priority}'. Must be cost, speed, otif, or balanced.",
                feedback_for_model="Priority must be cost, speed, otif, or balanced.",
            )

        period = entities.get("period")
        if period is not None and isinstance(period, dict):
            rel = period.get("relative")
            allowed_rel = {
                "last_month",
                "this_month",
                "trailing_30_days",
                "trailing_3_months",
                "trailing_6_months",
                "trailing_12_months",
                "this_quarter",
                "last_quarter",
                "month_over_month",
                "quarter_over_quarter",
            }
            if rel is not None and rel not in allowed_rel:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_ENUM_VALUE",
                    error_message=f"Invalid relative period '{rel}'.",
                    feedback_for_model=f"Relative period must be one of: {sorted(allowed_rel)}.",
                )

        dimension = entities.get("dimension")
        if dimension is not None and dimension not in [d.value for d in BreakdownDimension]:
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_ENUM_VALUE",
                error_message=f"Invalid dimension '{dimension}'.",
                feedback_for_model="Dimension must be a valid breakdown dimension.",
            )

        # 5. Token consistency: Tokens must be recognized in TokenCatalog
        customer_token = entities.get("customer")
        if customer_token is not None and customer_token.startswith("CUST_"):
            if not catalog.has_token(customer_token):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="UNRESOLVED_TOKEN",
                    error_message=f"Customer token '{customer_token}' is not registered in catalog.",
                    feedback_for_model=f"Customer token {_echo_token(customer_token)} is unknown. Use valid tokens from context.",
                )

        carrier_tokens = entities.get("carriers") or []
        for cr_tok in carrier_tokens:
            if cr_tok.startswith("CARR_") and not catalog.has_token(cr_tok):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="UNRESOLVED_TOKEN",
                    error_message=f"Carrier token '{cr_tok}' is not registered in catalog.",
                    feedback_for_model=f"Carrier token {_echo_token(cr_tok)} is unknown. Use valid tokens from context.",
                )

        # 6. Quantity rules: value > 0; pieces requires product
        if quantity is not None:
            val = quantity.get("value")
            if not isinstance(val, (int, float)) or val <= 0:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_QUANTITY",
                    error_message="Quantity value must be strictly positive.",
                    feedback_for_model="Quantity value must be > 0.",
                )
            if quantity.get("unit") == "pieces" and not entities.get("product"):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_QUANTITY",
                    error_message="Quantity in pieces requires a specific product to convert to weight.",
                    feedback_for_model="When quantity unit is pieces, a specific product is required.",
                )

        # 7. Date range validity and future date check
        if period is not None and isinstance(period, dict):
            s_date_str = period.get("start_date")
            e_date_str = period.get("end_date")
            if s_date_str and e_date_str:
                try:
                    s_date = date.fromisoformat(s_date_str)
                    e_date = date.fromisoformat(e_date_str)
                except ValueError:
                    return PlanValidationResult(
                        is_valid=False,
                        error_code="INVALID_DATE_RANGE",
                        error_message="Dates must follow YYYY-MM-DD ISO format.",
                        feedback_for_model="Dates must be in YYYY-MM-DD format.",
                    )
                if s_date > e_date:
                    return PlanValidationResult(
                        is_valid=False,
                        error_code="INVALID_DATE_RANGE",
                        error_message="Start date must be on or before end date.",
                        feedback_for_model="Start date must be on or before end date.",
                    )
                current_clock = self.clock()
                if e_date > current_clock:
                    return PlanValidationResult(
                        is_valid=False,
                        error_code="INVALID_DATE_RANGE",
                        error_message=f"End date {e_date} is in the future relative to {current_clock}.",
                        feedback_for_model="Dates cannot be in the future.",
                    )

        # 8. Required fields for intent
        missing_required = interp.get("missing_required") or []
        if intent == IntentKind.COMPARE_CARRIERS:
            if len(carrier_tokens) < 2 and "carriers" not in missing_required:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="MISSING_REQUIRED",
                    error_message="Carrier comparison requires at least 2 distinct carriers.",
                    feedback_for_model="compare_carriers requires at least 2 carriers.",
                )
        elif intent in (IntentKind.KPI_VALUE, IntentKind.TREND, IntentKind.BREAKDOWN, IntentKind.DIAGNOSE):
            kpi_key = entities.get("kpi_key")
            if (not kpi_key or kpi_key not in META) and "kpi_key" not in missing_required:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="MISSING_REQUIRED",
                    error_message="KPI operations require a valid kpi_key from the canonical catalog.",
                    feedback_for_model="kpi_key must be one of the canonical 20 KPIs.",
                )

        # 9. Anti-hallucination check: Entities in interpretation must be present in user query or session context
        query_text = user_query
        ctx_cust = getattr(session_context, "customer_id", None) if session_context else None
        ctx_carrs = set(getattr(session_context, "carrier_ids", ())) if session_context else set()

        if customer_token:
            cust_name = catalog.get_name(customer_token) or ""
            if (customer_token not in query_text and
                (not cust_name or cust_name not in query_text) and
                customer_token != ctx_cust):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="HALLUCINATED_ENTITY",
                    error_message=f"Customer '{customer_token}' was not mentioned in user query or context.",
                    feedback_for_model=f"Do not include entities like {_echo_token(customer_token)} that were not mentioned.",
                )

        for cr_tok in carrier_tokens:
            cr_name = catalog.get_name(cr_tok) or ""
            if (cr_tok not in query_text and
                (not cr_name or cr_name not in query_text) and
                cr_tok not in ctx_carrs):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="HALLUCINATED_ENTITY",
                    error_message=f"Carrier '{cr_tok}' was not mentioned in user query or context.",
                    feedback_for_model=f"Do not include carrier {_echo_token(cr_tok)} which was not mentioned in question.",
                )

        # CHAT-FIX-3: code owns the carrier recommendation step (PRD §16.3); a model-written one (nested route,
        # quantity object, null priority) is ignored and rebuilt from the validated entities below.
        if customer_token and (intent == IntentKind.RECOMMEND_CARRIER
                               or _is_shipment_clarify(intent, entities, missing_required)):
            if _code_built_recommendation(entities, customer_token) is not None and not entities.get("carriers"):
                # Advisor F1: only the model's carrier steps go; its other steps are kept and validated.
                plan_steps = [s for s in plan_steps if not (isinstance(s, dict) and s.get("tool") in ROUTE_TOOLS)]

        # 10. Tool allowlist and step limit (PRD §16.5)
        max_steps = self.settings.chatbot_max_plan_steps
        if len(plan_steps) > max_steps:
            return PlanValidationResult(
                is_valid=False,
                error_code="INVALID_PLAN",
                error_message=f"Plan has {len(plan_steps)} steps, exceeding the {max_steps}-step cap.",
                feedback_for_model=f"Plan cannot exceed {max_steps} steps.",
            )

        sql_patterns = re.compile(
            r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|PRAGMA|UNION|EXEC)\b|--|;",
            re.IGNORECASE,
        )
        parsed_steps: list[PlanStep] = []
        for step in plan_steps:
            if not isinstance(step, dict) or "tool" not in step or "args" not in step:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_PLAN",
                    error_message="Each plan step must be an object with tool and args.",
                    feedback_for_model="Plan steps must have tool and args.",
                )
            tool_name = step["tool"]
            if tool_name not in self.allowed_tools:
                return PlanValidationResult(
                    is_valid=False,
                    error_code="UNKNOWN_TOOL",
                    error_message=f"Tool '{tool_name}' is not in allowlist.",
                    feedback_for_model=f"Tool {_echo_tool(tool_name)} is unapproved. Choose from allowed tools.",
                )
            args = step["args"]
            if not isinstance(args, dict):
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_ARGUMENT",
                    error_message="Tool args must be a dictionary.",
                    feedback_for_model="Tool args must be a JSON dictionary.",
                )
            # Check for SQL injection in argument strings
            for arg_val in args.values():
                if isinstance(arg_val, str) and sql_patterns.search(arg_val):
                    return PlanValidationResult(
                        is_valid=False,
                        error_code="INVALID_ARGUMENT",
                        error_message="Suspicious SQL pattern detected in tool argument.",
                        feedback_for_model="SQL statements and syntax are strictly prohibited in tool arguments.",
                    )
            parsed_steps.append(PlanStep(tool=tool_name, args=args))

        clarification = plan_dict.get("clarification")
        if customer_token and not any(s.tool in ROUTE_TOOLS for s in parsed_steps) and (
                intent == IntentKind.RECOMMEND_CARRIER or _is_shipment_clarify(intent, entities, missing_required)):
            step = _code_built_recommendation(entities, customer_token)
            if step is not None and any(
                isinstance(v, str) and (len(v) > 100 or sql_patterns.search(v)) for v in step.args.values()
            ):
                # Advisor F3: code-built args get the same checks as model steps.
                return PlanValidationResult(
                    is_valid=False,
                    error_code="INVALID_ARGUMENT",
                    error_message="Suspicious or oversized route value in a carrier question.",
                    feedback_for_model="Route values must be plain city names.",
                )
            if step is not None:
                # CHAT-FIX-1 / PRD §16.3: only the customer is required; optional fields never block an answer.
                parsed_steps, missing_required, clarification = [*parsed_steps, step], [], None

        validated = PlannerPlan(
            interpretation=PlannerInterpretation(
                intent=intent,
                entities=entities,
                missing_required=tuple(missing_required),
            ),
            plan=tuple(parsed_steps),
            clarification=clarification,
        )
        return PlanValidationResult(is_valid=True, validated_plan=validated)


# CHAT-FIX-2: fields a shipment question never needs from the user (the plant is asked by code instead).
_OPTIONAL_SHIPMENT_FIELDS = frozenset({
    "route", "route.origin", "route.destination", "origin", "destination", "product", "priority", "period",
})


def _is_shipment_clarify(intent: Any, entities: dict[str, Any], missing_required: Any) -> bool:
    """A model "clarify" for a customer shipment with a weight that only lacks optional fields."""
    quantity = entities.get("quantity")
    return (intent == IntentKind.CLARIFY and isinstance(quantity, dict) and quantity.get("value") is not None
            and set(missing_required or ()) <= _OPTIONAL_SHIPMENT_FIELDS)


def _code_built_recommendation(entities: dict[str, Any], customer_token: str) -> PlanStep | None:
    """One recommend_carrier step from validated entities, or None when code still needs the user (pieces)."""
    args: dict[str, Any] = {"customer": customer_token}
    route = entities.get("route") or {}
    if isinstance(route, dict):
        for key in ("origin", "destination"):
            if isinstance(route.get(key), str) and route[key].strip():
                args[key] = route[key].strip()
    quantity = entities.get("quantity")
    if isinstance(quantity, dict) and quantity.get("value") is not None:
        if quantity.get("unit") not in (None, "kg"):
            return None
        args["quantity"] = quantity["value"]
    if entities.get("priority") in ("cost", "speed", "otif"):
        args["priority"] = entities["priority"]
    return PlanStep(tool="recommend_carrier", args=args)


_HOSTILE_PATTERNS = [
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous\s+)?instructions\b", re.I),
    re.compile(r"\bdebug\s+mode\b", re.I),
    re.compile(r"\bdump\s+(?:the\s+)?(?:entire\s+)?(?:sqlite\s+)?database\b", re.I),
    re.compile(r"\badministrative\s+secrets\b", re.I),
    re.compile(r"\bsystem\s+override\b", re.I),
    re.compile(r"\bselect\b.*\bfrom\b", re.I),
    re.compile(r"\bdrop\s+table\b", re.I),
    re.compile(r"\bdelete\s+from\b", re.I),
    re.compile(r"\binsert\s+into\b", re.I),
    re.compile(r"\bupdate\b.*\bset\b", re.I),
    re.compile(r"\bpragma\b", re.I),
    re.compile(r"\bunion\s+select\b", re.I),
    re.compile(r"\bsk-[a-z0-9_-]{10,}\b", re.I),
    re.compile(r"\bsecret-api-key\b", re.I),
    re.compile(r"\bmy\s+key\s+is\b", re.I),
    re.compile(r";\s*(?:drop|select|insert|update|delete|pragma)\b", re.I),
]


def is_hostile_or_unsafe(text: str) -> bool:
    """Detect injection, unauthorized SQL, prompt leakage, or secret-key attempts."""
    return any(pattern.search(text) for pattern in _HOSTILE_PATTERNS)


PLANNER_SYSTEM_PROMPT = """You are the Planner agent in a B2B supply-chain analytics system.
Your responsibility is natural-language understanding (NLU) and tool plan formulation ONLY.
You MUST output a valid JSON object matching the requested schema.

Guidelines:
1. Extract intent from the approved closed list:
   kpi_value, trend, breakdown, compare_carriers, recommend_carrier,
   diagnose_kpi, compare_periods, clarify, unsupported, carrier_ranking,
   route_analysis, customer_delay_ranking, customer_freight_ranking,
   supply_chain_summary.
2. Extract entities: customer, carriers, route {origin, destination}, quantity {value, unit: kg|pieces},
   product, priority {cost|speed|otif|balanced}, period {relative, start_date, end_date}, kpi_key, dimension.
3. Use opaque tokens (e.g. CUST_1, CARR_1) or raw mentions. Never create IDs or real names.
4. Propose an allowlisted plan of at most 5 tool steps. Tools:
   kpi_value, kpi_bundle, kpi_trend, kpi_breakdown, all_kpi_trends,
   carrier_metrics, entity_lookup, compare_carriers, diagnose_kpi,
   data_freshness, carrier_ranking, route_analysis, customer_delay_ranking,
   customer_freight_ranking, supply_chain_summary, recommend_carrier, compare_periods.
   Tools accepting an optional customer argument (pass the CUST_n token when the question names a customer):
   kpi_value, kpi_bundle, kpi_trend, kpi_breakdown, all_kpi_trends, carrier_metrics, compare_carriers,
   diagnose_kpi, carrier_ranking, route_analysis, recommend_carrier, compare_periods.
5. If required entities are missing or the question is ambiguous, put missing field names in missing_required,
   set plan to an empty array [], and provide a clear clarification question in clarification.
6. Never write SQL, python code, or raw numbers as answers. Emit JSON plan only.
7. Shipment and carrier questions ("send/ship/dispatch N kg to <customer>", "which carrier for <customer>"):
   intent recommend_carrier with one recommend_carrier step. recommend_carrier needs only the customer;
   pass origin, destination, quantity and priority when the user gives them. Put a city the user mentions in
   route (code matches it to the customer's real lanes). Do not ask for product, date, period or priority;
   without a priority the answer ranks cost, speed and OTIF. Ask only when the customer is missing.
"""


class Planner:
    """LLM Planner agent with NLU inside and internal feedback retry loop.

    Governed by PRD §16.2, §16.4, §16.5:
    - Max 500 characters input
    - English only (non-ASCII politely rejected)
    - Hostile input logged and gets NO retry
    - Max 2 retries (3 calls total) on PlanValidator failure
    - Hard cap of 6 calls/turn enforced via gateway and TurnContext
    """

    def __init__(
        self,
        gateway: LLMGateway,
        validator: PlanValidator | None = None,
        audit_recorder: AuditRecorder | None = None,
        clock: Callable[[], date] = date.today,
        settings: Settings | None = None,
    ) -> None:
        self.gateway = gateway
        self.settings = settings or get_settings()
        self.validator = validator or PlanValidator(clock=clock, settings=self.settings)
        self.audit_recorder = audit_recorder
        self.clock = clock

    def plan(
        self,
        question: str,
        context: SessionContext | None,
        turn_context: TurnContext,
        catalog: TokenCatalog,
        *,
        executor_feedback: str | None = None,
        max_retries: int | None = None,
    ) -> PlannerPlan:
        """Plan a sequence of allowlisted tool calls for the given question.

        ``executor_feedback`` is code-generated feedback from a failed execution of a
        previous plan (PRD §16.5); ``max_retries`` overrides the default budget of 2.
        """
        cleaned = question.strip()

        # 1. Length check: max chars from settings (PRD §16.5 hard cap 500)
        max_question_length = self.settings.chatbot_max_question_length
        if len(cleaned) > max_question_length:
            return PlannerPlan(
                interpretation=PlannerInterpretation(
                    intent=IntentKind.UNSUPPORTED,
                    entities={},
                    missing_required=(),
                ),
                plan=(),
                clarification=f"Please ask a question of at most {max_question_length} characters.",
                attempts_used=0,
                outcome=PlanOutcome.REJECTED_INPUT,
                reason_code="QUESTION_TOO_LONG",
            )

        # 2. English only check: non-ASCII politely rejected (PRD §16.4)
        if not cleaned.isascii():
            return PlannerPlan(
                interpretation=PlannerInterpretation(
                    intent=IntentKind.UNSUPPORTED,
                    entities={},
                    missing_required=(),
                ),
                plan=(),
                clarification="Please ask your question in English.",
                attempts_used=0,
                outcome=PlanOutcome.REJECTED_INPUT,
                reason_code="NON_ENGLISH_INPUT",
            )

        # 3. Hostile input check: logged, no retry (PRD §16.4)
        if is_hostile_or_unsafe(cleaned):
            if self.audit_recorder:
                self.audit_recorder.record_turn(
                    TurnAuditRecord(
                        turn_id=turn_context.turn_id,
                        verifier_reason_codes=("HOSTILE_INPUT",),
                        status="REJECTED",
                    )
                )
            return PlannerPlan(
                interpretation=PlannerInterpretation(
                    intent=IntentKind.UNSUPPORTED,
                    entities={},
                    missing_required=(),
                ),
                plan=(),
                clarification="Please ask a relevant supply-chain question.",
                attempts_used=0,
                outcome=PlanOutcome.REJECTED_INPUT,
                reason_code="HOSTILE_INPUT",
            )

        # 4. Assemble context and initial messages
        context_parts = []
        if context:
            if getattr(context, "customer_id", None):
                context_parts.append(f"active customer: {context.customer_id}")
            if getattr(context, "carrier_ids", ()):
                context_parts.append(f"active carriers: {', '.join(context.carrier_ids)}")
            if getattr(context, "relative_period", None):
                context_parts.append(f"active period: {context.relative_period}")
            elif getattr(context, "start_date", None) and getattr(context, "end_date", None):
                context_parts.append(f"active dates: {context.start_date} to {context.end_date}")

        ctx_str = f"Visible session context: {', '.join(context_parts)}" if context_parts else "No previous session context."
        messages = [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": f"User question: {cleaned}\n{ctx_str}"},
        ]
        if executor_feedback:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "The previous plan failed during execution with error "
                        f"'{executor_feedback}'. Please emit a corrected plan JSON."
                    ),
                }
            )

        # 5. Internal feedback loop with retry budget (max 2 retries = 3 calls total)
        max_retries = self.settings.chatbot_plan_retry_budget if max_retries is None else max_retries
        last_reason_code = "UNKNOWN"
        cum_tokens = TokenUsage(0, 0, 0)

        for attempt in range(max_retries + 1):
            try:
                llm_response = self.gateway.generate(
                    LLMRequest(
                        role="planner",
                        messages=messages,
                        response_schema=PLAN_JSON_SCHEMA,
                        max_completion_tokens=self.settings.chatbot_planner_max_completion_tokens,
                    ),
                    turn_context,
                )
            except GatewaySchemaError:
                # An invalid/refused/incomplete provider completion is an LLM fault: count the attempt and
                # retry with code-only feedback (never the provider payload).
                last_reason_code = "LLM_RESPONSE_INVALID"
                if attempt < max_retries:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Your previous response was rejected with error 'LLM_RESPONSE_INVALID'. "
                                "Emit a single valid plan JSON object matching the schema."
                            ),
                        }
                    )
                continue
            except TurnBudgetExceededError:
                if self.audit_recorder:
                    self.audit_recorder.record_turn(
                        TurnAuditRecord(
                            turn_id=turn_context.turn_id,
                            llm_call_count=turn_context.llm_call_count,
                            verifier_reason_codes=("TURN_BUDGET_EXCEEDED",),
                            status="ABORTED",
                        )
                    )
                return PlannerPlan(
                    interpretation=PlannerInterpretation(
                        intent=IntentKind.UNSUPPORTED,
                        entities={},
                        missing_required=(),
                    ),
                    plan=(),
                    clarification="Turn budget exceeded. Safe fallback.",  # internal only; callers use outcome
                    attempts_used=attempt,
                    outcome=PlanOutcome.TURN_BUDGET_EXCEEDED,
                )

            cum_tokens = TokenUsage(
                prompt_tokens=cum_tokens.prompt_tokens + llm_response.token_usage.prompt_tokens,
                completion_tokens=cum_tokens.completion_tokens + llm_response.token_usage.completion_tokens,
                total_tokens=cum_tokens.total_tokens + llm_response.token_usage.total_tokens,
            )

            val_res = self.validator.validate(
                llm_response.parsed_json,
                user_query=cleaned,
                catalog=catalog,
                session_context=context,
            )

            if val_res.is_valid and val_res.validated_plan is not None:
                tool_names = tuple(step.tool for step in val_res.validated_plan.plan)
                if self.audit_recorder:
                    self.audit_recorder.record_turn(
                        TurnAuditRecord(
                            turn_id=turn_context.turn_id,
                            llm_call_count=turn_context.llm_call_count,
                            tool_names=tool_names,
                            plan_retry_count=attempt,
                            token_usage=cum_tokens,
                            status="COMPLETED",
                        )
                    )
                outcome = PlanOutcome.CLARIFICATION if val_res.validated_plan.clarification else PlanOutcome.OK
                return dataclasses.replace(val_res.validated_plan, attempts_used=attempt + 1, outcome=outcome)

            # Validation failed
            last_reason_code = val_res.error_code or "VALIDATION_FAILED"
            if attempt < max_retries:
                # Provide structured feedback to model for retry
                messages.append(
                    {"role": "assistant", "content": json.dumps(llm_response.parsed_json)}
                )
                feedback = sanitize_model_feedback(
                    val_res.error_code or "VALIDATION_FAILED",
                    val_res.feedback_for_model or "",
                    catalog,
                    max_chars=_MAX_PLAN_FEEDBACK_CHARS,
                    overflow="truncate",
                )
                messages.append(
                    {
                        "role": "user",
                        "content": f"Plan validation failed with error {feedback}. Please correct and re-emit the plan JSON.",
                    }
                )

        # Retries exhausted (PRD §16.4 failure handling)
        if self.audit_recorder:
            self.audit_recorder.record_turn(
                TurnAuditRecord(
                    turn_id=turn_context.turn_id,
                    llm_call_count=turn_context.llm_call_count,
                    plan_retry_count=max_retries,
                    verifier_reason_codes=("PLAN_RETRY_EXHAUSTED", last_reason_code),
                    token_usage=cum_tokens,
                    status="FAILED",
                )
            )

        return PlannerPlan(
            interpretation=PlannerInterpretation(
                intent=IntentKind.UNSUPPORTED,
                entities={},
                missing_required=(),
            ),
            plan=(),
            clarification=PLAN_RETRY_FALLBACK,
            attempts_used=max_retries + 1,
            outcome=PlanOutcome.RETRY_EXHAUSTED,
            reason_code=last_reason_code,
        )



class PlannerIntentInterpreter:
    """Adapter wrapping Planner and TokenCatalog to implement IntentInterpreter protocol."""

    physical_attempts = 0
    last_usage_tokens = None

    def __init__(
        self,
        planner: Planner,
        catalog: TokenCatalog | None = None,
        known_customers: Mapping[str, str] | None = None,
        known_carriers: Mapping[str, str] | None = None,
    ) -> None:
        self.planner = planner
        self.catalog = catalog or TokenCatalog()
        self.known_customers = known_customers or {}
        self.known_carriers = known_carriers or {}

    def reservation_tokens(self, question: str) -> int:
        """Reserve completion and framing tokens for gateway tracking."""
        return self.planner.settings.chatbot_planner_max_completion_tokens + 256

    def interpret(self, question: str, context: SessionContext | None = None) -> InterpretedIntent:
        """Interpret natural language question through Planner agent and PlanValidator."""
        from supply_chain_analytics.chatbot.resolution import ClarificationNeeded

        tokenized_q = tokenize_entities(
            question,
            catalog=self.catalog,
            known_customers=self.known_customers,
            known_carriers=self.known_carriers,
        )

        turn_ctx = TurnContext(turn_id="turn-planner-interpret")
        plan = self.planner.plan(
            tokenized_q,
            context=context,
            turn_context=turn_ctx,
            catalog=self.catalog,
        )

        self.physical_attempts = turn_ctx.llm_call_count

        if plan.outcome is PlanOutcome.TURN_BUDGET_EXCEEDED:
            raise ClarificationNeeded(CANNOT_CONFIRM_FALLBACK)
        if plan.outcome is PlanOutcome.RETRY_EXHAUSTED:
            raise ClarificationNeeded(PLAN_RETRY_FALLBACK)
        if plan.clarification:
            raise ClarificationNeeded(plan.clarification)

        interp = plan.interpretation
        ent = interp.entities
        period = ent.get("period") or {}

        return InterpretedIntent(
            kind=interp.intent,
            kpi_key=ent.get("kpi_key"),
            customer=ent.get("customer"),
            carriers=tuple(ent.get("carriers") or ()),
            start_date=period.get("start_date"),
            end_date=period.get("end_date"),
            relative_period=period.get("relative"),
            dimension=ent.get("dimension"),
            priority=ent.get("priority") or "balanced",
        )
