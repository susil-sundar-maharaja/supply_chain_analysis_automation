"""Local identity and date resolution for untrusted intent fields."""
from __future__ import annotations

from datetime import date
from typing import Callable

from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.periods import (
    PeriodKind,
    PeriodMode,
    PeriodSpecification,
    resolve_period_specification,
)


class ClarificationNeeded(ValueError):
    """A specific user choice is needed before an analytics request exists."""


def resolve_entity(engine: ReadOnlyAnalyticsEngine, kind: str, name: str) -> str:
    """Only a unique exact ID or normalized display name identifies a master."""
    clean_name = name.strip().rstrip(".,;!?")
    result = engine.execute(AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ENTITY_LOOKUP, entity_type=kind, query_text=clean_name, limit=1000,
    ))
    target = clean_name.casefold()
    names = {target, f"{kind} {target}"}
    exact = {str(item.supporting_evidence.cohort_info["entity_id"])
             for item in result.items
             if target in (str(item.supporting_evidence.cohort_info["entity_id"]).casefold(),
                           str(item.supporting_evidence.cohort_info["entity_name"]).strip().casefold())
             or str(item.supporting_evidence.cohort_info["entity_name"]).strip().casefold() in names}
    if len(exact) == 1:
        return exact.pop()
    if len(exact) > 1:
        matching_labels = sorted({str(item.supporting_evidence.cohort_info["entity_name"]) for item in result.items if str(item.supporting_evidence.cohort_info["entity_id"]) in exact})
        raise ClarificationNeeded(f"Multiple {kind}s match '{clean_name}': {', '.join(matching_labels)}. Please specify which one you mean.")

    # Check candidates matching substring lookup
    candidate_map = {
        str(item.supporting_evidence.cohort_info["entity_id"]): str(item.supporting_evidence.cohort_info["entity_name"])
        for item in result.items
        if target in str(item.supporting_evidence.cohort_info.get("entity_id", "")).casefold()
        or target in str(item.supporting_evidence.cohort_info.get("entity_name", "")).casefold()
    }
    if len(candidate_map) == 1:
        return next(iter(candidate_map.keys()))
    if len(candidate_map) > 1:
        matching_labels = sorted(set(candidate_map.values()))
        raise ClarificationNeeded(f"Multiple {kind}s match '{clean_name}': {', '.join(matching_labels)}. Please specify which one you mean.")

    raise ClarificationNeeded(f"Unknown {kind} '{clean_name}'. Please choose a known {kind} ID or name.")


def resolve_existing_id(engine: ReadOnlyAnalyticsEngine, kind: str, identifier: str) -> str:
    """Recheck inherited scope by ID only; a display-name match cannot remap it."""
    result = engine.execute(AnalyticsQueryRequest(
        operation=AnalyticsOperationType.ENTITY_LOOKUP, entity_type=kind,
        query_text=identifier, limit=1000,
    ))
    exact = {str(item.supporting_evidence.cohort_info["entity_id"])
             for item in result.items
             if str(item.supporting_evidence.cohort_info["entity_id"]).casefold() == identifier.casefold()}
    if len(exact) != 1:
        raise ClarificationNeeded(f"The previous {kind} is no longer available. Select it again.")
    return exact.pop()


def resolve_dates(start: str | None, end: str | None, relative: str | None,
                  clock: Callable[[], date]) -> tuple[date | None, date | None]:
    """Resolve start and end dates from explicit strings or approved relative periods."""
    if relative and (start or end):
        raise ClarificationNeeded("Please choose either explicit dates or a relative month.")
    if not relative and not start and not end:
        return (None, None)
    if (start is None) != (end is None):
        raise ClarificationNeeded("Please provide both start and end dates.")
    if start and end and not relative:
        try:
            d_start, d_end = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            raise ClarificationNeeded("Use YYYY-MM-DD for both dates.") from None
        if d_start > d_end:
            raise ClarificationNeeded("The start date must be on or before the end date.")
        return (d_start, d_end)

    try:
        spec = resolve_period_specification(relative=relative, clock=clock)
        return (spec.start_date, spec.end_date)
    except ValueError as exc:
        raise ClarificationNeeded("That relative period is not supported yet.") from exc
