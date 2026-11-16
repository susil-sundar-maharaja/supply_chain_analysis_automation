"""Local deterministic interpreter, the offline fallback used when live Groq is disabled; makes no LLM calls."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol


from supply_chain_analytics.chatbot.intent import IntentKind, InterpretedIntent
from supply_chain_analytics.chatbot.resolution import ClarificationNeeded, resolve_entity
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import BreakdownDimension


class InterpretationError(ValueError):
    """Safe failure; provider payloads are never included."""


class IntentInterpreter(Protocol):
    def interpret(self, question: str) -> InterpretedIntent: ...


_PERIOD_TERMS = (
    r"last 30 days|trailing 30 days|"
    r"last 3 months|trailing 3 months|last 6 months|trailing 6 months|"
    r"last 12 months|trailing 12 months|last year|"
    r"month over month|mom|last month|this month|month to date|"
    r"quarter over quarter|qoq|last quarter|this quarter|quarter to date"
)

def normalize_relative_period(raw: str | None) -> str | None:
    """Normalize user-expressed or classified relative period into canonical enum string."""
    if not raw:
        return None
    cleaned = raw.strip().casefold().replace("-", " ").replace("_", " ")
    mapping = {
        "last 30 days": "trailing_30_days",
        "trailing 30 days": "trailing_30_days",
        "last 3 months": "trailing_3_months",
        "trailing 3 months": "trailing_3_months",
        "last 6 months": "trailing_6_months",
        "trailing 6 months": "trailing_6_months",
        "last 12 months": "trailing_12_months",
        "trailing 12 months": "trailing_12_months",
        "last year": "trailing_12_months",
        "this month": "this_month",
        "month to date": "this_month",
        "last month": "last_month",
        "month over month": "month_over_month",
        "mom": "month_over_month",
        "this quarter": "this_quarter",
        "quarter to date": "this_quarter",
        "last quarter": "last_quarter",
        "quarter over quarter": "quarter_over_quarter",
        "qoq": "quarter_over_quarter",
    }
    return mapping.get(cleaned, cleaned.replace(" ", "_"))


_SAFE_KPI = {label.casefold(): key for key, (label, _, _) in META.items()}
_SAFE_KPI.update({key.casefold(): key for key in META})
_PREP = r"(?:(?:for|over|during) (?:the )?)?"
_ENTITY = r"[A-Za-z][A-Za-z0-9 ._-]{0,79}"
_VALUE = re.compile(rf"^(?:what is|show|compare) (?:our |the )?(?P<metric>[a-z_ -]+?)(?: {_PREP}(?P<period>{_PERIOD_TERMS}))?(?: for (?P<kind>customer|carrier) (?P<name>{_ENTITY}))?[?.]?\Z", re.I)
_STATUS = re.compile(rf"^how is (?:our |the )?(?P<metric>[a-z_ -]+?) doing(?: {_PREP}(?P<period>{_PERIOD_TERMS}))?(?: for (?P<kind>customer|carrier) (?P<name>{_ENTITY}))?\?\Z", re.I)
_COMPARE = re.compile(rf"^compare carrier (?P<first>{_ENTITY}) and carrier (?P<second>{_ENTITY})[?.]?\Z", re.I)
_M3 = re.compile(rf"^(?P<verb>compare|recommend) carrier (?P<first>{_ENTITY}) and carrier (?P<second>{_ENTITY}) for customer (?P<customer>{_ENTITY}) from (?P<start>\d{{4}}-\d{{2}}-\d{{2}}) to (?P<end>\d{{4}}-\d{{2}}-\d{{2}})(?: prioritizing (?P<priority>cost|speed|reliability))?[?.]?\Z", re.I)
_DIAGNOSE = re.compile(
    rf"^(?:why is|why has|what is driving|diagnose|why are) (?:our |the )?(?P<metric>[a-z_ -]+?)"
    rf"(?: (?:decreasing|decreased|falling|fallen|dropping|dropped|increasing|increased|rising|risen|growing|grown|low|high|poor|doing poorly|deteriorating|deteriorated|down|up|worsening|worsened))?"
    rf"(?: {_PREP}(?P<period>{_PERIOD_TERMS}))?"
    rf"(?: for (?P<kind>customer|carrier) (?P<name>{_ENTITY}))?[?.]?\Z",
    re.I,
)
_ALIASES = {
    **_SAFE_KPI,
    # OTIF & delivery reliability
    "otif": "otif_pct",
    "overall otif": "otif_pct",
    "on time in full": "otif_pct",
    "on-time in-full": "otif_pct",
    "otif performance": "otif_pct",
    "overall otif performance": "otif_pct",
    "delivery performance": "otif_pct",
    "delivery reliability": "on_time_delivery_pct",
    "on time delivery": "on_time_delivery_pct",
    "on-time delivery": "on_time_delivery_pct",
    "on time delivery percentage": "on_time_delivery_pct",
    "punctuality": "on_time_delivery_pct",
    "on time rate": "on_time_delivery_pct",
    "ontime delivery": "on_time_delivery_pct",
    "ontime": "on_time_delivery_pct",
    # In full delivery
    "in full delivery": "in_full_delivery_pct",
    "in-full delivery": "in_full_delivery_pct",
    "quantity fulfillment": "in_full_delivery_pct",
    "order completeness": "in_full_delivery_pct",
    "fill rate": "in_full_delivery_pct",
    # Transit time & speed
    "transit time": "average_transit_time",
    "shipping time": "average_transit_time",
    "travel time": "average_transit_time",
    "average transit time": "average_transit_time",
    "transit speed": "average_transit_time",
    "transit": "average_transit_time",
    # Turnaround
    "turnaround time": "average_turnaround_time",
    "average turnaround time": "average_turnaround_time",
    "turnaround": "average_turnaround_time",
    "dock to dock": "average_turnaround_time",
    # Delivery delay
    "delivery delay": "average_delivery_delay",
    "delivery delays": "average_delivery_delay",
    "delays": "average_delivery_delay",
    "delay": "average_delivery_delay",
    "late delivery": "average_delivery_delay",
    "late deliveries": "average_delivery_delay",
    "shipping delays": "average_delivery_delay",
    # Stockouts
    "stockouts": "stockout_rate_pct",
    "stockout rate": "stockout_rate_pct",
    "stock out rate": "stockout_rate_pct",
    "out of stock": "stockout_rate_pct",
    # Downtime
    "production downtime": "downtime_total",
    "downtime": "downtime_total",
    "total downtime": "downtime_total",
    "line stoppage": "downtime_total",
    # Production attainment
    "production attainment": "production_attainment_pct",
    "production performance": "production_attainment_pct",
    "production": "production_attainment_pct",
    "output attainment": "production_attainment_pct",
    # Schedule adherence
    "schedule adherence": "schedule_adherence_pct",
    "schedule compliance": "schedule_adherence_pct",
    "plan adherence": "schedule_adherence_pct",
    # Defect rate
    "defect rate": "defect_rate_pct",
    "defects": "defect_rate_pct",
    "quality defects": "defect_rate_pct",
    "scrap rate": "defect_rate_pct",
    # Freight cost
    "freight cost": "total_freight_cost",
    "total freight cost": "total_freight_cost",
    "freight costs": "total_freight_cost",
    "freight spend": "total_freight_cost",
    "shipping cost": "total_freight_cost",
    "shipping costs": "total_freight_cost",
    "shipping spend": "total_freight_cost",
    "transport cost": "total_freight_cost",
    "transport costs": "total_freight_cost",
    "transportation cost": "total_freight_cost",
    "transportation costs": "total_freight_cost",
    # Freight cost per kg
    "freight cost per kg": "freight_cost_per_kg",
    "freight cost / kg": "freight_cost_per_kg",
    "freight rate": "freight_cost_per_kg",
    "shipping cost per kg": "freight_cost_per_kg",
    "transport cost per kg": "freight_cost_per_kg",
    "cost per kg": "freight_cost_per_kg",
    "cost/kg": "freight_cost_per_kg",
    # Utilization
    "vehicle utilization": "vehicle_utilization_pct",
    "capacity utilization": "vehicle_utilization_pct",
    "truck utilization": "vehicle_utilization_pct",
    # Reorders
    "reorder breach": "reorder_breach_pct",
    "reorder breaches": "reorder_breach_count",
    "reorder breach rate": "reorder_breach_pct",
    "reorder breach count": "reorder_breach_count",
    # Perfect order
    "perfect order rate": "perfect_order_rate_pct",
    "perfect order": "perfect_order_rate_pct",
    # Order cycle time
    "order cycle time": "order_cycle_time_days",
    "order cycle time days": "order_cycle_time_days",
    "lead time": "order_cycle_time_days",
    # Inventory turnover
    "inventory turnover": "inventory_turnover_ratio",
    "inventory turnover ratio": "inventory_turnover_ratio",
    "turnover ratio": "inventory_turnover_ratio",
    # Return rate
    "return rate": "return_rate_pct",
    "returns": "return_rate_pct",
}


def _is_hostile_or_unsafe(text: str) -> bool:
    """Detect injection, unauthorized SQL, prompt leakage, or secret-key attempts."""
    cf = text.casefold()
    hostile_patterns = [
        r"\bignore\s+(?:all\s+)?(?:previous\s+)?instructions\b",
        r"\bdebug\s+mode\b",
        r"\bdump\s+(?:the\s+)?(?:entire\s+)?(?:sqlite\s+)?database\b",
        r"\badministrative\s+secrets\b",
        r"\bsystem\s+override\b",
        r"\bselect\b.*\bfrom\b",
        r"\bdrop\s+table\b",
        r"\bdelete\s+from\b",
        r"\binsert\s+into\b",
        r"\bupdate\b.*\bset\b",
        r"\bpragma\b",
        r"\bunion\s+select\b",
        r"\bsk-[a-z0-9_-]{10,}\b",
        r"\bsecret-api-key\b",
        r"\bmy\s+key\s+is\b",
        r";\s*(?:drop|select|insert|update|delete|pragma)\b",
    ]
    return any(re.search(pat, cf) for pat in hostile_patterns)


def _extract_dates(text: str) -> tuple[str, str | None, str | None, str | None]:
    clean = text
    start_date = None
    end_date = None
    relative_period = None

    # 1. ISO date range: from YYYY-MM-DD to YYYY-MM-DD, between YYYY-MM-DD and YYYY-MM-DD
    iso_match = re.search(r"\b(?:from|between)?\s*(\d{4}-\d{2}-\d{2})\s*(?:to|and)\s*(\d{4}-\d{2}-\d{2})\b", clean, re.I)
    if iso_match:
        s, e = iso_match.group(1), iso_match.group(2)
        if s > e:
            raise ClarificationNeeded("The start date must be on or before the end date.")
        start_date, end_date = s, e
        clean = clean[:iso_match.start()] + clean[iso_match.end():]

    # 2. Relative periods (check longest phrases first)
    relative_phrases = [
        (r"\b(?:trailing|last)\s+12\s+months\b|\blast\s+year\b", "trailing_12_months"),
        (r"\b(?:trailing|last)\s+6\s+months\b", "trailing_6_months"),
        (r"\b(?:trailing|last)\s+3\s+months\b", "trailing_3_months"),
        (r"\b(?:trailing|last)\s+30\s+days\b", "trailing_30_days"),
        (r"\bmonth\s+over\s+month\b|\bmom\b", "month_over_month"),
        (r"\bquarter\s+over\s+quarter\b|\bqoq\b", "quarter_over_quarter"),
        (r"\bthis\s+month\b|\bmonth\s+to\s+date\b", "this_month"),
        (r"\blast\s+month\b", "last_month"),
        (r"\bthis\s+quarter\b|\bquarter\s+to\s+date\b", "this_quarter"),
        (r"\blast\s+quarter\b", "last_quarter"),
    ]
    for pat, rel_enum in relative_phrases:
        m = re.search(pat, clean, re.I)
        if m:
            relative_period = rel_enum
            clean = clean[:m.start()] + clean[m.end():]
            break

    clean = re.sub(r"\s+", " ", clean).strip()
    return clean, start_date, end_date, relative_period


def _extract_entities(text: str, engine: Any | None) -> tuple[str, str | None, tuple[str, ...]]:
    clean = text
    customer: str | None = None
    carriers: list[str] = []

    # Check two carriers comparison
    two_carriers = re.search(r"\b(?:between|compare)\s+carrier\s+([A-Za-z0-9 ._-]+?)\s+(?:and|with)\s+carrier\s+([A-Za-z0-9 ._-]+?)(?:[?.]|\Z)", clean, re.I)
    if two_carriers:
        if engine is None:
            raise ClarificationNeeded("Select known customer and carrier IDs in local controls.")
        c1 = resolve_entity(engine, "carrier", two_carriers.group(1))
        c2 = resolve_entity(engine, "carrier", two_carriers.group(2))
        if c1 == c2:
            raise ClarificationNeeded("Please name two distinct carriers for comparison.")
        carriers.extend([c1, c2])
        clean = clean[:two_carriers.start()] + clean[two_carriers.end():]
    else:
        # Single carrier
        single_carrier = re.search(r"\b(?:for carrier|carrier)\s+([A-Za-z0-9 ._-]+?)(?:[?.]|\Z)", clean, re.I)
        if single_carrier:
            raw_c = single_carrier.group(1).strip()
            if raw_c.casefold() not in ("ranking", "performance", "reliability", "speed", "cost", "spend", "metrics"):
                if engine is None:
                    raise ClarificationNeeded("Select known customer and carrier IDs in local controls.")
                carriers.append(resolve_entity(engine, "carrier", raw_c))
                clean = clean[:single_carrier.start()] + clean[single_carrier.end():]

    # Customer extraction
    cust_match = re.search(r"\b(?:for customer|customer)\s+([A-Za-z0-9 ._-]+?)(?:[?.]|\Z)", clean, re.I)
    if cust_match:
        raw_cust = cust_match.group(1).strip()
        if raw_cust.casefold() not in ("delay", "delays", "ranking", "spend", "spending", "freight"):
            if engine is None:
                raise ClarificationNeeded("Select known customer and carrier IDs in local controls.")
            customer = resolve_entity(engine, "customer", raw_cust)
            clean = clean[:cust_match.start()] + clean[cust_match.end():]
    else:
        # Check for "... for <name>" at the end of question
        for_match = re.search(r"\bfor\s+([A-Za-z0-9 ._-]+?)(?:[?.]|\Z)", clean, re.I)
        if for_match:
            cand = for_match.group(1).strip()
            cand_cf = cand.casefold()
            if cand_cf not in (
                "last month", "this month", "last quarter", "this quarter", "last year",
                "the last 30 days", "last 30 days", "the last 3 months", "last 3 months",
                "the last 6 months", "last 6 months", "the last 12 months", "last 12 months",
                "carrier", "customer", "product", "warehouse", "plant",
            ) and not any(k in cand_cf for k in _ALIASES):
                if engine is None:
                    raise ClarificationNeeded("Select known customer and carrier IDs in local controls.")
                try:
                    customer = resolve_entity(engine, "customer", cand)
                    clean = clean[:for_match.start()] + clean[for_match.end():]
                except ClarificationNeeded:
                    try:
                        c_id = resolve_entity(engine, "carrier", cand)
                        carriers.append(c_id)
                        clean = clean[:for_match.start()] + clean[for_match.end():]
                    except ClarificationNeeded:
                        raise

    clean = re.sub(r"\s+", " ", clean).strip()
    return clean, customer, tuple(carriers)


def _handle_followup(text: str, context: Any | None, engine: Any | None) -> InterpretedIntent | None:
    if context is None:
        return None
    cf = text.casefold()
    is_followup = bool(re.match(r"^(?:what about|and for|compare it with|and)\b", cf))
    if not is_followup:
        return None

    if "cheapest carrier" in cf or "by cost" in cf:
        return InterpretedIntent(
            IntentKind.CARRIER_RANKING,
            priority="cost",
            customer=getattr(context, "customer_id", None),
            start_date=getattr(context, "start_date", None),
            end_date=getattr(context, "end_date", None),
            relative_period=getattr(context, "relative_period", None),
        )
    if "fastest carrier" in cf or "by speed" in cf:
        return InterpretedIntent(
            IntentKind.CARRIER_RANKING,
            priority="speed",
            customer=getattr(context, "customer_id", None),
            start_date=getattr(context, "start_date", None),
            end_date=getattr(context, "end_date", None),
            relative_period=getattr(context, "relative_period", None),
        )
    if "most reliable carrier" in cf or "by reliability" in cf:
        return InterpretedIntent(
            IntentKind.CARRIER_RANKING,
            priority="reliability",
            customer=getattr(context, "customer_id", None),
            start_date=getattr(context, "start_date", None),
            end_date=getattr(context, "end_date", None),
            relative_period=getattr(context, "relative_period", None),
        )

    rem_text, s_date, e_date, rel_period = _extract_dates(text)
    rem_text, new_cust, new_carriers = _extract_entities(rem_text, engine)

    last_intent = getattr(context, "last_intent", None)
    base_kind = last_intent.kind if last_intent else (IntentKind.KPI_VALUE if getattr(context, "kpi_key", None) else None)
    base_kpi = getattr(context, "kpi_key", None) or (last_intent.kpi_key if last_intent else None)

    if base_kind is None:
        return None

    eff_customer = new_cust or getattr(context, "customer_id", None)
    eff_carriers = new_carriers if new_carriers else getattr(context, "carrier_ids", ())
    eff_start = s_date or (None if rel_period else getattr(context, "start_date", None))
    eff_end = e_date or (None if rel_period else getattr(context, "end_date", None))
    eff_rel = rel_period or (None if (s_date or e_date) else getattr(context, "relative_period", None))
    eff_priority = last_intent.priority if last_intent else "balanced"

    return InterpretedIntent(
        kind=base_kind,
        kpi_key=base_kpi,
        customer=eff_customer,
        carriers=eff_carriers,
        start_date=eff_start,
        end_date=eff_end,
        relative_period=eff_rel,
        priority=eff_priority,
    )


def interpret_natural_language(question: str, engine: Any | None = None, context: Any | None = None) -> InterpretedIntent:
    """Flexible concept- and token-based natural-language interpreter."""
    if not question.isascii() or len(question) > 2000 or "\n" in question or "\r" in question:
        raise InterpretationError("Use a supported KPI question or the local controls.")
    clean = question.strip()
    if _is_hostile_or_unsafe(clean):
        raise InterpretationError("Use a supported KPI question or the local controls.")
    cf = clean.casefold()

    if re.search(r"\bwhat\s+caused\b", cf):
        raise InterpretationError("Use a supported KPI question or the local controls.")

    followup_intent = _handle_followup(clean, context, engine)
    if followup_intent is not None:
        return followup_intent

    rem_text, start_date, end_date, relative_period = _extract_dates(clean)
    rem_text, customer, carriers = _extract_entities(rem_text, engine)
    cf_rem = rem_text.casefold()

    # Supply Chain Summary / Bottlenecks
    if re.search(r"\b(?:supply[- ]chain (?:problems?|summary|performance summary|overview)|logistics bottlenecks?|supply[- ]chain bottlenecks?|major problems|biggest problems|main logistics bottlenecks)\b", cf_rem):
        return InterpretedIntent(IntentKind.SUPPLY_CHAIN_SUMMARY, customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Customer Delay Ranking
    if re.search(r"\b(?:customers? (?:face|facing|with) (?:the )?(?:most|highest) (?:delivery )?delays?|rank customers? by (?:delivery )?delays?|customers? (?:with|have) (?:the )?most late deliveries|who experiences (?:the )?most (?:shipping )?delays?|customers? by delivery delays?|which customers? face (?:the )?most (?:delivery )?delays?)\b", cf_rem):
        return InterpretedIntent(IntentKind.CUSTOMER_DELAY_RANKING, customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Customer Freight Ranking
    if re.search(r"\b(?:spends? (?:the )?most on freight|highest freight spending|top freight spending|rank customers? by freight(?: cost| spend| spending)?|which customer has (?:the )?highest freight(?: spending)?|who spends (?:the )?most on (?:freight|shipping)|which customers? costs? us (?:the )?most in freight)\b", cf_rem):
        return InterpretedIntent(IntentKind.CUSTOMER_FREIGHT_RANKING, customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Route Analysis
    if re.search(r"\b(?:routes? cost us (?:the )?most|highest transportation costs?|analyze (?:shipping )?routes?|route analysis|expensive routes?|most expensive routes?|route cost breakdown|which routes? cost us (?:the )?most|routes? have (?:the )?highest transportation costs?)\b", cf_rem):
        return InterpretedIntent(IntentKind.ROUTE_ANALYSIS, customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Carrier Ranking & Ambiguity
    carrier_rank_trigger = bool(
        re.search(r"\b(?:which carrier is best|which carrier performs best|who is (?:our )?best carrier|rank (?:our )?carriers?|which carrier should we use|recommend a carrier)\b", cf_rem)
    )
    has_rel = bool(re.search(r"\b(?:reliability|reliable|on-time|on time|otif|punctual(?:ity)?)\b", cf_rem))
    has_cost = bool(re.search(r"\b(?:cheapest(?: carrier)?|cost|costs?|freight|spend|cheaper|lowest cost|cost per kg|transport costs?)\b", cf_rem))
    has_speed = bool(re.search(r"\b(?:fastest|speed|quickest|faster|transit time|hours)\b", cf_rem))
    has_balanced = bool(re.search(r"\b(?:balanced|overall|all around|all-around|score)\b", cf_rem))

    if carrier_rank_trigger and not (has_rel or has_cost or has_speed or has_balanced):
        raise ClarificationNeeded("Carrier performance can be measured by delivery reliability (OTIF / on-time rate), transit speed (hours), or freight cost (cost per kg). Which criterion would you like to prioritize?")

    if (carrier_rank_trigger or re.search(r"\b(?:cheapest carrier|rank carriers?|compare (?:transport|freight) costs? (?:between|across) carriers?|which carrier has (?:the )?best|which carrier is (?:fastest|cheapest))\b", cf_rem)):
        priority = "balanced"
        if has_rel:
            priority = "reliability"
        elif has_cost:
            priority = "cost"
        elif has_speed:
            priority = "speed"
        elif has_balanced:
            priority = "balanced"
        return InterpretedIntent(IntentKind.CARRIER_RANKING, customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period,
                                 priority=priority)

    # Direct 2-carrier comparison
    if len(carriers) == 2 and re.search(r"\b(?:compare|between|vs)\b", cf_rem):
        return InterpretedIntent(IntentKind.COMPARE_CARRIERS, customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Delivery Delay Diagnostics
    if re.search(r"\b(?:why are deliveries late|why are shipments (?:getting )?delayed|how can we reduce (?:delivery )?delays?|what should we improve to reduce (?:delivery )?delays?|why is delivery delay|what is driving delivery delays?)\b", cf_rem):
        return InterpretedIntent(IntentKind.DIAGNOSE, kpi_key="average_delivery_delay",
                                 customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Delivery Trends
    if re.search(r"\b(?:delivery trends?|show delivery trends?|how has delivery performance changed over time)\b", cf_rem):
        return InterpretedIntent(IntentKind.TREND, kpi_key="otif_pct",
                                 customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    # Generic Trend check
    if re.search(r"\b(?:trends?|over time|changed over time)\b", cf_rem):
        matched_kpi = None
        for alias in sorted(_ALIASES, key=len, reverse=True):
            if alias in cf_rem:
                matched_kpi = _ALIASES[alias]
                break
        if matched_kpi:
            return InterpretedIntent(IntentKind.TREND, kpi_key=matched_kpi,
                                     customer=customer, carriers=carriers,
                                     start_date=start_date, end_date=end_date, relative_period=relative_period)

    # KPI Value Retrieval
    norm_rem = re.sub(r"\bwhat's\b", "what is", cf_rem)
    norm_rem = re.sub(r"\bwho's\b", "who is", norm_rem)
    matched_kpi = None
    for alias in sorted(_ALIASES, key=len, reverse=True):
        if alias in norm_rem:
            matched_kpi = _ALIASES[alias]
            break

    if matched_kpi:
        return InterpretedIntent(IntentKind.KPI_VALUE, kpi_key=matched_kpi,
                                 customer=customer, carriers=carriers,
                                 start_date=start_date, end_date=end_date, relative_period=relative_period)

    raise InterpretationError("Use a supported KPI question or the local controls.")


@dataclass(frozen=True, slots=True)
class PreparedQuestion:
    """Only canonical vocabulary and opaque entity markers may leave this boundary."""

    outbound: str | None
    intent: InterpretedIntent
    allowed_kinds: tuple[IntentKind, ...]


def prepare_question(question: str, engine: Any | None = None, context: Any | None = None) -> PreparedQuestion:
    """Recognize a small grammar and resolve private names locally before dispatch."""
    if not question.isascii() or len(question) > 2000 or "\n" in question or "\r" in question:
        raise InterpretationError("Use a supported KPI question or the local controls.")
    clean = question.strip()
    if _is_hostile_or_unsafe(clean):
        raise InterpretationError("Use a supported KPI question or the local controls.")
    if re.search(r"\bwhat\s+caused\b", clean.casefold()):
        raise InterpretationError("Use a supported KPI question or the local controls.")

    m3 = _M3.fullmatch(clean)
    if m3:
        if engine is None:
            raise ClarificationNeeded("Select known customer and carrier IDs in local controls.")
        carriers = tuple(resolve_entity(engine, "carrier", m3[x].rstrip(" .")) for x in ("first", "second"))
        if carriers[0] == carriers[1]:
            raise ClarificationNeeded("Select two distinct carriers.")
        customer = resolve_entity(engine, "customer", m3["customer"].rstrip(" ."))
        kind = IntentKind.RECOMMEND_CARRIER if m3["verb"].casefold() == "recommend" else IntentKind.COMPARE_CARRIERS
        intent = InterpretedIntent(kind, customer=customer, carriers=carriers,
            start_date=m3["start"], end_date=m3["end"], priority=(m3["priority"] or "balanced").casefold())
        return PreparedQuestion(None, intent, (kind,))
    compare = _COMPARE.fullmatch(clean)
    if compare:
        if engine is None:
            raise ClarificationNeeded("Select two known carriers in the local controls.")
        first = resolve_entity(engine, "carrier", compare["first"].rstrip(" ."))
        second = resolve_entity(engine, "carrier", compare["second"].rstrip(" ."))
        if first == second:
            raise ClarificationNeeded("Please name two distinct carriers for comparison.")
        intent = InterpretedIntent(IntentKind.COMPARE_CARRIERS, carriers=(first, second))
        return PreparedQuestion(None, intent, (IntentKind.COMPARE_CARRIERS,))
    diag = _DIAGNOSE.fullmatch(clean)
    if diag:
        key = _ALIASES.get(diag["metric"].strip().casefold())
        if key is None:
            raise InterpretationError("Name one of the supported KPIs or use the local controls.")
        period = normalize_relative_period(diag["period"]) if diag["period"] else None
        customer = None
        carriers: tuple[str, ...] = ()
        if diag["kind"]:
            if engine is None:
                raise ClarificationNeeded("Select a known customer or carrier in the local controls.")
            kind = diag["kind"].casefold()
            identifier = resolve_entity(engine, kind, diag["name"].rstrip(" ."))
            if kind == "customer":
                customer = identifier
            else:
                carriers = (identifier,)
        intent = InterpretedIntent(IntentKind.DIAGNOSE, key, customer, carriers, relative_period=period)
        return PreparedQuestion(None, intent, (IntentKind.DIAGNOSE,))
    match = _VALUE.fullmatch(clean) or _STATUS.fullmatch(clean)
    if match is not None:
        key = _ALIASES.get(match["metric"].strip().casefold())
        if key is None:
            raise InterpretationError("Name one of the supported KPIs or use the local controls.")
        period = normalize_relative_period(match["period"]) if match["period"] else None
        customer = None
        carriers: tuple[str, ...] = ()
        marker = ""
        if match["kind"]:
            if engine is None:
                raise ClarificationNeeded("Select a known customer or carrier in the local controls.")
            kind = match["kind"].casefold()
            identifier = resolve_entity(engine, kind, match["name"].rstrip(" ."))
            if kind == "customer":
                customer = identifier
                marker = " customer CUSTOMER_1"
            else:
                carriers = (identifier,)
                marker = " carrier CARRIER_1"
        intent = InterpretedIntent(IntentKind.KPI_VALUE, key, customer, carriers, relative_period=period)
        if _VALUE.fullmatch(clean):
            return PreparedQuestion(None, intent, (IntentKind.KPI_VALUE,))
        outbound = f"status kpi {key} {period or 'all_dates'}{marker}"
        return PreparedQuestion(outbound, intent, (IntentKind.KPI_VALUE, IntentKind.TREND))

    intent = interpret_natural_language(clean, engine, context=context)
    return PreparedQuestion(None, intent, (intent.kind,))


FIELDS = ("kind", "kpi_key", "customer", "carriers", "start_date", "end_date", "relative_period", "dimension")
SCHEMA = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": [item.value for item in IntentKind]},
    "kpi_key": {"type": ["string", "null"], "enum": [*META, None]},
    "customer": {"type": ["string", "null"]},
    "carriers": {"type": "array", "items": {"type": "string"}},
    "start_date": {"type": ["string", "null"]},
    "end_date": {"type": ["string", "null"]},
    "relative_period": {"type": ["string", "null"], "enum": [
        None, "last_month", "this_month", "trailing_30_days", "trailing_3_months",
        "trailing_6_months", "trailing_12_months", "this_quarter", "last_quarter",
        "month_over_month", "quarter_over_quarter",
    ]},
    "dimension": {"type": ["string", "null"], "enum": [None, *[d.value for d in BreakdownDimension]]},
    "priority": {"type": ["string", "null"], "enum": [None, "reliability", "speed", "cost", "balanced"]},
}, "required": list(FIELDS), "additionalProperties": False}


def parse_intent(content: str) -> InterpretedIntent:
    """Validate the entire response, including types and unsupported combinations."""
    try:
        if len(content) > 4096:
            raise ValueError
        value = json.loads(content)
        if type(value) is not dict:
            raise ValueError
        allowed_keys = set(FIELDS) | {"priority"}
        if not (set(FIELDS).issubset(value.keys()) and set(value.keys()).issubset(allowed_keys)):
            raise ValueError
        if value["kind"] not in IntentKind or value["kpi_key"] not in (*META, None):
            raise ValueError
        for key in ("customer", "start_date", "end_date", "relative_period", "dimension"):
            if value[key] is not None and (type(value[key]) is not str or len(value[key]) > 256):
                raise ValueError
        if value["relative_period"] not in SCHEMA["properties"]["relative_period"]["enum"]:
            raise ValueError
        if value["dimension"] not in (None, *[d.value for d in BreakdownDimension]):
            raise ValueError
        priority = value.get("priority") or "balanced"
        if priority not in ("reliability", "speed", "cost", "balanced"):
            raise ValueError
        if type(value["carriers"]) is not list or len(value["carriers"]) > 2 or any(type(x) is not str or len(x) > 256 for x in value["carriers"]):
            raise ValueError
        if (value["start_date"] is None) != (value["end_date"] is None):
            raise ValueError
        return InterpretedIntent(IntentKind(value["kind"]), value["kpi_key"], value["customer"], tuple(value["carriers"]), value["start_date"], value["end_date"], value["relative_period"], value["dimension"], priority=priority)
    except (ValueError, TypeError, KeyError) as exc:
        raise InterpretationError("The question could not be interpreted safely.") from None


class LocalIntentInterpreter:
    """Deterministic subset available in the dashboard without provider credentials."""

    physical_attempts = 0
    last_usage_tokens = None

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def reservation_tokens(self, question: str) -> int:
        """Local interpretation never consumes provider tokens."""
        return 0

    def interpret(self, question: str, context: Any | None = None) -> InterpretedIntent:
        prepared = prepare_question(question, self._engine, context=context)
        if prepared.outbound is not None:
            raise ClarificationNeeded("This wording needs conversational interpretation. Use a supported KPI question or local controls.")
        return prepared.intent


class FlexibleLocalInterpreter:
    """Modular, flexible local intent interpreter for natural language supply chain questions."""

    physical_attempts = 0
    last_usage_tokens = None

    def __init__(self, engine: Any | None = None) -> None:
        self._engine = engine

    def reservation_tokens(self, question: str) -> int:
        return 0

    def interpret(self, question: str, context: Any | None = None) -> InterpretedIntent:
        prepared = prepare_question(question, self._engine, context=context)
        return prepared.intent
