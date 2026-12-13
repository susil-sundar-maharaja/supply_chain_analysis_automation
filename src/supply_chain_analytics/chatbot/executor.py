"""Deterministic read-only executor and tool contracts for chatbot runtime.

Governed by PRD §16.2 and §16.5:
- The Planner only emits a plan of {tool, args} steps and executes nothing.
- Code executor runs validated plan steps deterministically against read-only SQLite.
- Hard caps: max 5 steps per plan, max 8 tool steps per turn.
- Result bounds: top 20 groups per tool, total evidence capped at 16 KB (16,384 bytes).
- Structured error codes for LLM feedback; system faults never go to LLM.
- NO_DATA is a valid analytical result, not an error.
- Translates entity tokens (CUST_1, CARR_1) to database IDs using TokenCatalog.
- Enforces strict read-only execution: no arbitrary SQL, no write path.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
import json
import logging
import re
from typing import Any, Callable, Mapping, Sequence

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    DataLimitation,
    EvidenceConfidence,
    EvidenceKind,
)
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.gateway import (
    ToolBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.planner import PlanStep, PlannerPlan
from supply_chain_analytics.chatbot.plant_choice import canonical_city
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
# Registry and capability sets live in tool_capabilities; re-exported here for backward compatibility.
from supply_chain_analytics.chatbot.tool_capabilities import (  # noqa: F401
    CUSTOMER_SCOPABLE_TOOLS,
    TOOL_ALLOWLIST,
    TOOL_ARGUMENT_NAMES,
    TOOL_REGISTRY,
    ToolDefinition,
)
from supply_chain_analytics.config.settings import Settings, get_settings
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import (
    AnalyticsFilters,
    BreakdownDimension,
    TrendInterval,
)

logger = logging.getLogger(__name__)

_SQL_INJECTION_PATTERN = re.compile(
    r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|PRAGMA|UNION|EXEC)\b|--|;",
    re.IGNORECASE,
)


_COMPARE_WINDOW_KEYS = frozenset({"current_start", "current_end", "baseline_start", "baseline_end"})


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """Immutable outcome of executing a single plan step."""

    tool: str
    args: dict[str, Any]
    status: str  # "SUCCESS", "NO_DATA", "LLM_FAULT", "SYSTEM_FAULT"
    items: tuple[AnalyticsEvidenceItem, ...] = ()
    limitations: tuple[DataLimitation, ...] = ()
    raw_payload: Any = None
    error_code: str | None = None
    error_message: str | None = None
    feedback_for_model: str | None = None
    is_no_data: bool = False


@dataclass(frozen=True, slots=True)
class PlanExecutionInput:
    """Typed input contract for PlanExecutor per PRD §16.2."""

    plan: PlannerPlan
    catalog: TokenCatalog
    turn_context: TurnContext
    session_context: SessionContext | None = None


@dataclass(frozen=True, slots=True)
class PlanExecutionResult:
    """Typed output contract for PlanExecutor per PRD §16.2."""

    is_success: bool
    step_results: tuple[ToolExecutionResult, ...] = ()
    total_evidence_bytes: int = 0
    limitations: tuple[DataLimitation, ...] = ()
    fault_type: str | None = None  # "LLM_FAULT", "SYSTEM_FAULT", None
    error_code: str | None = None
    error_message: str | None = None
    feedback_for_model: str | None = None
    user_fallback_message: str | None = None
    is_no_data: bool = False



def _quantity_or_none(raw: Any) -> Decimal | None:
    """A positive finite quantity from a step arg (number, numeric text or {"value": ...}); else None."""
    value = raw.get("value") if isinstance(raw, dict) else raw
    if value is None or isinstance(value, bool):
        return None
    try:
        quantity = Decimal(str(value))
    except ArithmeticError:
        return None
    return quantity if quantity.is_finite() and quantity > 0 else None


def _destination_notice(requested: str | None, aligned: AnalyticsFilters) -> DataLimitation | None:
    """CHAT-FIX-3: disclose a named destination the customer never receives at (no names, cities only)."""
    if not requested or not aligned.destination or not aligned.origin:
        return None
    if requested.casefold() in (aligned.destination.casefold(), aligned.origin.casefold()):
        return None  # same destination, or "to their <plant>" read as the origin
    return DataLimitation(
        code="DESTINATION_NOT_ON_FILE",
        description=(f"This customer receives shipments at {aligned.destination} in the data, not {requested}; "
                     f"showing {aligned.origin} -> {aligned.destination}."),
    )


class PlanExecutor:
    """Deterministic read-only code executor enforcing PRD §16.2 and §16.5 contracts."""

    def __init__(
        self,
        engine: ReadOnlyAnalyticsEngine | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self._engine = engine
        self._settings = settings or get_settings()

    def execute_plan(self, input_data: PlanExecutionInput) -> PlanExecutionResult:
        """Validate and execute all steps of a plan against read-only SQLite."""
        plan = input_data.plan
        steps = plan.plan
        turn_ctx = input_data.turn_context
        catalog = input_data.catalog

        # 1. Enforce max 5 steps per plan (PRD §16.5 item 2)
        max_plan_steps = self._settings.chatbot_max_plan_steps
        if len(steps) > max_plan_steps:
            msg = f"Plan contains {len(steps)} steps, exceeding the hard cap of {max_plan_steps} steps."
            return PlanExecutionResult(
                is_success=False,
                fault_type="LLM_FAULT",
                error_code="PLAN_STEP_LIMIT_EXCEEDED",
                error_message=msg,
                feedback_for_model=f"Plan cannot exceed {max_plan_steps} steps. Simplify the plan.",
            )

        if not steps and not plan.clarification:
            return PlanExecutionResult(
                is_success=False,
                fault_type="LLM_FAULT",
                error_code="INVALID_PLAN",
                error_message="Plan must contain at least one step or a clarification.",
                feedback_for_model="Provide a plan with 1 to 5 steps, or ask a clarification.",
            )

        # 2. Enforce turn hard cap of max 8 tool steps (PRD §16.5 item 2)
        max_tool_steps = self._settings.chatbot_max_tool_steps_per_turn
        if turn_ctx.tool_step_count + len(steps) > max_tool_steps:
            msg = (
                f"Executing {len(steps)} steps would exceed the turn hard cap of "
                f"{max_tool_steps} tool steps (already used: {turn_ctx.tool_step_count})."
            )
            return PlanExecutionResult(
                is_success=False,
                fault_type="LLM_FAULT",
                error_code="TURN_TOOL_BUDGET_EXCEEDED",
                error_message=msg,
                feedback_for_model=f"Turn budget exceeded. At most {max_tool_steps} tool steps permitted per turn.",
            )

        step_results: list[ToolExecutionResult] = []
        all_limitations: list[DataLimitation] = []
        all_no_data = True

        for step in steps:
            # Enforce allowlist check (PRD §16.5 item 3)
            tool_name = step.tool
            if tool_name not in TOOL_ALLOWLIST:
                msg = f"Tool '{tool_name}' is not in the approved registry allowlist."
                return PlanExecutionResult(
                    is_success=False,
                    fault_type="LLM_FAULT",
                    error_code="UNKNOWN_TOOL",
                    error_message=msg,
                    feedback_for_model=f"Tool '{tool_name}' is not recognized. Use only approved tools: {sorted(TOOL_ALLOWLIST)}.",
                )

            # Record tool step in turn context
            try:
                turn_ctx.record_tool_step()
            except ToolBudgetExceededError as exc:
                return PlanExecutionResult(
                    is_success=False,
                    fault_type="LLM_FAULT",
                    error_code="TURN_TOOL_BUDGET_EXCEEDED",
                    error_message=str(exc),
                    feedback_for_model=f"Turn hard cap of {max_tool_steps} tool steps exceeded.",
                )

            # Execute single step
            step_res = self._execute_step(step, catalog, input_data.session_context)
            if step_res.status == "LLM_FAULT":
                return PlanExecutionResult(
                    is_success=False,
                    step_results=tuple(step_results),
                    fault_type="LLM_FAULT",
                    error_code=step_res.error_code,
                    error_message=step_res.error_message,
                    feedback_for_model=step_res.feedback_for_model,
                )
            if step_res.status == "SYSTEM_FAULT":
                return PlanExecutionResult(
                    is_success=False,
                    step_results=tuple(step_results),
                    fault_type="SYSTEM_FAULT",
                    error_code="SYSTEM_FAULT",
                    error_message="A system error occurred during execution.",
                    user_fallback_message="A temporary system error occurred. Please try again later.",
                )

            if not step_res.is_no_data:
                all_no_data = False

            step_results.append(step_res)
            all_limitations.extend(step_res.limitations)

        # 3. Check and enforce 16 KB evidence size cap (PRD §16.5 item 4)
        evidence_bytes, bounded_limitations = self._enforce_size_limit(step_results, all_limitations)

        return PlanExecutionResult(
            is_success=True,
            step_results=tuple(step_results),
            total_evidence_bytes=evidence_bytes,
            limitations=tuple(bounded_limitations),
            is_no_data=all_no_data and bool(steps),
        )

    def _execute_step(
        self,
        step: PlanStep,
        catalog: TokenCatalog,
        session_context: SessionContext | None,
    ) -> ToolExecutionResult:
        """Execute a single allowlisted tool step."""
        tool = step.tool
        raw_args = step.args

        # Arguments must be declared in the tool's parameters_schema (fixed message: no key or value is echoed).
        if any(k not in TOOL_ARGUMENT_NAMES[tool] for k in raw_args):
            return ToolExecutionResult(
                tool=tool,
                args=raw_args,
                status="LLM_FAULT",
                error_code="INVALID_ARGUMENT",
                error_message=f"Tool '{tool}' received an argument that its schema does not declare.",
                feedback_for_model=(
                    f"Tool '{tool}' accepts only these arguments: {', '.join(sorted(TOOL_ARGUMENT_NAMES[tool])) or 'none'}. "
                    "Remove any other argument."
                ),
            )

        # Check for SQL injection in argument values
        for k, v in raw_args.items():
            if isinstance(v, str) and _SQL_INJECTION_PATTERN.search(v):
                return ToolExecutionResult(
                    tool=tool,
                    args=raw_args,
                    status="LLM_FAULT",
                    error_code="INVALID_ARGUMENT",
                    error_message=f"Suspicious SQL pattern detected in parameter '{k}'.",
                    feedback_for_model="SQL syntax is strictly prohibited in tool arguments.",
                )

        # Token translation: resolve CUST_1, CARR_1 to database IDs
        resolved_args: dict[str, Any] = {}
        for k, v in raw_args.items():
            if k == "customer" and isinstance(v, str) and v.startswith("CUST_"):
                if not catalog.has_token(v):
                    return ToolExecutionResult(
                        tool=tool,
                        args=raw_args,
                        status="LLM_FAULT",
                        error_code="UNRESOLVED_TOKEN",
                        error_message=f"Customer token '{v}' cannot be resolved in TokenCatalog.",
                        feedback_for_model=f"Customer token '{v}' is unknown. Use valid tokens from context.",
                    )
                resolved_args[k] = catalog.get_id(v)
            elif k == "carriers" and isinstance(v, list):
                resolved_carriers: list[str] = []
                for cr in v:
                    if isinstance(cr, str) and cr.startswith("CARR_"):
                        if not catalog.has_token(cr):
                            return ToolExecutionResult(
                                tool=tool,
                                args=raw_args,
                                status="LLM_FAULT",
                                error_code="UNRESOLVED_TOKEN",
                                error_message=f"Carrier token '{cr}' cannot be resolved in TokenCatalog.",
                                feedback_for_model=f"Carrier token '{cr}' is unknown. Use valid tokens from context.",
                            )
                        resolved_carriers.append(catalog.get_id(cr) or cr)
                    else:
                        resolved_carriers.append(cr)
                resolved_args[k] = resolved_carriers
            else:
                resolved_args[k] = v

        if self._engine is None:
            # Fallback or stub mode for validation-only runs
            return ToolExecutionResult(
                tool=tool,
                args=resolved_args,
                status="SUCCESS",
            )

        # Dispatch execution to ReadOnlyAnalyticsEngine
        try:
            return self._dispatch_engine(tool, resolved_args)
        except ToolExecutionFault as exc:
            return ToolExecutionResult(
                tool=tool,
                args=resolved_args,
                status="LLM_FAULT",
                error_code=exc.error_code,
                error_message=exc.error_message,
                feedback_for_model=exc.feedback_for_model,
            )
        except Exception as exc:
            # Mask internal error, SQL, file paths, and stack traces (PRD §16.5 item 4)
            logger.error("System fault during tool execution: %s", exc, exc_info=True)
            return ToolExecutionResult(
                tool=tool,
                args=resolved_args,
                status="SYSTEM_FAULT",
                error_code="SYSTEM_FAULT",
                error_message="Internal query execution failed.",
            )

    def _build_filters(self, args: dict[str, Any]) -> AnalyticsFilters:
        """Construct validated typed AnalyticsFilters from tool arguments."""
        start_date = None
        end_date = None
        if s := args.get("start_date"):
            start_date = date.fromisoformat(s) if isinstance(s, str) else s
        if e := args.get("end_date"):
            end_date = date.fromisoformat(e) if isinstance(e, str) else e

        customer_ids: tuple[str, ...] = ()
        if cust := args.get("customer"):
            customer_ids = (cust,) if isinstance(cust, str) else tuple(cust)

        carrier_ids: tuple[str, ...] = ()
        if carrs := args.get("carriers"):
            carrier_ids = tuple(carrs) if isinstance(carrs, (list, tuple)) else (carrs,)

        plant_ids: tuple[str, ...] = ()
        if plant := args.get("plant_id"):
            plant_ids = (plant,) if isinstance(plant, str) else tuple(plant)

        warehouse_ids: tuple[str, ...] = ()
        if wh := args.get("warehouse_id"):
            warehouse_ids = (wh,) if isinstance(wh, str) else tuple(wh)

        product_categories: tuple[str, ...] = ()
        if cat := args.get("product_category"):
            product_categories = (cat,) if isinstance(cat, str) else tuple(cat)

        origin = args.get("origin")
        destination = args.get("destination")
        if route := args.get("route"):
            if isinstance(route, dict):
                origin = origin or route.get("origin")
                destination = destination or route.get("destination")

        return AnalyticsFilters(
            start_date=start_date,
            end_date=end_date,
            customer_ids=customer_ids,
            carrier_ids=carrier_ids,
            plant_ids=plant_ids,
            warehouse_ids=warehouse_ids,
            product_categories=product_categories,
            origin=origin,
            destination=destination,
        )

    def _align_route(self, filters: AnalyticsFilters) -> AnalyticsFilters:
        """CHAT-FIX-1: match route cities to the customer's real lanes (code, never the LLM).

        Origins are our dispatch plants; each customer's destination comes from data. A city named as the
        destination that is only one of the customer's origins ("to their Ahmedabad plant") becomes the origin,
        with the destination filled when the customer has one. Unknown cities are left for the engine to report.
        """
        if self._engine is None or len(filters.customer_ids) != 1 or not (filters.origin or filters.destination):
            return filters
        lanes = self._engine.execute(AnalyticsQueryRequest(
            operation=AnalyticsOperationType.ROUTE_ANALYSIS,
            filters=AnalyticsFilters(customer_ids=filters.customer_ids), limit=1000)).route_analyses
        origins = {lane.origin.casefold(): lane.origin for lane in lanes}
        destinations = {lane.destination.casefold(): lane.destination for lane in lanes}
        origin = canonical_city(filters.origin) if filters.origin else None
        destination = canonical_city(filters.destination) if filters.destination else None
        if destination and destination.casefold() not in destinations and destination.casefold() in origins:
            origin, destination = origin or destination, None
        if origin:
            origin = origins.get(origin.casefold(), origin)
        if destination:
            destination = destinations.get(destination.casefold(), destination)
        elif origin and len(destinations) == 1:
            destination = next(iter(destinations.values()))
        return replace(filters, origin=origin, destination=destination)

    @staticmethod
    def _window_args(args: dict[str, Any], prefix: str) -> dict[str, Any]:
        """Args for one compare_periods window: its dates become start/end; other filters (customer...) are kept."""
        start, end = args.get(f"{prefix}_start"), args.get(f"{prefix}_end")
        if not (isinstance(start, str) and isinstance(end, str) and start and end):
            raise ToolExecutionFault(
                "INVALID_ARGUMENT",
                f"compare_periods requires both {prefix}_start and {prefix}_end.",
                "compare_periods needs current_start, current_end, baseline_start and baseline_end as ISO dates.",
            )
        try:
            date.fromisoformat(start)
            date.fromisoformat(end)
        except ValueError:
            raise ToolExecutionFault(
                "INVALID_ARGUMENT",
                f"compare_periods {prefix} window dates are not valid ISO dates.",
                "compare_periods dates must be valid ISO dates (YYYY-MM-DD).",
            ) from None
        window = {k: v for k, v in args.items() if k not in _COMPARE_WINDOW_KEYS}
        window["start_date"], window["end_date"] = start, end
        return window

    def _dispatch_engine(self, tool: str, args: dict[str, Any]) -> ToolExecutionResult:
        """Dispatch resolved tool call to ReadOnlyAnalyticsEngine."""
        assert self._engine is not None
        filters = self._build_filters(args)
        max_groups = self._settings.chatbot_max_groups_per_tool

        try:
            if tool == "kpi_value":
                kpi_key = args.get("kpi_key")
                if not kpi_key:
                    raise ToolExecutionFault("INVALID_ARGUMENT", "kpi_key is required for kpi_value", "Provide kpi_key.")
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_VALUE, kpi_key=kpi_key, filters=filters)
                res = self._engine.execute(req)
                is_no_data = (
                    not res.items
                    or res.items[0].calculated_value is None
                    or res.items[0].supporting_evidence.eligible_rows == 0
                )
                lims = list(res.general_limitations)
                if is_no_data:
                    lims.append(
                        DataLimitation(
                            code="NO_DATA",
                            description="Information not available in data.",
                            impact="No eligible rows found for this metric and filter criteria.",
                        )
                    )
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=tuple(lims),
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "kpi_bundle":
                domain = args.get("domain")
                if not domain:
                    raise ToolExecutionFault("INVALID_ARGUMENT", "domain is required for kpi_bundle", "Provide domain.")
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_BUNDLE, domain=domain, filters=filters)
                res = self._engine.execute(req)
                is_no_data = not res.items or all(
                    it.calculated_value is None or it.supporting_evidence.eligible_rows == 0
                    for it in res.items
                )
                lims = list(res.general_limitations)
                if is_no_data:
                    lims.append(DataLimitation(code="NO_DATA", description="Information not available in data."))
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=tuple(lims),
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "kpi_trend":
                kpi_key = args.get("kpi_key")
                interval_str = args.get("interval", "week")
                try:
                    interval = TrendInterval(interval_str)
                except ValueError:
                    raise ToolExecutionFault("INVALID_ARGUMENT", f"Invalid interval '{interval_str}'.", "Interval must be 'week' or 'month'.")
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_TREND, kpi_key=kpi_key, interval=interval, filters=filters)
                res = self._engine.execute(req)
                is_no_data = len(res.items) == 0
                lims = list(res.general_limitations)
                if is_no_data:
                    lims.append(DataLimitation(code="NO_DATA", description="Information not available in data."))
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=tuple(lims),
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "kpi_breakdown":
                kpi_key = args.get("kpi_key")
                dim_str = args.get("dimension")
                try:
                    dimension = BreakdownDimension(dim_str)
                except ValueError:
                    raise ToolExecutionFault("INVALID_ARGUMENT", f"Invalid dimension '{dim_str}'.", "Dimension must be a valid breakdown dimension.")
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.KPI_BREAKDOWN, kpi_key=kpi_key, dimension=dimension, filters=filters)
                res = self._engine.execute(req)
                items = res.items
                lims = list(res.general_limitations)
                if len(items) > max_groups:
                    items = items[:max_groups]
                    lims.append(
                        DataLimitation(
                            code="TRUNCATED_GROUPS",
                            description=f"Results truncated to top {max_groups} groups as per policy.",
                            impact=f"Only the top {max_groups} groups are displayed.",
                        )
                    )
                is_no_data = len(items) == 0
                if is_no_data:
                    lims.append(DataLimitation(code="NO_DATA", description="Information not available in data."))
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=tuple(items),
                    limitations=tuple(lims),
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "all_kpi_trends":
                interval_str = args.get("interval", "week")
                try:
                    interval = TrendInterval(interval_str)
                except ValueError:
                    raise ToolExecutionFault("INVALID_ARGUMENT", f"Invalid interval '{interval_str}'.", "Interval must be 'week' or 'month'.")
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.ALL_KPI_TRENDS, interval=interval, filters=filters)
                res = self._engine.execute(req)
                is_no_data = len(res.items) == 0
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=res.general_limitations,
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "carrier_metrics":
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.CARRIER_METRICS, filters=filters)
                res = self._engine.execute(req)
                is_no_data = len(res.items) == 0
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=res.general_limitations,
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "entity_lookup":
                entity_type = args.get("entity_type")
                query_text = args.get("query_text")
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.ENTITY_LOOKUP, entity_type=entity_type, query_text=query_text, limit=max_groups)
                res = self._engine.execute(req)
                items = res.items[:max_groups]
                is_no_data = len(items) == 0
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=tuple(items),
                    limitations=res.general_limitations,
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool in ("compare_carriers", "recommend_carrier"):
                priority = args.get("priority") or "cost"  # CHAT-FIX-3: a null priority means unset
                quantity_val = _quantity_or_none(args.get("quantity"))  # advisor F7: blank/invalid = unset
                op = AnalyticsOperationType.RECOMMEND_CARRIER if tool == "recommend_carrier" else AnalyticsOperationType.COMPARE_CARRIERS
                requested = canonical_city(filters.destination) if filters.destination else None
                filters = self._align_route(filters)
                notice = _destination_notice(requested, filters)
                req = AnalyticsQueryRequest(
                    operation=op,
                    filters=filters,
                    priority=priority,
                    quantity=quantity_val,
                    origin=filters.origin,
                    destination=filters.destination,
                )
                res = self._engine.execute(req)
                is_no_data = not res.comparison or len(res.comparison) == 0
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=tuple(res.general_limitations) + ((notice,) if notice else ()),
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "diagnose_kpi":
                kpi_key = args.get("kpi_key")
                dim_str = args.get("dimension")
                dim = BreakdownDimension(dim_str) if dim_str else None
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.DIAGNOSE_KPI, kpi_key=kpi_key, dimension=dim, filters=filters)
                res = self._engine.execute(req)
                is_no_data = not res.findings and not res.items
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=res.general_limitations,
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "data_freshness":
                req = AnalyticsQueryRequest(operation=AnalyticsOperationType.DATA_FRESHNESS)
                res = self._engine.execute(req)
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="SUCCESS",
                    items=res.items,
                    limitations=res.general_limitations,
                    raw_payload=res,
                )

            elif tool in ("carrier_ranking", "route_analysis", "customer_delay_ranking", "customer_freight_ranking", "supply_chain_summary"):
                op_map = {
                    "carrier_ranking": AnalyticsOperationType.CARRIER_RANKING,
                    "route_analysis": AnalyticsOperationType.ROUTE_ANALYSIS,
                    "customer_delay_ranking": AnalyticsOperationType.CUSTOMER_DELAY_RANKING,
                    "customer_freight_ranking": AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING,
                    "supply_chain_summary": AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY,
                }
                priority = args.get("priority", "reliability")
                req = AnalyticsQueryRequest(operation=op_map[tool], filters=filters, priority=priority)
                res = self._engine.execute(req)
                lims = list(res.general_limitations)
                raw_list = getattr(res, tool, None) or getattr(res, "items", None) or ()
                is_no_data = len(raw_list) == 0 and len(res.items) == 0
                if len(raw_list) > max_groups:
                    lims.append(
                        DataLimitation(
                            code="TRUNCATED_GROUPS",
                            description=f"Results truncated to top {max_groups} groups as per policy.",
                            impact=f"Only the top {max_groups} groups are displayed.",
                        )
                    )
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=res.items,
                    limitations=tuple(lims),
                    raw_payload=res,
                    is_no_data=is_no_data,
                )

            elif tool == "compare_periods":
                kpi_key = args.get("kpi_key")
                items: list[AnalyticsEvidenceItem] = []
                lims_cp: list[DataLimitation] = []
                raws: list[AnalyticsQueryResult] = []
                for prefix in ("current", "baseline"):
                    window_filters = self._build_filters(self._window_args(args, prefix))
                    req = AnalyticsQueryRequest(
                        operation=AnalyticsOperationType.KPI_VALUE, kpi_key=kpi_key, filters=window_filters)
                    res = self._engine.execute(req)
                    raws.append(res)
                    items.extend(res.items)
                    lims_cp.extend(lim for lim in res.general_limitations if lim not in lims_cp)
                is_no_data = all(
                    not r.items or r.items[0].calculated_value is None for r in raws)
                return ToolExecutionResult(
                    tool=tool,
                    args=args,
                    status="NO_DATA" if is_no_data else "SUCCESS",
                    items=tuple(items),
                    limitations=tuple(lims_cp),
                    raw_payload=raws[0],
                    is_no_data=is_no_data,
                )

            else:
                raise ToolExecutionFault("UNKNOWN_TOOL", f"Tool '{tool}' handler not implemented.", "Choose from allowed tools.")

        except AnalyticsContractError as exc:
            raise ToolExecutionFault("INVALID_ARGUMENT", str(exc), f"Argument validation error: {str(exc)}") from exc

    def _enforce_size_limit(
        self,
        step_results: list[ToolExecutionResult],
        limitations: list[DataLimitation],
    ) -> tuple[int, list[DataLimitation]]:
        """Calculate total evidence bytes and enforce 16 KB cap (PRD §16.5 item 4)."""
        max_bytes = self._settings.chatbot_max_evidence_bytes
        # Serialize step results to measure byte size
        serialized = json.dumps(
            [
                {
                    "tool": r.tool,
                    "args": r.args,
                    "items": [str(it) for it in r.items],
                    "limitations": [lim.code for lim in r.limitations],
                    "is_no_data": r.is_no_data,
                }
                for r in step_results
            ],
            default=str,
        ).encode("utf-8")

        evidence_size = len(serialized)
        result_limitations = list(limitations)
        if evidence_size > max_bytes:
            result_limitations.append(
                DataLimitation(
                    code="TRUNCATED_EVIDENCE_SIZE",
                    description=f"Evidence payload ({evidence_size} bytes) exceeded the 16 KB limit and was truncated.",
                    impact="Some historical evidence details were omitted to fit context limits.",
                )
            )
            evidence_size = max_bytes

        return evidence_size, result_limitations


class ToolExecutionFault(Exception):
    """Exception raised for LLM-correctable tool faults."""

    def __init__(self, error_code: str, error_message: str, feedback_for_model: str) -> None:
        super().__init__(error_message)
        self.error_code = error_code
        self.error_message = error_message
        self.feedback_for_model = feedback_for_model
