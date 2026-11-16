"""Deterministic, evidence-backed corrective action catalog for observed KPI issues.

Maps verified diagnostic evidence and segment contributions to bounded operational
investigations. Never promises guaranteed improvements, financial savings, or unverified
causal fixes.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Sequence

from supply_chain_analytics.chatbot.contracts import (
    CorrectiveActionItem,
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    FindingLabel,
)
from supply_chain_analytics.kpi.metadata import META


# Direction where an increase indicates deterioration
_HIGHER_IS_WORSE = frozenset({
    "defect_rate_pct",
    "downtime_total",
    "downtime_average",
    "stockout_rate_pct",
    "reorder_breach_count",
    "reorder_breach_pct",
    "average_transit_time",
    "average_turnaround_time",
    "average_delivery_delay",
    "damage_pct",
    "total_freight_cost",
    "average_freight_cost",
    "freight_cost_per_kg",
})


def _is_deteriorating(kpi_key: str, delta: Decimal | None) -> bool:
    """Determine if a KPI movement represents operational deterioration."""
    if delta is None or delta == Decimal(0):
        return False
    if kpi_key in _HIGHER_IS_WORSE:
        return delta > Decimal(0)
    return delta < Decimal(0)


def match_actions(
    kpi_key: str,
    delta: Decimal | None,
    findings: Sequence[DiagnosticFinding],
    decomposition: DecompositionResult | None = None,
    *,
    sample_size: int = 0,
) -> tuple[CorrectiveActionItem, ...]:
    """Match verified diagnostic evidence to deterministic operational investigations.

    Returns empty tuple if evidence shows no deterioration, sample size is zero,
    or evidence is insufficient.
    """
    if kpi_key not in META or not _is_deteriorating(kpi_key, delta) or sample_size == 0:
        return ()

    evidence_ids: list[str] = []
    for f in findings:
        evidence_ids.extend(f.evidence_ids)

    # Top contributing segment if available
    top_seg_info = ""
    if decomposition and decomposition.segments:
        # Sort segments by worst effect
        sorted_segs = sorted(
            decomposition.segments,
            key=lambda s: s.total_effect if kpi_key in _HIGHER_IS_WORSE else -s.total_effect,
            reverse=True,
        )
        if sorted_segs:
            top = sorted_segs[0]
            top_seg_info = f" Lagging segment: {top.segment_value} (impact: {top.total_effect:+.2f})."

    confidence = EvidenceConfidence.HIGH if sample_size >= 30 else EvidenceConfidence.LOW_VOLUME
    limitations: list[DataLimitation] = []
    if sample_size < 30:
        limitations.append(
            DataLimitation(
                code="LOW_SAMPLE_ACTION",
                description=f"Action suggested on small sample size ({sample_size} records < 30).",
                impact="Exploratory recommendation; verify with larger volume before operational changes.",
            )
        )

    ev_tuple = tuple(dict.fromkeys(evidence_ids))
    actions: list[CorrectiveActionItem] = []

    # 1. Delivery Performance Domain
    if kpi_key == "otif_pct":
        # Check subcomponent signals from findings
        on_time_declined = any(
            f.label == FindingLabel.FACT and f.metric_name == "on_time_delivery_pct" and "decreased" in f.summary
            for f in findings
        )
        in_full_declined = any(
            f.label == FindingLabel.FACT and f.metric_name == "in_full_pct" and "decreased" in f.summary
            for f in findings
        )

        if on_time_declined or not in_full_declined:
            actions.append(
                CorrectiveActionItem(
                    action_id="ACT-DELIV-ONTIME-DISPATCH-V1",
                    observed_issue=f"OTIF declined by {abs(delta):.2f} pp.{top_seg_info}",
                    evidence_ids=ev_tuple,
                    possible_contributing_factor="Transit exceptions or pickup dispatch handover latency.",
                    suggested_investigation="Review carrier pickup handover timeliness and lane transit exceptions with logistics operations.",
                    accountable_role="Logistics Operations Manager",
                    follow_up_kpi="on_time_delivery_pct",
                    measurement_window_days=30,
                    guardrail_kpis=("total_freight_cost", "damage_pct"),
                    confidence=confidence,
                    limitations=tuple(limitations),
                )
            )
        if in_full_declined:
            actions.append(
                CorrectiveActionItem(
                    action_id="ACT-DELIV-INFULL-FULFILLMENT-V1",
                    observed_issue=f"OTIF declined with In-Full fulfillment shortfall.{top_seg_info}",
                    evidence_ids=ev_tuple,
                    possible_contributing_factor="Order line picking shortages or stock availability gaps at fulfillment warehouse.",
                    suggested_investigation="Audit order line fulfillment completeness and safety stock reorder thresholds for affected product categories.",
                    accountable_role="Warehouse Operations Manager",
                    follow_up_kpi="in_full_pct",
                    measurement_window_days=30,
                    guardrail_kpis=("stockout_rate_pct",),
                    confidence=confidence,
                    limitations=tuple(limitations),
                )
            )

    elif kpi_key == "on_time_delivery_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-DELIV-TRANSIT-LANE-V1",
                observed_issue=f"On-Time Delivery dropped by {abs(delta):.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Carrier lane transit delays or scheduling discrepancies against promised dates.",
                suggested_investigation="Audit transit exceptions on lagging lanes; review carrier SLA adherence and dispatch staging lead times.",
                accountable_role="Transport Logistics Lead",
                follow_up_kpi="on_time_delivery_pct",
                measurement_window_days=30,
                guardrail_kpis=("average_transit_time", "total_freight_cost"),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key == "in_full_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-DELIV-SHORT-SHIPMENT-V1",
                observed_issue=f"In-Full Delivery dropped by {abs(delta):.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Partial dispatches, inventory stockouts, or damaged goods deductions.",
                suggested_investigation="Audit picking reconciliation, verify inventory availability at dispatch, and inspect short-shipment SKUs.",
                accountable_role="Fulfillment Operations Lead",
                follow_up_kpi="in_full_pct",
                measurement_window_days=30,
                guardrail_kpis=("stockout_rate_pct", "damage_pct"),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    # 2. Manufacturing & Production Domain
    elif kpi_key == "production_attainment_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-PROD-ATTAINMENT-CAPACITY-V1",
                observed_issue=f"Production Attainment dropped by {abs(delta):.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Unplanned machine downtime, component staging delays, or shift productivity shortfalls.",
                suggested_investigation="Review plant shift scheduling, inspect maintenance logs for machine stoppage, and calibrate planned vs actual run rates.",
                accountable_role="Plant Production Manager",
                follow_up_kpi="production_attainment_pct",
                measurement_window_days=30,
                guardrail_kpis=("downtime_total", "defect_rate_pct"),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key == "schedule_adherence_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-PROD-ADHERENCE-PLANNING-V1",
                observed_issue=f"Production Schedule Adherence dropped by {abs(delta):.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Raw material arrival delays or overly optimistic completion scheduling lead times.",
                suggested_investigation="Audit upstream supplier delivery lead times and realign master production scheduling lead-time buffers.",
                accountable_role="Production Scheduling Lead",
                follow_up_kpi="schedule_adherence_pct",
                measurement_window_days=30,
                guardrail_kpis=("production_attainment_pct",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key in ("defect_rate_pct", "good_yield_pct"):
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-PROD-DEFECT-CALIBRATION-V1",
                observed_issue=f"Production Quality deteriorated (movement: {delta:+.2f} pp).{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Tooling wear, machine calibration drift, or defective raw materials.",
                suggested_investigation="Conduct tooling calibration on outlier lines and perform raw material quality correlation audit with suppliers.",
                accountable_role="Quality Assurance Lead",
                follow_up_kpi="defect_rate_pct",
                measurement_window_days=30,
                guardrail_kpis=("good_yield_pct", "production_attainment_pct"),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key in ("downtime_total", "downtime_average"):
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-PROD-DOWNTIME-PREVENTATIVE-V1",
                observed_issue=f"Production downtime increased by {delta:+.1f} minutes.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Unscheduled mechanical breakdowns or prolonged changeover intervals.",
                suggested_investigation="Review preventative maintenance adherence on lagging plants and evaluate changeover procedures.",
                accountable_role="Plant Maintenance Lead",
                follow_up_kpi="downtime_total",
                measurement_window_days=30,
                guardrail_kpis=("production_attainment_pct",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    # 3. Inventory & Fulfillment Domain
    elif kpi_key == "stockout_rate_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-INVENT-STOCKOUT-REORDER-V1",
                observed_issue=f"Stockout Rate increased by {delta:+.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Demand surges exceeding safety stock buffers or replenishment transit delays.",
                suggested_investigation="Review reorder point formulas, inspect replenishment transfer lead times, and recalibrate warehouse safety stock.",
                accountable_role="Inventory Planning Lead",
                follow_up_kpi="stockout_rate_pct",
                measurement_window_days=30,
                guardrail_kpis=("reorder_breach_pct",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key in ("reorder_breach_count", "reorder_breach_pct"):
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-INVENT-BREACH-REPLENISHMENT-V1",
                observed_issue=f"Reorder Level Breaches increased (movement: {delta:+.2f}).{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Lagging replenishment orders or mismatched inventory reorder thresholds.",
                suggested_investigation="Audit inventory replenishment trigger intervals and evaluate buffer stock sizing against actual dispatch velocity.",
                accountable_role="Warehouse Inventory Manager",
                follow_up_kpi="reorder_breach_pct",
                measurement_window_days=30,
                guardrail_kpis=("stockout_rate_pct",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    # 4. Logistics & Freight Domain
    elif kpi_key == "average_transit_time":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-FREIGHT-TRANSIT-LANE-V1",
                observed_issue=f"Average Transit Time increased by {delta:+.2f} hours.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Lane congestion, carrier routing deviations, or vehicle mechanical delays.",
                suggested_investigation="Review corridor transit hours by carrier and evaluate routing options on lagging origin-destination lanes.",
                accountable_role="Freight Operations Manager",
                follow_up_kpi="average_transit_time",
                measurement_window_days=30,
                guardrail_kpis=("average_delivery_delay", "total_freight_cost"),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key == "average_turnaround_time":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-FREIGHT-TURNAROUND-GATE-V1",
                observed_issue=f"Average Turnaround Time increased by {delta:+.2f} hours.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Dock congestion, loading gate delays, or staging paperwork bottlenecks.",
                suggested_investigation="Audit loading dock turnaround and check vehicle detention timestamps at dispatch facilities.",
                accountable_role="Warehouse Shipping Lead",
                follow_up_kpi="average_turnaround_time",
                measurement_window_days=30,
                guardrail_kpis=("average_transit_time",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key == "average_delivery_delay":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-FREIGHT-DELAY-EXCEPTION-V1",
                observed_issue=f"Average Delivery Delay increased by {delta:+.2f} days.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Recurring transit exceptions or unrealistic customer promise dates.",
                suggested_investigation="Conduct carrier SLA review for persistent delay lanes and evaluate lead-time buffers in promise dates.",
                accountable_role="Logistics Carrier Manager",
                follow_up_kpi="average_delivery_delay",
                measurement_window_days=30,
                guardrail_kpis=("on_time_delivery_pct",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key == "damage_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-FREIGHT-DAMAGE-PACKAGING-V1",
                observed_issue=f"In-Transit Damage increased by {delta:+.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Improper vehicle cargo strapping, carrier rough handling, or inadequate packaging standards.",
                suggested_investigation="Audit vehicle loading and strapping compliance by carrier, and review packaging durability for damaged SKUs.",
                accountable_role="Logistics Quality & Packaging Lead",
                follow_up_kpi="damage_pct",
                measurement_window_days=30,
                guardrail_kpis=("total_freight_cost",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key in ("total_freight_cost", "average_freight_cost", "freight_cost_per_kg"):
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-FREIGHT-RATE-STANDARDIZATION-V1",
                observed_issue=f"Freight Cost metric increased (movement: {delta:+.2f}).{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Rate escalation, higher LTL mix, or volume shifts away from contracted tiers.",
                suggested_investigation="Evaluate volume allocation across like-for-like carrier cohorts to verify rate competitiveness and load mix.",
                accountable_role="Freight Procurement Lead",
                follow_up_kpi="freight_cost_per_kg",
                measurement_window_days=30,
                guardrail_kpis=("otif_pct", "damage_pct"),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    elif kpi_key == "vehicle_utilization_pct":
        actions.append(
            CorrectiveActionItem(
                action_id="ACT-FREIGHT-UTILIZATION-CONSOLIDATION-V1",
                observed_issue=f"Vehicle Utilization dropped by {abs(delta):.2f} pp.{top_seg_info}",
                evidence_ids=ev_tuple,
                possible_contributing_factor="Under-loaded vehicle dispatches or vehicle type mismatch for shipped shipment weights.",
                suggested_investigation="Review shipment load consolidation policies and evaluate vehicle capacity assignments against typical order sizes.",
                accountable_role="Transport Planning Lead",
                follow_up_kpi="vehicle_utilization_pct",
                measurement_window_days=30,
                guardrail_kpis=("otif_pct",),
                confidence=confidence,
                limitations=tuple(limitations),
            )
        )

    return tuple(actions)
