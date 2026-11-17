"""Deterministic carrier recommendation policy over PRD §16.3 comparison evidence.

Implements PRD §16.3:
- Primary metric: cost per kg (always shown first and carries priority).
- Output: top three carriers for cost (lowest, 2nd, 3rd), speed (fastest, 2nd, 3rd),
  and OTIF (highest, 2nd, 3rd; on-time tie-break), each with evidence IDs.
- With one carrier in the group, show its rate without a ranking.
- Stale rate warnings when latest shipment is older than 6 months.
- Differing vehicle types note: direct comparison may not be like-for-like.
- Optional history-based total estimate (cost per kg * quantity).
- Removed old M3 gates: minimum 30 shipments, 70% coverage floor, and currency confirmation block.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping

from supply_chain_analytics.chatbot.carrier_comparison import (
    CarrierMeasure,
    POLICY_VERSION,
)


@dataclass(frozen=True, slots=True)
class CarrierRankEntry:
    """Individual carrier entry within a top-3 ranking table."""

    rank: int
    carrier_id: str
    metric_key: str
    value: Decimal | None
    evidence_id: str
    shipment_count: int
    date_range: tuple[date | None, date | None]
    is_stale: bool = False
    estimated_total: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Recommendation:
    """Structured, verifiable recommendation outcome per PRD §16.3."""

    status: str  # "RECOMMENDED", "SINGLE_CARRIER", "TIE", "PARETO_TRADEOFF", "NO_DATA", "INSUFFICIENT_EVIDENCE"
    carriers: tuple[str, ...]
    scores: tuple[tuple[str, Decimal], ...]
    reasons: tuple[str, ...]
    policy_version: str = POLICY_VERSION
    references: tuple[tuple[str, str, str], ...] = ()
    rankings: Mapping[str, tuple[CarrierRankEntry, ...]] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    quantity: Decimal | None = None
    # carrier_id -> current QuotedRate or None ("no quote on file"); display only, never used for ranking.
    quotes: Mapping[str, Any] = field(default_factory=dict)


def recommend(
    measures: tuple[CarrierMeasure, ...],
    priority: str = "cost",
    *,
    weights: Mapping[str, Decimal] | None = None,
    common_currency_confirmed: bool = False,
    quantity: Decimal | None = None,
) -> Recommendation:
    """Compute top 3 rankings and optimal recommendation per PRD §16.3."""
    if not measures:
        return Recommendation(
            status="NO_DATA",
            carriers=(),
            scores=(),
            reasons=("NO_CARRIER_DATA_FOR_ROUTE",),
            policy_version=POLICY_VERSION,
        )

    carriers = sorted({m.carrier_id for m in measures})
    refs = tuple((m.carrier_id, m.key, m.evidence_id) for m in measures)

    # 1. Single carrier in group -> show rate without a ranking
    if len(carriers) == 1:
        cid = carriers[0]
        cost_m = next((m for m in measures if m.carrier_id == cid and m.key == "freight_cost_per_kg"), None)
        reasons: list[str] = []
        warnings: list[str] = []
        notes: list[str] = []

        if cost_m is not None:
            reasons.append(
                f"{cid}:freight_cost_per_kg={cost_m.raw};eligible={cost_m.eligible};"
                f"date_range=({cost_m.earliest_date},{cost_m.latest_date})"
            )
            if cost_m.is_stale:
                warnings.append(
                    f"STALE_RATE_WARNING: Latest shipment for carrier '{cid}' was on {cost_m.latest_date}, "
                    "which is older than configured recency window."
                )
            if quantity is not None and cost_m.estimated_total is not None:
                reasons.append(
                    f"Estimated total for {quantity} kg: {cost_m.estimated_total} "
                    "(history-based estimate, not a quote)."
                )

        return Recommendation(
            status="SINGLE_CARRIER",
            carriers=(cid,),
            scores=(),
            reasons=tuple(reasons),
            policy_version=POLICY_VERSION,
            references=refs,
            rankings={},
            warnings=tuple(warnings),
            notes=tuple(notes),
            quantity=quantity,
        )

    # 2. Multi-carrier: Compute Top 3 for Cost, Speed, and OTIF
    # A. Cost Ranking (lowest cost per kg is rank 1)
    cost_measures = [m for m in measures if m.key == "freight_cost_per_kg" and m.raw is not None]
    cost_sorted = sorted(cost_measures, key=lambda m: (m.raw, m.carrier_id))[:3]
    cost_ranks = tuple(
        CarrierRankEntry(
            rank=idx + 1,
            carrier_id=m.carrier_id,
            metric_key=m.key,
            value=m.raw,
            evidence_id=m.evidence_id,
            shipment_count=m.eligible,
            date_range=(m.earliest_date, m.latest_date),
            is_stale=m.is_stale,
            estimated_total=m.estimated_total,
        )
        for idx, m in enumerate(cost_sorted)
    )

    # B. Speed Ranking (fastest / lowest transit time hours is rank 1)
    speed_measures = [m for m in measures if m.key == "average_transit_time" and m.raw is not None]
    speed_sorted = sorted(speed_measures, key=lambda m: (m.raw, m.carrier_id))[:3]
    speed_ranks = tuple(
        CarrierRankEntry(
            rank=idx + 1,
            carrier_id=m.carrier_id,
            metric_key=m.key,
            value=m.raw,
            evidence_id=m.evidence_id,
            shipment_count=m.eligible,
            date_range=(m.earliest_date, m.latest_date),
            is_stale=m.is_stale,
        )
        for idx, m in enumerate(speed_sorted)
    )

    # C. OTIF Ranking (highest OTIF % is rank 1; tie-break on on_time_delivery_pct)
    ontime_map = {
        m.carrier_id: (m.raw or Decimal(0))
        for m in measures
        if m.key == "on_time_delivery_pct"
    }
    otif_measures = [m for m in measures if m.key == "otif_pct" and m.raw is not None]
    otif_sorted = sorted(
        otif_measures,
        key=lambda m: (-m.raw, -ontime_map.get(m.carrier_id, Decimal(0)), m.carrier_id),
    )[:3]
    otif_ranks = tuple(
        CarrierRankEntry(
            rank=idx + 1,
            carrier_id=m.carrier_id,
            metric_key=m.key,
            value=m.raw,
            evidence_id=m.evidence_id,
            shipment_count=m.eligible,
            date_range=(m.earliest_date, m.latest_date),
            is_stale=m.is_stale,
        )
        for idx, m in enumerate(otif_sorted)
    )

    rankings: dict[str, tuple[CarrierRankEntry, ...]] = {
        "cost": cost_ranks,
        "speed": speed_ranks,
        "otif": otif_ranks,
    }

    # 3. Determine Winner(s) by selected Priority
    priority_clean = priority.casefold().strip()
    if priority_clean in ("cost", "freight_cost_per_kg"):
        best_val = cost_ranks[0].value if cost_ranks else None
        winners = tuple(r.carrier_id for r in cost_ranks if r.value == best_val)
    elif priority_clean in ("speed", "average_transit_time"):
        best_val = speed_ranks[0].value if speed_ranks else None
        winners = tuple(r.carrier_id for r in speed_ranks if r.value == best_val)
    elif priority_clean in ("otif", "reliability", "otif_pct"):
        best_val = otif_ranks[0].value if otif_ranks else None
        tied_otif = [r for r in otif_ranks if r.value == best_val]
        if len(tied_otif) > 1:
            best_ontime = max(ontime_map.get(r.carrier_id, Decimal(0)) for r in tied_otif)
            winners = tuple(r.carrier_id for r in tied_otif if ontime_map.get(r.carrier_id, Decimal(0)) == best_ontime)
        else:
            winners = tuple(r.carrier_id for r in tied_otif)
    elif priority_clean == "balanced":
        # Pareto dominance among cost (lower), speed (lower), otif (higher)
        c_vals = {c: {m.key: m.raw for m in measures if m.carrier_id == c} for c in carriers}

        def dominates(a: str, b: str) -> bool:
            a_c, b_c = c_vals[a].get("freight_cost_per_kg"), c_vals[b].get("freight_cost_per_kg")
            a_s, b_s = c_vals[a].get("average_transit_time"), c_vals[b].get("average_transit_time")
            a_o, b_o = c_vals[a].get("otif_pct"), c_vals[b].get("otif_pct")
            if any(v is None for v in (a_c, b_c, a_s, b_s, a_o, b_o)):
                return False
            at_least_as_good = (a_c <= b_c) and (a_s <= b_s) and (a_o >= b_o)
            strictly_better = (a_c < b_c) or (a_s < b_s) or (a_o > b_o)
            return at_least_as_good and strictly_better

        frontier = tuple(c for c in carriers if not any(dominates(other, c) for other in carriers if other != c))
        winners = frontier
    else:
        # Default fallback to cost priority
        best_val = cost_ranks[0].value if cost_ranks else None
        winners = tuple(r.carrier_id for r in cost_ranks if r.value == best_val)

    # 4. Status
    if priority_clean == "balanced" and len(winners) > 1:
        # Check if identical metrics
        c_vals = {c: {m.key: m.raw for m in measures if m.carrier_id == c} for c in carriers}
        first = c_vals[winners[0]]
        if all(c_vals[w] == first for w in winners[1:]):
            status = "TIE"
        else:
            status = "PARETO_TRADEOFF"
    elif len(winners) > 1:
        status = "TIE"
    else:
        status = "RECOMMENDED"

    # 5. Vehicle types differ check
    all_v_types = set()
    for m in measures:
        all_v_types.update(m.vehicle_types)
    notes: list[str] = []
    if len(all_v_types) > 1:
        notes.append(
            f"When vehicle types differ, direct comparison may not be like-for-like "
            f"(vehicle types: {', '.join(sorted(all_v_types))})."
        )

    # 6. Recency warnings
    warnings_list: list[str] = []
    stale_carriers = sorted({m.carrier_id for m in measures if m.is_stale})
    if stale_carriers:
        warnings_list.append(
            f"STALE_RATE_WARNING: Rates for carrier(s) {', '.join(stale_carriers)} reflect "
            "historical data older than configured recency window (6 months)."
        )

    # 7. Reasons
    reasons_list: list[str] = []
    for r in cost_ranks:
        reasons_list.append(
            f"{r.carrier_id}:cost_per_kg={r.value};eligible={r.shipment_count};evidence={r.evidence_id}"
        )
    if quantity is not None:
        reasons_list.append(
            f"Estimated total for quantity {quantity} kg is a history-based estimate, not a quote."
        )

    return Recommendation(
        status=status,
        carriers=winners,
        scores=(),
        reasons=tuple(reasons_list),
        policy_version=POLICY_VERSION,
        references=refs,
        rankings=rankings,
        warnings=tuple(warnings_list),
        notes=tuple(notes),
        quantity=quantity,
    )
