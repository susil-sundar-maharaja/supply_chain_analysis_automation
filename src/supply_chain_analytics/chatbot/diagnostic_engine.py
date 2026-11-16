"""Deterministic diagnostic engine and exact decomposition mathematics.

Implements exact two-effect (Intensity + Population) rate-change decomposition,
strictly separates FACT / HYPOTHESIS / RECOMMENDATION findings, enforces order-line
grain safety on cross-domain joins, and prevents unfounded causal claims.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json
import sqlite3
from typing import Any, Mapping, Sequence

from supply_chain_analytics.chatbot.contracts import (
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    FindingLabel,
    SegmentDecomposition,
)
from supply_chain_analytics.chatbot.diagnostic_recipes import (
    DIAGNOSTIC_RECIPES,
    DiagnosticMetricType,
    DiagnosticRecipe,
    MeasurementGrain,
    get_recipe,
)
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension
from supply_chain_analytics.sqlite_poc_kpi import SPECS, _DIMENSION_COLUMNS, _dimension_sql, _where

DECIMAL_TOLERANCE = Decimal("1e-6")


def _evidence_id(prefix: str, *parts: object) -> str:
    """Generate a deterministic SHA-256 evidence identifier."""
    raw = json.dumps([str(p) for p in parts], separators=(",", ":"))
    return f"{prefix}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}"


def decompose_rate_change(
    kpi_key: str,
    dimension: BreakdownDimension,
    current_segments: Mapping[str, tuple[Decimal | int, Decimal | int | None]],
    baseline_segments: Mapping[str, tuple[Decimal | int, Decimal | int | None]],
    *,
    recipe: DiagnosticRecipe | None = None,
    tolerance: Decimal = DECIMAL_TOLERANCE,
) -> DecompositionResult:
    """Execute exact two-effect decomposition of rate change between current and baseline.

    For ratio-of-sums / percentage / average metrics:
      R_current = N_current / D_current
      R_baseline = N_baseline / D_baseline
      Total Change = R_current - R_baseline

    For each segment s:
      Numerator Effect = (N_s,current - N_s,baseline) / D_current
      Denominator Effect = N_s,baseline * (1 / D_current - 1 / D_baseline)
      Total Effect = Numerator Effect + Denominator Effect

    Summed segment total effects reconcile exactly to (R_current - R_baseline).
    For additive totals/counts (no denominator), direct segment deltas are summed.
    """
    if recipe is None:
        recipe = get_recipe(kpi_key)

    if dimension not in recipe.valid_dimensions:
        return DecompositionResult(
            kpi_key=kpi_key,
            dimension=dimension,
            current_value=None,
            baseline_value=None,
            total_change=None,
            segments=(),
            sum_numerator_effects=Decimal(0),
            sum_denominator_effects=Decimal(0),
            reconciled_change=Decimal(0),
            reconciliation_discrepancy=Decimal(0),
            is_reconciled=False,
            limitations=(
                DataLimitation(
                    code="UNSUPPORTED_BREAKDOWN",
                    description=f"Breakdown dimension {dimension.value!r} is not valid for {kpi_key}.",
                    impact="Decomposition suppressed; dimension unsupported.",
                ),
            ),
        )

    # Class A: Additive Sums (downtime_total, total_freight_cost, reorder_breach_count)
    if recipe.metric_type == DiagnosticMetricType.ADDITIVE_SUM:
        return _decompose_additive_sum(kpi_key, dimension, current_segments, baseline_segments)

    # Class B, C, D: Ratio / Percentage / Average Metrics
    scale = Decimal(100) if recipe.metric_type == DiagnosticMetricType.RATIO_PERCENTAGE else Decimal(1)

    all_keys = sorted(set(current_segments.keys()) | set(baseline_segments.keys()))
    if not all_keys:
        return DecompositionResult(
            kpi_key=kpi_key,
            dimension=dimension,
            current_value=None,
            baseline_value=None,
            total_change=None,
            segments=(),
            sum_numerator_effects=Decimal(0),
            sum_denominator_effects=Decimal(0),
            reconciled_change=Decimal(0),
            reconciliation_discrepancy=Decimal(0),
            is_reconciled=True,
            limitations=(
                DataLimitation(
                    code="NO_SEGMENTS",
                    description=f"No segments present for {kpi_key} along {dimension.value}.",
                    impact="Decomposition empty.",
                ),
            ),
        )

    total_n_current = sum((Decimal(current_segments[k][0]) for k in current_segments), Decimal(0))
    total_d_current = sum(
        (Decimal(current_segments[k][1]) for k in current_segments if current_segments[k][1] is not None),
        Decimal(0),
    )
    total_n_baseline = sum((Decimal(baseline_segments[k][0]) for k in baseline_segments), Decimal(0))
    total_d_baseline = sum(
        (Decimal(baseline_segments[k][1]) for k in baseline_segments if baseline_segments[k][1] is not None),
        Decimal(0),
    )

    if total_d_current == Decimal(0) or total_d_baseline == Decimal(0):
        return DecompositionResult(
            kpi_key=kpi_key,
            dimension=dimension,
            current_value=None if total_d_current == 0 else (total_n_current / total_d_current) * scale,
            baseline_value=None if total_d_baseline == 0 else (total_n_baseline / total_d_baseline) * scale,
            total_change=None,
            segments=(),
            sum_numerator_effects=Decimal(0),
            sum_denominator_effects=Decimal(0),
            reconciled_change=Decimal(0),
            reconciliation_discrepancy=Decimal(0),
            is_reconciled=False,
            limitations=(
                DataLimitation(
                    code="ZERO_DENOMINATOR",
                    description=(
                        f"Zero denominator in {'current' if total_d_current == 0 else 'baseline'} period "
                        f"(D_current={total_d_current}, D_baseline={total_d_baseline})."
                    ),
                    impact="Rate change and exact decomposition are mathematically undefined.",
                ),
            ),
        )

    current_val = (total_n_current / total_d_current) * scale
    baseline_val = (total_n_baseline / total_d_baseline) * scale
    total_change = current_val - baseline_val

    segment_results: list[SegmentDecomposition] = []
    sum_num_eff = Decimal(0)
    sum_den_eff = Decimal(0)

    # Difference in inverted denominators: (1/D_current - 1/D_baseline)
    inv_denom_diff = (Decimal(1) / total_d_current) - (Decimal(1) / total_d_baseline)

    for seg_key in all_keys:
        in_curr = seg_key in current_segments
        in_base = seg_key in baseline_segments

        n_c = Decimal(current_segments[seg_key][0]) if in_curr else Decimal(0)
        d_c = (
            Decimal(current_segments[seg_key][1])
            if in_curr and current_segments[seg_key][1] is not None
            else Decimal(0)
        )
        n_b = Decimal(baseline_segments[seg_key][0]) if in_base else Decimal(0)
        d_b = (
            Decimal(baseline_segments[seg_key][1])
            if in_base and baseline_segments[seg_key][1] is not None
            else Decimal(0)
        )

        status = "MATCHED" if in_curr and in_base else ("NEW_SEGMENT" if in_curr else "ABSENT_SEGMENT")

        rate_c = (n_c / d_c * scale) if d_c > 0 else None
        rate_b = (n_b / d_b * scale) if d_b > 0 else None
        rate_chg = (rate_c - rate_b) if (rate_c is not None and rate_b is not None) else None

        num_eff = ((n_c - n_b) / total_d_current) * scale
        den_eff = (n_b * inv_denom_diff) * scale
        tot_eff = num_eff + den_eff

        sum_num_eff += num_eff
        sum_den_eff += den_eff

        segment_results.append(
            SegmentDecomposition(
                segment_value=seg_key,
                current_numerator=n_c,
                current_denominator=d_c,
                baseline_numerator=n_b,
                baseline_denominator=d_b,
                current_rate=rate_c,
                baseline_rate=rate_b,
                rate_change=rate_chg,
                numerator_effect=num_eff,
                denominator_effect=den_eff,
                total_effect=tot_eff,
                status=status,
            )
        )

    reconciled_chg = sum_num_eff + sum_den_eff
    discrepancy = abs(reconciled_chg - total_change)
    is_reconciled = discrepancy <= tolerance

    limitations: list[DataLimitation] = []
    if not is_reconciled:
        limitations.append(
            DataLimitation(
                code="INCONSISTENT_DECOMPOSITION",
                description=(
                    f"Decomposition discrepancy {discrepancy} exceeded tolerance {tolerance}."
                ),
                impact="Segment rankings should be interpreted as approximate indicators.",
            )
        )

    return DecompositionResult(
        kpi_key=kpi_key,
        dimension=dimension,
        current_value=current_val,
        baseline_value=baseline_val,
        total_change=total_change,
        segments=tuple(segment_results),
        sum_numerator_effects=sum_num_eff,
        sum_denominator_effects=sum_den_eff,
        reconciled_change=reconciled_chg,
        reconciliation_discrepancy=discrepancy,
        is_reconciled=is_reconciled,
        limitations=tuple(limitations),
    )


def _decompose_additive_sum(
    kpi_key: str,
    dimension: BreakdownDimension,
    current_segments: Mapping[str, tuple[Decimal | int, Decimal | int | None]],
    baseline_segments: Mapping[str, tuple[Decimal | int, Decimal | int | None]],
) -> DecompositionResult:
    """Additive sum deltas sum exactly to total delta."""
    all_keys = sorted(set(current_segments.keys()) | set(baseline_segments.keys()))
    total_current = sum((Decimal(current_segments[k][0]) for k in current_segments), Decimal(0))
    total_baseline = sum((Decimal(baseline_segments[k][0]) for k in baseline_segments), Decimal(0))
    total_change = total_current - total_baseline

    segment_results: list[SegmentDecomposition] = []
    sum_effects = Decimal(0)

    for seg_key in all_keys:
        in_curr = seg_key in current_segments
        in_base = seg_key in baseline_segments

        n_c = Decimal(current_segments[seg_key][0]) if in_curr else Decimal(0)
        n_b = Decimal(baseline_segments[seg_key][0]) if in_base else Decimal(0)
        status = "MATCHED" if in_curr and in_base else ("NEW_SEGMENT" if in_curr else "ABSENT_SEGMENT")

        delta = n_c - n_b
        sum_effects += delta

        segment_results.append(
            SegmentDecomposition(
                segment_value=seg_key,
                current_numerator=n_c,
                current_denominator=None,
                baseline_numerator=n_b,
                baseline_denominator=None,
                current_rate=n_c,
                baseline_rate=n_b,
                rate_change=delta,
                numerator_effect=delta,
                denominator_effect=Decimal(0),
                total_effect=delta,
                status=status,
            )
        )

    discrepancy = abs(sum_effects - total_change)
    return DecompositionResult(
        kpi_key=kpi_key,
        dimension=dimension,
        current_value=total_current,
        baseline_value=total_baseline,
        total_change=total_change,
        segments=tuple(segment_results),
        sum_numerator_effects=sum_effects,
        sum_denominator_effects=Decimal(0),
        reconciled_change=sum_effects,
        reconciliation_discrepancy=discrepancy,
        is_reconciled=(discrepancy <= DECIMAL_TOLERANCE),
        limitations=(),
    )


def inspect_otif_components(
    otif_current: Decimal | None,
    otif_baseline: Decimal | None,
    on_time_current: Decimal | None,
    on_time_baseline: Decimal | None,
    in_full_current: Decimal | None,
    in_full_baseline: Decimal | None,
    *,
    evidence_id_base: str = "otif_diag",
    eligible_lines: int = 0,
) -> tuple[DiagnosticFinding, ...]:
    """Inspect OTIF subcomponents under strict causal separation rules.

    OTIF down with On-Time up must NOT automatically establish an In-Full cause.
    Every finding is strictly labeled as FACT or HYPOTHESIS.
    """
    findings: list[DiagnosticFinding] = []

    # 1. Primary OTIF Observation (FACT)
    if otif_current is not None and otif_baseline is not None:
        delta_otif = otif_current - otif_baseline
        direction = "decreased" if delta_otif < 0 else "increased"
        findings.append(
            DiagnosticFinding(
                label=FindingLabel.FACT,
                summary=f"OTIF {direction} by {abs(delta_otif):.2f} percentage points from {otif_baseline:.2f}% to {otif_current:.2f}%.",
                metric_name="otif_pct",
                date_basis="promised_delivery_date",
                evidence_ids=(_evidence_id(evidence_id_base, "otif_delta", str(delta_otif)),),
                eligible_rows=eligible_lines,
                confidence=EvidenceConfidence.HIGH if eligible_lines >= 30 else EvidenceConfidence.LOW_VOLUME,
                details={"baseline": str(otif_baseline), "current": str(otif_current), "delta": str(delta_otif)},
            )
        )

    # 2. Subcomponent Movements (FACT)
    delta_ot = (on_time_current - on_time_baseline) if (on_time_current is not None and on_time_baseline is not None) else None
    delta_if = (in_full_current - in_full_baseline) if (in_full_current is not None and in_full_baseline is not None) else None

    if delta_ot is not None:
        ot_dir = "decreased" if delta_ot < 0 else "increased"
        findings.append(
            DiagnosticFinding(
                label=FindingLabel.FACT,
                summary=f"On-Time Delivery {ot_dir} by {abs(delta_ot):.2f} percentage points from {on_time_baseline:.2f}% to {on_time_current:.2f}%.",
                metric_name="on_time_delivery_pct",
                date_basis="promised_delivery_date",
                evidence_ids=(_evidence_id(evidence_id_base, "on_time_delta", str(delta_ot)),),
                eligible_rows=eligible_lines,
                details={"delta": str(delta_ot)},
            )
        )

    if delta_if is not None:
        if_dir = "decreased" if delta_if < 0 else "increased"
        findings.append(
            DiagnosticFinding(
                label=FindingLabel.FACT,
                summary=f"In-Full Delivery {if_dir} by {abs(delta_if):.2f} percentage points from {in_full_baseline:.2f}% to {in_full_current:.2f}%.",
                metric_name="in_full_pct",
                date_basis="promised_delivery_date",
                evidence_ids=(_evidence_id(evidence_id_base, "in_full_delta", str(delta_if)),),
                eligible_rows=eligible_lines,
                details={"delta": str(delta_if)},
            )
        )

    # 3. Causal Hypotheses (HYPOTHESIS - strictly labeled, never claimed as proven fact)
    if delta_ot is not None and delta_if is not None and otif_current is not None and otif_baseline is not None:
        delta_otif = otif_current - otif_baseline
        if delta_otif < 0:
            if delta_ot >= 0 and delta_if < 0:
                findings.append(
                    DiagnosticFinding(
                        label=FindingLabel.HYPOTHESIS,
                        summary=(
                            "On-Time delivery did not decline while In-Full delivery declined. "
                            "Order quantity fulfillment shortfall is a potential contributing factor to the OTIF decline; "
                            "order-line level overlap must be verified rather than assumed as sole causation."
                        ),
                        metric_name="otif_pct",
                        date_basis="promised_delivery_date",
                        evidence_ids=(_evidence_id(evidence_id_base, "hypo_in_full_concurrence"),),
                        eligible_rows=eligible_lines,
                        confidence=EvidenceConfidence.HIGH if eligible_lines >= 30 else EvidenceConfidence.LOW_VOLUME,
                    )
                )
            elif delta_ot < 0 and delta_if >= 0:
                findings.append(
                    DiagnosticFinding(
                        label=FindingLabel.HYPOTHESIS,
                        summary=(
                            "In-Full delivery remained steady or improved while On-Time delivery declined. "
                            "Delivery punctuality delay is a potential contributing factor to the OTIF decline; "
                            "transit and dispatch exceptions should be investigated."
                        ),
                        metric_name="otif_pct",
                        date_basis="promised_delivery_date",
                        evidence_ids=(_evidence_id(evidence_id_base, "hypo_on_time_concurrence"),),
                        eligible_rows=eligible_lines,
                        confidence=EvidenceConfidence.HIGH if eligible_lines >= 30 else EvidenceConfidence.LOW_VOLUME,
                    )
                )
            elif delta_ot < 0 and delta_if < 0:
                findings.append(
                    DiagnosticFinding(
                        label=FindingLabel.HYPOTHESIS,
                        summary=(
                            "Both On-Time and In-Full delivery rates declined concurrently. "
                            "Both transit punctuality and quantity fulfillment may be compounding contributors."
                        ),
                        metric_name="otif_pct",
                        date_basis="promised_delivery_date",
                        evidence_ids=(_evidence_id(evidence_id_base, "hypo_compound_decline"),),
                        eligible_rows=eligible_lines,
                    )
                )

    return tuple(findings)


def inspect_order_line_cross_domain_overlap(
    db: sqlite3.Connection,
    failing_order_line_ids: Sequence[str],
) -> tuple[DiagnosticFinding, ...]:
    """Perform order-line grain safe inspection of inventory stockouts and production downtime.

    Prevents 1:N shipment fan-out by aggregating to distinct order_line_id first.
    All cross-domain associations are labeled as HYPOTHESIS, while exact intersection
    row counts are labeled as FACT.
    """
    if not failing_order_line_ids:
        return ()

    line_count = len(failing_order_line_ids)
    findings: list[DiagnosticFinding] = []

    # 1. Inventory Fulfillment Linkage (1:1 with order_lines via UNIQUE constraint)
    stockout_count = 0
    sql_stockout = """
        SELECT COUNT(DISTINCT order_line_id)
        FROM inventory_fulfillment
        WHERE order_line_id IN (SELECT value FROM json_each(?))
          AND stockout_flag = 1
    """
    cursor = db.execute(sql_stockout, (json.dumps(list(failing_order_line_ids)),))
    row = cursor.fetchone()
    if row:
        stockout_count = row[0]
    cursor.close()

    stockout_pct = (Decimal(stockout_count) / Decimal(line_count)) * Decimal(100) if line_count > 0 else Decimal(0)
    findings.append(
        DiagnosticFinding(
            label=FindingLabel.FACT,
            summary=f"Of {line_count} failing delivery lines, {stockout_count} ({stockout_pct:.1f}%) had recorded stockout flags in inventory fulfillment.",
            metric_name="stockout_rate_pct",
            date_basis="order_date_proxy",
            evidence_ids=(_evidence_id("cross_domain", "stockout_intersection", str(stockout_count)),),
            eligible_rows=line_count,
            details={"failing_lines": line_count, "stockout_lines": stockout_count},
        )
    )

    if stockout_count > 0:
        findings.append(
            DiagnosticFinding(
                label=FindingLabel.HYPOTHESIS,
                summary=(
                    f"Warehouse stockouts were recorded on {stockout_count} failing order lines. "
                    "Inventory availability shortfall is a possible contributing factor to line delivery failure; "
                    "exact causal sequence is unverified by inventory snapshot alone."
                ),
                metric_name="stockout_rate_pct",
                date_basis="order_date_proxy",
                evidence_ids=(_evidence_id("cross_domain", "stockout_hypothesis", str(stockout_count)),),
                eligible_rows=line_count,
            )
        )

    # 2. Production Records Linkage (aggregate to order_line_id to prevent fan-out)
    sql_prod = """
        SELECT
            COUNT(DISTINCT order_line_id) AS prod_lines_with_downtime,
            COALESCE(SUM(downtime_minutes), 0) AS total_downtime
        FROM production_records
        WHERE order_line_id IN (SELECT value FROM json_each(?))
          AND downtime_minutes > 0
    """
    cursor = db.execute(sql_prod, (json.dumps(list(failing_order_line_ids)),))
    row = cursor.fetchone()
    downtime_lines = row[0] if row else 0
    total_downtime = row[1] if row else 0
    cursor.close()

    findings.append(
        DiagnosticFinding(
            label=FindingLabel.FACT,
            summary=f"Of {line_count} failing delivery lines, {downtime_lines} had linked manufacturing records with recorded downtime (totaling {total_downtime} minutes).",
            metric_name="downtime_total",
            date_basis="actual_completion_date",
            evidence_ids=(_evidence_id("cross_domain", "downtime_intersection", str(downtime_lines)),),
            eligible_rows=line_count,
            details={"downtime_lines": downtime_lines, "total_downtime_minutes": total_downtime},
        )
    )

    if downtime_lines > 0:
        findings.append(
            DiagnosticFinding(
                label=FindingLabel.HYPOTHESIS,
                summary=(
                    f"Manufacturing downtime occurred on production runs for {downtime_lines} failing delivery lines. "
                    "Production delay is a possible contributing factor; schedule adherence and completion dates should be verified."
                ),
                metric_name="downtime_total",
                date_basis="actual_completion_date",
                evidence_ids=(_evidence_id("cross_domain", "downtime_hypothesis", str(downtime_lines)),),
                eligible_rows=line_count,
            )
        )

    return tuple(findings)


def inspect_shipment_delay_reasons(
    db: sqlite3.Connection,
    order_line_ids: Sequence[str],
) -> tuple[DiagnosticFinding, ...]:
    """Inspect recorded shipment delay_reason tags under strict causal boundaries.

    Recorded delay_reason tags are factual recorded strings (FACT), but their
    explanatory truth is an unverified hypothesis (HYPOTHESIS).
    """
    if not order_line_ids:
        return ()

    sql = """
        SELECT delay_reason, COUNT(*) AS shipment_cnt
        FROM shipments
        WHERE order_line_id IN (SELECT value FROM json_each(?))
          AND delay_reason IS NOT NULL AND trim(delay_reason) != ''
        GROUP BY delay_reason
        ORDER BY shipment_cnt DESC
    """
    cursor = db.execute(sql, (json.dumps(list(order_line_ids)),))
    reasons = cursor.fetchall()
    cursor.close()

    if not reasons:
        return ()

    findings: list[DiagnosticFinding] = []
    reason_map = {row[0]: row[1] for row in reasons}

    findings.append(
        DiagnosticFinding(
            label=FindingLabel.FACT,
            summary=f"Shipment records contain {len(reasons)} distinct recorded delay tags across failing lines: {', '.join(f'{k} ({v})' for k, v in reason_map.items())}.",
            metric_name="average_delivery_delay",
            date_basis="actual_delivery_date",
            evidence_ids=(_evidence_id("shipment_tags", "delay_reasons", str(len(reasons))),),
            eligible_rows=len(order_line_ids),
            details={"delay_reasons": reason_map},
        )
    )

    findings.append(
        DiagnosticFinding(
            label=FindingLabel.HYPOTHESIS,
            summary=(
                "Recorded delay reason values represent operator-entered operational tags. "
                "They provide observational context but do not constitute independently audited causal proof."
            ),
            metric_name="average_delivery_delay",
            date_basis="actual_delivery_date",
            evidence_ids=(_evidence_id("shipment_tags", "delay_reasons_unverified"),),
            eligible_rows=len(order_line_ids),
        )
    )

    return tuple(findings)
