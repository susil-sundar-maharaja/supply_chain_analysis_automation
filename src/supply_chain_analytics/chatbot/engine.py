"""Deterministic, read-only analytics engine for supply chain decision support.

Executes permitted queries against permanent SQLite storage with strict read-only
guarantees, exact M6 KPI reuse, customer-specific filtering, and split-shipment
attribution protections.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import sqlite3
from typing import Any, Iterator, Sequence

from supply_chain_analytics.chatbot.contracts import (
    AnalyticsContractError,
    AnalyticsEvidenceItem,
    AnalyticsOperationType,
    AnalyticsQueryRequest,
    AnalyticsQueryResult,
    CarrierRankItem,
    CorrectiveActionItem,
    CustomerDelayItem,
    CustomerFreightItem,
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    EvidenceKind,
    FindingLabel,
    FreshnessMetadata,
    RouteAnalysisItem,
    SupplyChainSummary,
    SupportingEvidence,
)
from supply_chain_analytics.chatbot.action_catalog import match_actions
from supply_chain_analytics.chatbot.diagnostic_recipes import get_recipe
from supply_chain_analytics.chatbot.diagnostic_engine import (
    _evidence_id,
    decompose_rate_change,
    inspect_otif_components,
    inspect_order_line_cross_domain_overlap,
    inspect_shipment_delay_reasons,
)
from supply_chain_analytics.chatbot.freshness import (
    evaluate_period_freshness_limitations,
    inspect_data_freshness,
)
from supply_chain_analytics.chatbot.periods import PeriodMode, PeriodSpecification
from supply_chain_analytics.chatbot.registry import AnalyticsOperationRegistry
from supply_chain_analytics.database.sqlite_storage import encode_utc
from supply_chain_analytics.kpi.metadata import META, PERCENTAGE_KEYS
from supply_chain_analytics.kpi.models import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIResult,
    TrendInterval,
)
from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_poc_kpi import SPECS
from supply_chain_analytics.chatbot.carrier_comparison import compare
from supply_chain_analytics.chatbot.carrier_recommendation import recommend
from supply_chain_analytics.quotes.lookup import find_quote
from supply_chain_analytics.sqlite_poc_schema import decode_scaled_decimal


def _explicit_comparison(current: KPIResult, baseline: KPIResult | None) -> KPIResult:
    if baseline is None or baseline.eligible_rows == 0 or baseline.value is None:
        return replace(current, comparison_value=None, absolute_change=None, percentage_change=None)
    change = current.value - baseline.value if current.value is not None else None
    percentage = change / abs(baseline.value) * 100 if change is not None and baseline.value != 0 else None
    return replace(current, comparison_value=baseline.value, absolute_change=change, percentage_change=percentage)


def _baseline_filters(request: AnalyticsQueryRequest) -> AnalyticsFilters | None:
    period = request.period_spec
    if period is None or period.baseline_start_date is None:
        return None
    return replace(request.filters, start_date=period.baseline_start_date, end_date=period.baseline_end_date)


class ReadOnlyAnalyticsEngine:
    """Read-only query engine for chatbot analytics.

    Enforces read-only database connections (mode=ro and PRAGMA query_only=ON),
    reuses canonical M6 KPI calculations, and returns structured evidence bundles
    with explicit limitation disclosures.
    """

    def __init__(
        self,
        store: SQLiteOperationalStore,
        *,
        registry: AnalyticsOperationRegistry | None = None,
        max_breakdown_groups: int = 1000,
    ) -> None:
        if not isinstance(store, SQLiteOperationalStore):
            raise TypeError("An explicit permanent SQLiteOperationalStore is required")
        self._store = store
        self._registry = registry or AnalyticsOperationRegistry()
        self._max_breakdown_groups = max_breakdown_groups
        self._kpi_service = SQLiteKPIService(store, max_breakdown_groups=max_breakdown_groups)

    @contextmanager
    def _read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Borrow an explicitly read-only transaction."""
        with self._store.transaction(write=False) as db:
            db.execute("PRAGMA query_only = ON")
            yield db

    def execute(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Validate and execute an analytics query request."""
        return self._registry.dispatch(request, self)

    def get_freshness(self) -> FreshnessMetadata:
        """Inspect data freshness across SQLite views and ingestion runs."""
        with self._read_transaction() as db:
            return inspect_data_freshness(db)

    def execute_data_freshness(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Return structured data freshness metadata."""
        freshness = self.get_freshness()
        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.DATA_FRESHNESS,
            filters_applied=request.filters,
            items=(),
            general_limitations=(),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_kpi_value(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Calculate a single deterministic KPI result."""
        kpi_key = request.kpi_key
        assert kpi_key is not None
        freshness = self.get_freshness()
        period_spec = request.period_spec
        base_eligible: int | None = None

        if period_spec is None:
            result = self._kpi_service.get_kpi_value(kpi_key, request.filters)
        else:
            current, baseline = self._kpi_service.get_kpi_periods(kpi_key, request.filters, _baseline_filters(request))
            base_eligible = baseline.eligible_rows if baseline is not None else None
            result = _explicit_comparison(current, baseline)

        item = self._result_to_evidence(result)
        freshness_limits = evaluate_period_freshness_limitations(freshness, kpi_key, period_spec, baseline_eligible_rows=base_eligible)
        if freshness_limits:
            item = replace(item, limitations=(*item.limitations, *freshness_limits))

        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.KPI_VALUE,
            filters_applied=request.filters,
            items=(item,),
            general_limitations=item.limitations,
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            freshness=freshness,
            period_spec=period_spec,
        )

    def execute_kpi_bundle(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Calculate a domain bundle of deterministic KPIs."""
        domain = request.domain
        assert domain is not None
        freshness = self.get_freshness()
        if domain == "executive":
            bundle = self._kpi_service.get_executive_kpis(request.filters)
        elif domain == "manufacturing":
            bundle = self._kpi_service.get_manufacturing_kpis(request.filters)
        elif domain == "inventory":
            bundle = self._kpi_service.get_inventory_kpis(request.filters)
        elif domain == "delivery_freight":
            bundle = self._kpi_service.get_delivery_freight_kpis(request.filters)
        else:
            raise AnalyticsContractError(f"Unsupported bundle domain: {domain!r}")

        period_spec = request.period_spec
        base_bundle_map = {}
        base_filters = _baseline_filters(request)
        if base_filters is not None:
            if domain == "executive":
                b_res = self._kpi_service.get_executive_kpis(base_filters)
            elif domain == "manufacturing":
                b_res = self._kpi_service.get_manufacturing_kpis(base_filters)
            elif domain == "inventory":
                b_res = self._kpi_service.get_inventory_kpis(base_filters)
            else:
                b_res = self._kpi_service.get_delivery_freight_kpis(base_filters)
            base_bundle_map = {res.key: res for res in b_res.results}

        items: list[AnalyticsEvidenceItem] = []
        gen_limits: list[DataLimitation] = []
        for res in bundle.results:
            base_res = base_bundle_map.get(res.key)
            base_eligible = base_res.eligible_rows if base_res is not None else None
            if period_spec is not None:
                res = _explicit_comparison(res, base_res)

            ev = self._result_to_evidence(res)
            f_limits = evaluate_period_freshness_limitations(freshness, res.key, period_spec, baseline_eligible_rows=base_eligible)
            if f_limits:
                ev = replace(ev, limitations=(*ev.limitations, *f_limits))
                gen_limits.extend(f_limits)
            items.append(ev)

        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.KPI_BUNDLE,
            filters_applied=request.filters,
            items=tuple(items),
            general_limitations=tuple(gen_limits),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            freshness=freshness,
            period_spec=period_spec,
        )

    def execute_kpi_trend(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Calculate weekly or monthly trend points for a KPI."""
        kpi_key = request.kpi_key
        interval = request.interval
        assert kpi_key is not None and interval is not None

        dimension = (
            BreakdownDimension.WEEK if interval == TrendInterval.WEEK else BreakdownDimension.MONTH
        )
        breakdowns = self._kpi_service.get_kpi_breakdown(kpi_key, dimension, request.filters)
        items = tuple(
            self._result_to_evidence(b.result, dimension=b.dimension, dimension_value=b.dimension_value)
            for b in breakdowns
        )
        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.KPI_TREND,
            filters_applied=request.filters,
            items=items,
            general_limitations=(),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
        )

    def execute_kpi_breakdown(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Calculate dimensional breakdown for a supported KPI and dimension."""
        kpi_key = request.kpi_key
        dimension = request.dimension
        assert kpi_key is not None and dimension is not None

        breakdowns = self._kpi_service.get_kpi_breakdown(kpi_key, dimension, request.filters)
        items = tuple(
            self._result_to_evidence(b.result, dimension=b.dimension, dimension_value=b.dimension_value)
            for b in breakdowns
        )
        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.KPI_BREAKDOWN,
            filters_applied=request.filters,
            items=items,
            general_limitations=(),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
        )

    def execute_all_kpi_trends(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Public adapter: compute trends for all 20 canonical KPIs."""
        interval = request.interval
        assert interval is not None
        dimension = (
            BreakdownDimension.WEEK if interval == TrendInterval.WEEK else BreakdownDimension.MONTH
        )

        all_items: list[AnalyticsEvidenceItem] = []
        for kpi_key in META:
            spec = SPECS.get(kpi_key)
            if spec is None or dimension not in spec.dimensions:
                continue
            breakdowns = self._kpi_service.get_kpi_breakdown(kpi_key, dimension, request.filters)
            for b in breakdowns:
                all_items.append(
                    self._result_to_evidence(
                        b.result, dimension=b.dimension, dimension_value=b.dimension_value
                    )
                )

        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.ALL_KPI_TRENDS,
            filters_applied=request.filters,
            items=tuple(all_items),
            general_limitations=(),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
        )

    def execute_entity_lookup(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Look up entity IDs and labels from authoritative master tables."""
        entity_type = request.entity_type
        assert entity_type is not None

        mapping = {
            "customer": ("customers", "customer_id", "customer_name"),
            "carrier": ("carriers", "carrier_id", "carrier_name"),
            "product_category": ("products", "product_category", "product_category"),
            "plant": ("plants", "plant_id", "plant_city"),
            "warehouse": ("warehouses", "warehouse_id", "warehouse_city"),
            "product": ("products", "product_id", "product_name"),
        }
        table, id_col, name_col = mapping[entity_type]

        query_text = request.query_text or ""
        pattern = f"%{query_text.strip()}%"

        sql = (
            f"SELECT DISTINCT {id_col} AS id, {name_col} AS name "
            f"FROM {table} "
            f"WHERE {id_col} IS NOT NULL AND ({id_col} LIKE ? OR {name_col} LIKE ?) "
            f"ORDER BY {id_col} LIMIT ?"
        )

        items: list[AnalyticsEvidenceItem] = []
        with self._read_transaction() as db:
            cursor = db.execute(sql, (pattern, pattern, request.limit))
            try:
                for row in cursor.fetchall():
                    entity_id = row["id"]
                    entity_name = row["name"] or entity_id
                    items.append(
                        AnalyticsEvidenceItem(
                            metric_name=f"entity:{entity_type}",
                            calculated_value=None,
                            unit="text",
                            date_basis="master_record",
                            evidence_kind=EvidenceKind.METADATA,
                            confidence=EvidenceConfidence.HIGH,
                            supporting_evidence=SupportingEvidence(
                                cohort_info={
                                    "entity_type": entity_type,
                                    "entity_id": entity_id,
                                    "entity_name": entity_name,
                                }
                            ),
                        )
                    )
            finally:
                cursor.close()

        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.ENTITY_LOOKUP,
            filters_applied=request.filters,
            items=tuple(items),
            general_limitations=(),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
        )

    def execute_carrier_metrics(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Compute carrier-specific metrics with split-shipment protections.

        1. Freight/transit metrics are broken down by carrier from vw_freight_cost_analysis.
        2. Order-line service metrics (OTIF) are computed exclusively on single-carrier lines.
           Multi-carrier split lines are strictly excluded and flagged with clear limitations
           to prevent misleading or duplicated attribution.
        """
        filters = request.filters
        items: list[AnalyticsEvidenceItem] = []
        general_limitations: list[DataLimitation] = []

        # 1. Freight & Transit Metrics broken down by carrier via M6 service
        freight_keys = (
            "total_freight_cost",
            "average_freight_cost",
            "freight_cost_per_kg",
            "average_transit_time",
            "average_turnaround_time",
            "average_delivery_delay",
            "damage_pct",
            "vehicle_utilization_pct",
        )
        for kpi_key in freight_keys:
            breakdowns = self._kpi_service.get_kpi_breakdown(
                kpi_key, BreakdownDimension.CARRIER, filters
            )
            for b in breakdowns:
                items.append(
                    self._result_to_evidence(
                        b.result,
                        dimension=BreakdownDimension.CARRIER,
                        dimension_value=b.dimension_value,
                    )
                )

        # 2. Exclusive Carrier OTIF & Split-Shipment Analysis
        carrier_otif_items, split_limitations = self._calculate_carrier_otif(filters)
        items.extend(carrier_otif_items)
        general_limitations.extend(split_limitations)

        run_meta = self._get_run_metadata()
        freshness = self.get_freshness()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.CARRIER_METRICS,
            filters_applied=filters,
            items=tuple(items),
            general_limitations=tuple(general_limitations),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_compare_carriers(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Run carrier recommendation rules per PRD §16.3 within read transaction."""
        filters = request.filters
        customer_id = filters.customer_ids[0] if filters.customer_ids else None
        if not customer_id:
            raise AnalyticsContractError("Customer is required for carrier comparison")

        origin = filters.origin or request.origin
        destination = filters.destination or request.destination
        try:
            from supply_chain_analytics.config.settings import get_settings
            stale_months = get_settings().chatbot_carrier_stale_months
        except Exception:
            stale_months = 6

        with self._read_transaction() as db:
            measures = compare(
                db,
                customer_id,
                carrier_ids=filters.carrier_ids or None,
                start=filters.start_date,
                end=filters.end_date,
                origin=origin,
                destination=destination,
                category=filters.product_categories[0] if filters.product_categories else None,
                stale_months=stale_months,
                quantity=request.quantity,
            )
            run_meta = self._get_run_metadata()
            freshness = inspect_data_freshness(db)

        decision = recommend(
            measures,
            priority=request.priority or "cost",
            weights=request.weights,
            common_currency_confirmed=request.common_currency_confirmed,
            quantity=request.quantity,
        )
        if {ref[2] for ref in decision.references} != {m.evidence_id for m in measures}:
            raise AnalyticsContractError("Carrier recommendation evidence did not reconcile")
        # PRD §16.3 quoted rate: shown next to the actual rate for each ranked carrier; ranking is not affected.
        ranked = {e.carrier_id for entries in decision.rankings.values() for e in entries}
        if ranked:
            with self._read_transaction() as db:
                decision = replace(decision, quotes={
                    cid: find_quote(db, cid, customer_id, measures[0].origin, measures[0].destination)
                    for cid in sorted(ranked)})

        general_limitations: list[DataLimitation] = []
        for warning in decision.warnings:
            general_limitations.append(
                DataLimitation(code="STALE_CARRIER_RATES", description=warning)
            )
        for note in decision.notes:
            general_limitations.append(
                DataLimitation(code="VEHICLE_TYPE_VARIATION", description=note)
            )

        return AnalyticsQueryResult(
            operation=request.operation,
            filters_applied=filters,
            items=(),
            general_limitations=tuple(general_limitations),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            comparison=measures,
            recommendation=decision,
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_diagnose_kpi(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Execute comprehensive deterministic diagnosis for a canonical KPI."""
        kpi_key = request.kpi_key
        assert kpi_key is not None
        filters = request.filters
        recipe = get_recipe(kpi_key)
        freshness = self.get_freshness()
        period_spec = request.period_spec

        from supply_chain_analytics import sqlite_poc_kpi as poc

        # Baseline filters: use period_spec if custom/calendar, else poc._previous
        prev_filters = poc._previous(filters) if period_spec is None else _baseline_filters(request)
        no_explicit_baseline = period_spec is not None and prev_filters is None

        needed_keys = (kpi_key, *recipe.component_kpis)
        curr_dict, prev_dict = self._kpi_service.get_diagnostic_kpi_periods(
            needed_keys, filters, prev_filters
        )
        if kpi_key not in curr_dict:
            raise AnalyticsContractError(f"KPI {kpi_key!r} not found in diagnostic results")
        current_kpi = curr_dict[kpi_key]
        base_kpi = prev_dict.get(kpi_key) if prev_dict else None
        current_kpi = _explicit_comparison(current_kpi, base_kpi)

        findings: list[DiagnosticFinding] = []
        limitations: list[DataLimitation] = []

        # 1. Primary delta fact
        if base_kpi is not None and base_kpi.eligible_rows > 0 and base_kpi.value is not None:
            base_val = base_kpi.value
            delta = current_kpi.value - base_val if current_kpi.value is not None else None
            pct_chg = (delta / abs(base_val) * 100) if delta is not None and base_val != 0 else None
            base_eligible_rows = base_kpi.eligible_rows
            delta_str = f"{delta:+.2f}" if delta is not None else "N/A"
            base_val_str = f"{base_val:.2f}"
            curr_val_str = f"{current_kpi.value:.2f}" if current_kpi.value is not None else "None"
            unit_str = "%" if current_kpi.unit == "percent" else f" {current_kpi.unit}"
            summary_msg = f"{recipe.label} moved by {delta_str}{unit_str} (baseline: {base_val_str}{unit_str}, current: {curr_val_str}{unit_str})."
        else:
            base_val = None
            delta = None
            pct_chg = None
            base_eligible_rows = base_kpi.eligible_rows if base_kpi else 0
            curr_val_str = f"{current_kpi.value:.2f}" if current_kpi.value is not None else "None"
            unit_str = "%" if current_kpi.unit == "percent" else f" {current_kpi.unit}"
            baseline_note = "no baseline period was supplied" if no_explicit_baseline else "baseline has zero eligible records"
            summary_msg = f"{recipe.label} current value is {curr_val_str}{unit_str}; {baseline_note}."
            limitations.append(
                DataLimitation(
                    code="NO_BASELINE_DATA",
                    description=("No baseline period was supplied." if no_explicit_baseline
                                 else f"Baseline period has zero eligible rows for {kpi_key}."),
                    impact="Period movement delta is unavailable.",
                )
            )

        ev_id = _evidence_id("kpi_delta", kpi_key, str(current_kpi.period_start), str(current_kpi.period_end), str(delta))
        findings.append(
            DiagnosticFinding(
                label=FindingLabel.FACT,
                summary=summary_msg,
                metric_name=kpi_key,
                date_basis=recipe.date_basis,
                evidence_ids=(ev_id,),
                eligible_rows=current_kpi.eligible_rows,
                excluded_rows=current_kpi.excluded_rows,
                confidence=EvidenceConfidence.HIGH if current_kpi.eligible_rows >= 30 and base_eligible_rows >= 30 else EvidenceConfidence.LOW_VOLUME if current_kpi.eligible_rows > 0 else EvidenceConfidence.INSUFFICIENT_DATA,
                details={
                    "current_value": str(current_kpi.value),
                    "baseline_value": str(base_val) if base_val is not None else "None",
                    "delta": str(delta) if delta is not None else "None",
                    "percentage_change": str(pct_chg) if pct_chg is not None else "None",
                },
            )
        )

        # 2. Dimensional decomposition if requested
        decomp: DecompositionResult | None = None
        dim = request.dimension
        if dim is not None:
            if dim in recipe.valid_dimensions:
                if prev_filters and base_kpi and base_kpi.eligible_rows > 0:
                    curr_breakdowns = self._kpi_service.get_kpi_breakdown(kpi_key, dim, filters)
                    base_breakdowns = self._kpi_service.get_kpi_breakdown(kpi_key, dim, prev_filters)
                    curr_segs = {
                        str(b.dimension_value): (
                            b.result.numerator if b.result.numerator is not None else 0,
                            b.result.denominator,
                        )
                        for b in curr_breakdowns
                    }
                    base_segs = {
                        str(b.dimension_value): (
                            b.result.numerator if b.result.numerator is not None else 0,
                            b.result.denominator,
                        )
                        for b in base_breakdowns
                    }
                    decomp = decompose_rate_change(kpi_key, dim, curr_segs, base_segs, recipe=recipe)
                    if decomp.limitations:
                        limitations.extend(decomp.limitations)
                else:
                    limitations.append(
                        DataLimitation(
                            code="NO_BASELINE_DATA",
                            description=("Decomposition suppressed; no baseline period was supplied." if no_explicit_baseline
                                         else "Decomposition suppressed; baseline has zero records."),
                            impact="Segment rate changes unavailable.",
                        )
                    )
            else:
                limitations.append(
                    DataLimitation(
                        code="UNSUPPORTED_DIMENSION",
                        description=f"Breakdown dimension {dim.value!r} is not supported for {kpi_key}.",
                        impact="Decomposition suppressed; dimension unsupported.",
                    )
                )

        # 3. Domain-specific component inspection
        if kpi_key == "otif_pct":
            ot_kpi = curr_dict.get("on_time_delivery_pct")
            if_kpi = curr_dict.get("in_full_pct")
            base_ot = prev_dict.get("on_time_delivery_pct") if prev_dict else None
            base_if = prev_dict.get("in_full_pct") if prev_dict else None
            if ot_kpi is not None:
                ot_kpi = _explicit_comparison(ot_kpi, base_ot)
            if if_kpi is not None:
                if_kpi = _explicit_comparison(if_kpi, base_if)
            otif_findings = inspect_otif_components(
                otif_current=current_kpi.value,
                otif_baseline=current_kpi.comparison_value,
                on_time_current=ot_kpi.value if ot_kpi else None,
                on_time_baseline=ot_kpi.comparison_value if ot_kpi else None,
                in_full_current=if_kpi.value if if_kpi else None,
                in_full_baseline=if_kpi.comparison_value if if_kpi else None,
                eligible_lines=current_kpi.eligible_rows,
            )
            findings.extend(otif_findings)

            # Query failing lines safely up to 1000
            with self._read_transaction() as db:
                where_sql, params = poc._where("vw_delivery_performance", filters)
                extra = "line_otif = 0"
                full_where = f"{where_sql} AND {extra}" if where_sql else f" WHERE {extra}"
                if filters.start_date is not None and filters.end_date is not None:
                    date_cond = "promised_delivery_date BETWEEN ? AND ?"
                    full_where += f" AND {date_cond}"
                    params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))
                cursor = db.execute(f"SELECT DISTINCT order_line_id FROM vw_delivery_performance {full_where} LIMIT 1000", params)
                failing_lines = [r[0] for r in cursor.fetchall()]
                cursor.close()

                if failing_lines:
                    cross_findings = inspect_order_line_cross_domain_overlap(db, failing_lines)
                    findings.extend(cross_findings)
                    delay_findings = inspect_shipment_delay_reasons(db, failing_lines)
                    findings.extend(delay_findings)

        # 4. Corrective actions matching
        actions = match_actions(
            kpi_key=kpi_key,
            delta=delta,
            findings=findings,
            decomposition=decomp,
            sample_size=current_kpi.eligible_rows,
        )

        item = self._result_to_evidence(current_kpi)
        freshness_limits = evaluate_period_freshness_limitations(freshness, kpi_key, period_spec, baseline_eligible_rows=base_eligible_rows)
        all_limitations = tuple(limitations) + item.limitations + freshness_limits
        item = replace(item, limitations=all_limitations)
        run_meta = self._get_run_metadata()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.DIAGNOSE_KPI,
            filters_applied=filters,
            items=(item,),
            general_limitations=all_limitations,
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            findings=tuple(findings),
            decomposition=decomp,
            actions=tuple(actions),
            freshness=freshness,
            period_spec=period_spec,
        )

    def execute_carrier_ranking(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Deterministically rank carriers under an explicit priority criterion.

        Supported priorities:
        - 'reliability': exclusive OTIF % DESC -> on-time % DESC -> avg delay ASC -> carrier_id ASC
        - 'speed': average transit time ASC -> avg delay ASC -> OTIF % DESC -> carrier_id ASC
        - 'cost': freight cost per kg ASC -> total freight cost ASC -> OTIF % DESC -> carrier_id ASC
        - 'balanced': composite ranking (reliability -> speed -> cost -> carrier_id)

        Whole-order-line OTIF semantics are preserved. Multi-carrier split shipments
        are strictly isolated and reported in limitations to prevent double-counting.
        """
        priority = (request.priority or "balanced").casefold()
        if priority not in ("reliability", "speed", "cost", "balanced"):
            raise AnalyticsContractError(
                f"Unsupported carrier ranking priority: {request.priority!r}. Choose from: 'reliability', 'speed', 'cost', 'balanced'."
            )

        filters = request.filters
        general_limitations: list[DataLimitation] = []

        # 1. Exclusive single-carrier service metrics
        carrier_otif_items, split_limitations = self._calculate_carrier_otif(filters)
        general_limitations.extend(split_limitations)

        service_by_carrier: dict[str, dict[str, Any]] = {}
        for item in carrier_otif_items:
            c_id = str(item.dimension_value)
            service_by_carrier[c_id] = {
                "exclusive_otif_pct": item.calculated_value,
                "exclusive_on_time_pct": item.supporting_evidence.cohort_info.get("exclusive_on_time_pct"),
                "exclusive_in_full_pct": item.supporting_evidence.cohort_info.get("exclusive_in_full_pct"),
                "exclusive_lines": item.supporting_evidence.eligible_rows,
                "mixed_lines": item.supporting_evidence.excluded_rows,
                "confidence": item.confidence,
                "limitations": item.limitations,
            }

        # 2. Freight & Transit shipment-level metrics
        where_clauses: list[str] = []
        params: list[str] = []
        if filters.customer_ids:
            where_clauses.append("o.customer_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.customer_ids))
        if filters.product_categories:
            where_clauses.append("p.product_category IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.product_categories))
        if filters.carrier_ids:
            where_clauses.append("s.carrier_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.carrier_ids))
        if filters.start_date is not None and filters.end_date is not None:
            where_clauses.append("s.pickup_date BETWEEN ? AND ?")
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        sql = f"""
        SELECT
            s.carrier_id,
            COALESCE(c.carrier_name, s.carrier_id) AS carrier_name,
            COUNT(s.shipment_id) AS shipment_count,
            SUM(s.freight_cost) AS total_freight_scaled,
            SUM(s.shipped_quantity * ol.unit_weight_kg) AS total_weight_scaled,
            SUM(s.transit_time_hours) AS total_transit_scaled,
            COUNT(s.transit_time_hours) AS valid_transit_count,
            SUM(s.delivery_delay_days) AS total_delay_days,
            COUNT(s.delivery_delay_days) AS valid_delay_count
        FROM shipments s
        JOIN order_lines ol ON ol.order_line_id = s.order_line_id
        JOIN orders o ON o.order_id = ol.order_id
        JOIN products p ON p.product_id = ol.product_id
        LEFT JOIN carriers c ON c.carrier_id = s.carrier_id
        {where_sql}
        GROUP BY s.carrier_id, c.carrier_name
        """

        freight_by_carrier: dict[str, dict[str, Any]] = {}
        with self._read_transaction() as db:
            cursor = db.execute(sql, params)
            try:
                for row in cursor.fetchall():
                    c_id = row["carrier_id"]
                    ship_cnt = row["shipment_count"]
                    tot_freight = decode_scaled_decimal("shipments", "freight_cost", row["total_freight_scaled"]) or Decimal(0)
                    tot_weight_raw = row["total_weight_scaled"]
                    tot_shipped_kg = (Decimal(tot_weight_raw) / Decimal(1000)) if tot_weight_raw is not None else Decimal(0)
                    cost_per_kg = (tot_freight / tot_shipped_kg) if tot_shipped_kg > Decimal(0) else None
                    transit_raw = row["total_transit_scaled"]
                    transit_cnt = row["valid_transit_count"]
                    avg_transit = (Decimal(transit_raw) / Decimal(transit_cnt * 100)) if (transit_raw is not None and transit_cnt > 0) else None
                    delay_raw = row["total_delay_days"]
                    delay_cnt = row["valid_delay_count"]
                    avg_delay = (Decimal(delay_raw) / Decimal(delay_cnt)) if (delay_raw is not None and delay_cnt > 0) else None

                    freight_by_carrier[c_id] = {
                        "carrier_name": row["carrier_name"],
                        "shipment_count": ship_cnt,
                        "total_freight_cost": tot_freight,
                        "total_shipped_kg": tot_shipped_kg,
                        "freight_cost_per_kg": cost_per_kg,
                        "average_transit_time": avg_transit,
                        "average_delivery_delay": avg_delay,
                    }
            finally:
                cursor.close()

        all_carrier_ids = sorted(set(service_by_carrier.keys()) | set(freight_by_carrier.keys()))
        candidates: list[CarrierRankItem] = []

        for c_id in all_carrier_ids:
            svc = service_by_carrier.get(c_id, {})
            frt = freight_by_carrier.get(c_id, {})
            c_name = frt.get("carrier_name") or c_id
            excl_lines = svc.get("exclusive_lines", 0)
            mixed_lines = svc.get("mixed_lines", 0)
            excl_otif = svc.get("exclusive_otif_pct")
            excl_ot = svc.get("exclusive_on_time_pct")
            excl_if = svc.get("exclusive_in_full_pct")
            ship_count = frt.get("shipment_count", 0)
            avg_transit = frt.get("average_transit_time")
            avg_delay = frt.get("average_delivery_delay")
            tot_freight = frt.get("total_freight_cost")
            tot_kg = frt.get("total_shipped_kg")
            cost_kg = frt.get("freight_cost_per_kg")

            limits: list[DataLimitation] = list(svc.get("limitations", ()))
            confidence = EvidenceConfidence.HIGH
            if excl_lines < 30 or ship_count < 30:
                confidence = EvidenceConfidence.LOW_VOLUME
                limits.append(DataLimitation(
                    code="LOW_VOLUME",
                    description=f"Carrier {c_id} has limited sample size (<30 observations).",
                    impact="Variance is elevated; ranking must be interpreted cautiously.",
                ))

            if priority == "reliability":
                rank_metric_val = excl_otif
            elif priority == "speed":
                rank_metric_val = avg_transit
            elif priority == "cost":
                rank_metric_val = cost_kg
            else:  # balanced
                rank_metric_val = excl_otif

            candidates.append(
                CarrierRankItem(
                    rank=0,
                    carrier_id=c_id,
                    carrier_name=c_name,
                    priority=priority,
                    rank_metric_value=rank_metric_val,
                    exclusive_otif_pct=excl_otif,
                    exclusive_on_time_pct=excl_ot,
                    exclusive_in_full_pct=excl_if,
                    exclusive_lines=excl_lines,
                    mixed_lines=mixed_lines,
                    shipment_count=ship_count,
                    average_transit_time=avg_transit,
                    average_delivery_delay=avg_delay,
                    total_freight_cost=tot_freight,
                    total_shipped_kg=tot_kg,
                    freight_cost_per_kg=cost_kg,
                    confidence=confidence,
                    limitations=tuple(limits),
                )
            )

        if priority == "reliability":
            def sort_key_carrier(c: CarrierRankItem):
                has_val = c.exclusive_otif_pct is not None
                val = c.exclusive_otif_pct if c.exclusive_otif_pct is not None else Decimal("-Infinity")
                ot = c.exclusive_on_time_pct if c.exclusive_on_time_pct is not None else Decimal("-Infinity")
                delay = c.average_delivery_delay if c.average_delivery_delay is not None else Decimal("Infinity")
                return (not has_val, -val, -ot, delay, c.carrier_id)
        elif priority == "speed":
            def sort_key_carrier(c: CarrierRankItem):
                has_val = c.average_transit_time is not None
                val = c.average_transit_time if c.average_transit_time is not None else Decimal("Infinity")
                delay = c.average_delivery_delay if c.average_delivery_delay is not None else Decimal("Infinity")
                otif = -(c.exclusive_otif_pct if c.exclusive_otif_pct is not None else Decimal("-Infinity"))
                return (not has_val, val, delay, otif, c.carrier_id)
        elif priority == "cost":
            def sort_key_carrier(c: CarrierRankItem):
                has_val = c.freight_cost_per_kg is not None
                val = c.freight_cost_per_kg if c.freight_cost_per_kg is not None else Decimal("Infinity")
                tot = c.total_freight_cost if c.total_freight_cost is not None else Decimal("Infinity")
                otif = -(c.exclusive_otif_pct if c.exclusive_otif_pct is not None else Decimal("-Infinity"))
                return (not has_val, val, tot, otif, c.carrier_id)
        else:  # balanced
            def sort_key_carrier(c: CarrierRankItem):
                has_val = c.exclusive_otif_pct is not None and c.average_transit_time is not None
                otif = -(c.exclusive_otif_pct if c.exclusive_otif_pct is not None else Decimal("-Infinity"))
                transit = c.average_transit_time if c.average_transit_time is not None else Decimal("Infinity")
                cost = c.freight_cost_per_kg if c.freight_cost_per_kg is not None else Decimal("Infinity")
                return (not has_val, otif, transit, cost, c.carrier_id)

        candidates.sort(key=sort_key_carrier)

        ranked_items = [
            replace(c, rank=idx + 1) for idx, c in enumerate(candidates[:request.limit])
        ]

        evidence_items: list[AnalyticsEvidenceItem] = []
        for c in ranked_items:
            evidence_items.append(
                AnalyticsEvidenceItem(
                    metric_name=f"carrier_rank_{priority}",
                    calculated_value=c.rank_metric_value,
                    unit="percent" if priority in ("reliability", "balanced") else ("hours" if priority == "speed" else "currency/kg"),
                    date_basis="promised_delivery_date" if priority in ("reliability", "balanced") else "pickup_date",
                    period_start=filters.start_date,
                    period_end=filters.end_date,
                    evidence_kind=EvidenceKind.EVIDENCE,
                    confidence=c.confidence,
                    supporting_evidence=SupportingEvidence(
                        cohort_info={
                            "rank": c.rank,
                            "carrier_id": c.carrier_id,
                            "carrier_name": c.carrier_name,
                            "priority": priority,
                            "exclusive_otif_pct": c.exclusive_otif_pct,
                            "exclusive_lines": c.exclusive_lines,
                            "average_transit_time": c.average_transit_time,
                            "average_delivery_delay": c.average_delivery_delay,
                            "total_freight_cost": c.total_freight_cost,
                            "freight_cost_per_kg": c.freight_cost_per_kg,
                            "shipment_count": c.shipment_count,
                        }
                    ),
                    limitations=c.limitations,
                    dimension=BreakdownDimension.CARRIER,
                    dimension_value=c.carrier_id,
                )
            )

        run_meta = self._get_run_metadata()
        freshness = self.get_freshness()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.CARRIER_RANKING,
            filters_applied=filters,
            items=tuple(evidence_items),
            general_limitations=tuple(general_limitations),
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            carrier_rankings=tuple(ranked_items),
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_route_analysis(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Analyze freight costs, transit times, delays and volumes across shipping routes.

        Prevents 1:N fan-out by aggregating shipments directly at origin-destination grain.
        Calculates weighted freight cost per kg as a ratio of sums.
        """
        filters = request.filters
        where_clauses: list[str] = []
        params: list[str] = []

        if filters.customer_ids:
            where_clauses.append("o.customer_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.customer_ids))
        if filters.product_categories:
            where_clauses.append("p.product_category IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.product_categories))
        if filters.carrier_ids:
            where_clauses.append("s.carrier_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.carrier_ids))
        if filters.start_date is not None and filters.end_date is not None:
            where_clauses.append("s.pickup_date BETWEEN ? AND ?")
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        sql = f"""
        SELECT
            s.origin,
            s.destination,
            COUNT(s.shipment_id) AS shipment_count,
            SUM(s.freight_cost) AS total_freight_scaled,
            SUM(s.shipped_quantity * ol.unit_weight_kg) AS total_weight_scaled,
            SUM(s.transit_time_hours) AS total_transit_scaled,
            COUNT(s.transit_time_hours) AS valid_transit_count,
            SUM(s.delivery_delay_days) AS total_delay_days,
            COUNT(s.delivery_delay_days) AS valid_delay_count
        FROM shipments s
        JOIN order_lines ol ON ol.order_line_id = s.order_line_id
        JOIN orders o ON o.order_id = ol.order_id
        JOIN products p ON p.product_id = ol.product_id
        {where_sql}
        GROUP BY s.origin, s.destination
        ORDER BY SUM(s.freight_cost) DESC, s.origin ASC, s.destination ASC
        """

        routes: list[RouteAnalysisItem] = []
        evidence_items: list[AnalyticsEvidenceItem] = []

        with self._read_transaction() as db:
            cursor = db.execute(sql, params)
            try:
                rows = cursor.fetchall()
                for idx, row in enumerate(rows[:request.limit]):
                    origin = row["origin"]
                    dest = row["destination"]
                    ship_cnt = row["shipment_count"]
                    tot_freight = decode_scaled_decimal("shipments", "freight_cost", row["total_freight_scaled"]) or Decimal(0)
                    tot_weight_raw = row["total_weight_scaled"]
                    tot_kg = (Decimal(tot_weight_raw) / Decimal(1000)) if tot_weight_raw is not None else Decimal(0)
                    cost_kg = (tot_freight / tot_kg) if tot_kg > Decimal(0) else None
                    transit_raw = row["total_transit_scaled"]
                    transit_cnt = row["valid_transit_count"]
                    avg_transit = (Decimal(transit_raw) / Decimal(transit_cnt * 100)) if (transit_raw is not None and transit_cnt > 0) else None
                    delay_raw = row["total_delay_days"]
                    delay_cnt = row["valid_delay_count"]
                    avg_delay = (Decimal(delay_raw) / Decimal(delay_cnt)) if (delay_raw is not None and delay_cnt > 0) else None

                    confidence = EvidenceConfidence.HIGH if ship_cnt >= 30 else EvidenceConfidence.LOW_VOLUME
                    limits: list[DataLimitation] = []
                    if ship_cnt < 30:
                        limits.append(DataLimitation(
                            code="LOW_VOLUME",
                            description=f"Route {origin}->{dest} has {ship_cnt} shipments (<30).",
                            impact="Elevated variance on route metrics.",
                        ))

                    item = RouteAnalysisItem(
                        rank=idx + 1,
                        origin=origin,
                        destination=dest,
                        shipment_count=ship_cnt,
                        total_freight_cost=tot_freight,
                        total_shipped_kg=tot_kg,
                        freight_cost_per_kg=cost_kg,
                        average_transit_time=avg_transit,
                        average_delivery_delay=avg_delay,
                        confidence=confidence,
                        limitations=tuple(limits),
                    )
                    routes.append(item)

                    evidence_items.append(
                        AnalyticsEvidenceItem(
                            metric_name="route_freight_cost",
                            calculated_value=tot_freight,
                            unit="currency",
                            date_basis="pickup_date",
                            period_start=filters.start_date,
                            period_end=filters.end_date,
                            confidence=confidence,
                            supporting_evidence=SupportingEvidence(
                                numerator=tot_freight,
                                eligible_rows=ship_cnt,
                                cohort_info={
                                    "rank": item.rank,
                                    "origin": origin,
                                    "destination": dest,
                                    "shipment_count": ship_cnt,
                                    "total_shipped_kg": tot_kg,
                                    "freight_cost_per_kg": cost_kg,
                                    "average_transit_time": avg_transit,
                                    "average_delivery_delay": avg_delay,
                                }
                            ),
                            limitations=tuple(limits),
                        )
                    )
            finally:
                cursor.close()

        general_limits = (
            DataLimitation(
                code="COMMON_CURRENCY_UNCONFIRMED",
                description="Route freight costs are computed in raw transaction currency units.",
                impact="Verify common currency regime across files.",
            ),
        )

        run_meta = self._get_run_metadata()
        freshness = self.get_freshness()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.ROUTE_ANALYSIS,
            filters_applied=filters,
            items=tuple(evidence_items),
            general_limitations=general_limits,
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            route_analyses=tuple(routes),
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_customer_delay_ranking(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Rank customers facing delivery delays, preventing order-line/shipment fan-out.

        Aggregates order lines from vw_delivery_performance and shipments from shipments
        in separate queries and joins at customer_id grain.
        """
        filters = request.filters
        where_lines: list[str] = []
        params_lines: list[str] = []
        where_ships: list[str] = []
        params_ships: list[str] = []

        if filters.carrier_ids:
            where_lines.append(
                "dp.order_line_id IN (SELECT order_line_id FROM shipments WHERE carrier_id IN (SELECT value FROM json_each(?)))"
            )
            params_lines.append(json.dumps(filters.carrier_ids))
            where_ships.append("s.carrier_id IN (SELECT value FROM json_each(?))")
            params_ships.append(json.dumps(filters.carrier_ids))

        if filters.product_categories:
            where_lines.append("dp.product_category IN (SELECT value FROM json_each(?))")
            params_lines.append(json.dumps(filters.product_categories))
            where_ships.append("p.product_category IN (SELECT value FROM json_each(?))")
            params_ships.append(json.dumps(filters.product_categories))

        if filters.start_date is not None and filters.end_date is not None:
            where_lines.append("dp.promised_delivery_date BETWEEN ? AND ?")
            params_lines.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))
            where_ships.append("s.actual_delivery_date BETWEEN ? AND ?")
            params_ships.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))

        where_lines_sql = ("WHERE " + " AND ".join(where_lines)) if where_lines else ""
        where_ships_sql = ("WHERE " + " AND ".join(where_ships)) if where_ships else ""

        line_stats: dict[str, dict[str, Any]] = {}
        ship_stats: dict[str, dict[str, Any]] = {}
        customer_names: dict[str, str] = {}

        with self._read_transaction() as db:
            # 1. Order-line delivery punctuality per customer
            sql_lines = f"""
            SELECT
                dp.customer_id,
                COUNT(dp.order_line_id) AS total_lines,
                COUNT(CASE WHEN dp.line_on_time IS NOT NULL THEN 1 END) AS eligible_lines,
                COUNT(CASE WHEN dp.line_on_time = 0 THEN 1 END) AS late_lines,
                COUNT(CASE WHEN dp.line_on_time = 1 THEN 1 END) AS on_time_lines
            FROM vw_delivery_performance dp
            {where_lines_sql}
            GROUP BY dp.customer_id
            """
            cursor = db.execute(sql_lines, params_lines)
            try:
                for row in cursor.fetchall():
                    c_id = row["customer_id"]
                    tot = row["total_lines"]
                    elig = row["eligible_lines"]
                    late = row["late_lines"]
                    ontime = row["on_time_lines"]
                    rate = (Decimal(late) / Decimal(elig) * Decimal(100)) if elig > 0 else None
                    ontime_pct = (Decimal(ontime) / Decimal(elig) * Decimal(100)) if elig > 0 else None
                    line_stats[c_id] = {
                        "total_lines": tot,
                        "eligible_lines": elig,
                        "late_lines": late,
                        "late_line_rate_pct": rate,
                        "on_time_delivery_pct": ontime_pct,
                    }
            finally:
                cursor.close()

            # 2. Shipment delay days per customer
            sql_ships = f"""
            SELECT
                o.customer_id,
                COUNT(s.shipment_id) AS shipment_count,
                COUNT(CASE WHEN s.delivery_delay_days > 0 THEN 1 END) AS delayed_shipment_count,
                COALESCE(SUM(s.delivery_delay_days), 0) AS total_delay_days,
                COUNT(s.delivery_delay_days) AS valid_delay_count
            FROM shipments s
            JOIN order_lines ol ON ol.order_line_id = s.order_line_id
            JOIN orders o ON o.order_id = ol.order_id
            JOIN products p ON p.product_id = ol.product_id
            {where_ships_sql}
            GROUP BY o.customer_id
            """
            cursor = db.execute(sql_ships, params_ships)
            try:
                for row in cursor.fetchall():
                    c_id = row["customer_id"]
                    tot_days = row["total_delay_days"]
                    cnt = row["valid_delay_count"]
                    avg_days = (Decimal(tot_days) / Decimal(cnt)) if cnt > 0 else None
                    ship_stats[c_id] = {
                        "shipment_count": row["shipment_count"],
                        "delayed_shipment_count": row["delayed_shipment_count"],
                        "total_delay_days": tot_days,
                        "average_delay_days": avg_days,
                    }
            finally:
                cursor.close()

            # 3. Customer master names
            all_cust_ids = sorted(set(line_stats.keys()) | set(ship_stats.keys()))
            if all_cust_ids:
                sql_names = "SELECT customer_id, customer_name FROM customers WHERE customer_id IN (SELECT value FROM json_each(?))"
                cursor = db.execute(sql_names, (json.dumps(all_cust_ids),))
                try:
                    for row in cursor.fetchall():
                        customer_names[row["customer_id"]] = row["customer_name"] or row["customer_id"]
                finally:
                    cursor.close()

        candidates: list[CustomerDelayItem] = []
        for c_id in all_cust_ids:
            ls = line_stats.get(c_id, {})
            ss = ship_stats.get(c_id, {})
            c_name = customer_names.get(c_id, c_id)
            elig = ls.get("eligible_lines", 0)
            late = ls.get("late_lines", 0)
            late_rate = ls.get("late_line_rate_pct")
            ontime_pct = ls.get("on_time_delivery_pct")
            delayed_ships = ss.get("delayed_shipment_count", 0)
            tot_days = ss.get("total_delay_days", 0)
            avg_days = ss.get("average_delay_days")

            confidence = EvidenceConfidence.HIGH if elig >= 30 else EvidenceConfidence.LOW_VOLUME
            limits: list[DataLimitation] = []
            if elig < 30:
                limits.append(DataLimitation(
                    code="LOW_VOLUME",
                    description=f"Customer {c_id} has {elig} eligible delivery lines (<30).",
                    impact="Elevated variance in delay rates.",
                ))

            candidates.append(
                CustomerDelayItem(
                    rank=0,
                    customer_id=c_id,
                    customer_name=c_name,
                    late_lines=late,
                    eligible_lines=elig,
                    late_line_rate_pct=late_rate,
                    on_time_delivery_pct=ontime_pct,
                    delayed_shipment_count=delayed_ships,
                    total_delay_days=tot_days,
                    average_delay_days=avg_days,
                    confidence=confidence,
                    limitations=tuple(limits),
                )
            )

        candidates.sort(
            key=lambda c: (
                -c.late_lines,
                -(c.late_line_rate_pct if c.late_line_rate_pct is not None else Decimal("-Infinity")),
                -c.total_delay_days,
                c.customer_id,
            )
        )

        ranked = [replace(c, rank=idx + 1) for idx, c in enumerate(candidates[:request.limit])]
        evidence_items: list[AnalyticsEvidenceItem] = []
        for c in ranked:
            evidence_items.append(
                AnalyticsEvidenceItem(
                    metric_name="customer_delivery_delays",
                    calculated_value=Decimal(c.late_lines),
                    unit="order_lines",
                    date_basis="promised_delivery_date",
                    period_start=filters.start_date,
                    period_end=filters.end_date,
                    confidence=c.confidence,
                    supporting_evidence=SupportingEvidence(
                        numerator=c.late_lines,
                        denominator=c.eligible_lines,
                        eligible_rows=c.eligible_lines,
                        cohort_info={
                            "rank": c.rank,
                            "customer_id": c.customer_id,
                            "customer_name": c.customer_name,
                            "late_lines": c.late_lines,
                            "eligible_lines": c.eligible_lines,
                            "late_line_rate_pct": c.late_line_rate_pct,
                            "on_time_delivery_pct": c.on_time_delivery_pct,
                            "delayed_shipment_count": c.delayed_shipment_count,
                            "total_delay_days": c.total_delay_days,
                            "average_delay_days": c.average_delay_days,
                        }
                    ),
                    limitations=c.limitations,
                    dimension=BreakdownDimension.CUSTOMER,
                    dimension_value=c.customer_id,
                )
            )

        general_limits = (
            DataLimitation(
                code="RECORDED_DELAYS_ONLY",
                description="Delivery delay metrics reflect logged promise vs delivery dates; transit reasons are self-reported.",
                impact="Distinguishes observational correlation from verified operational causation.",
            ),
        )

        run_meta = self._get_run_metadata()
        freshness = self.get_freshness()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.CUSTOMER_DELAY_RANKING,
            filters_applied=filters,
            items=tuple(evidence_items),
            general_limitations=general_limits,
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            customer_delay_rankings=tuple(ranked),
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_customer_freight_ranking(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Rank customers by total freight spending and freight cost per kg.

        Prevents 1:N fan-out by aggregating shipments directly at customer grain.
        """
        filters = request.filters
        where_clauses: list[str] = []
        params: list[str] = []

        if filters.carrier_ids:
            where_clauses.append("s.carrier_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.carrier_ids))
        if filters.product_categories:
            where_clauses.append("p.product_category IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.product_categories))
        if filters.start_date is not None and filters.end_date is not None:
            where_clauses.append("s.pickup_date BETWEEN ? AND ?")
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        sql = f"""
        SELECT
            o.customer_id,
            COALESCE(c.customer_name, o.customer_id) AS customer_name,
            COUNT(s.shipment_id) AS shipment_count,
            COUNT(DISTINCT s.order_line_id) AS order_line_count,
            SUM(s.freight_cost) AS total_freight_scaled,
            SUM(s.shipped_quantity * ol.unit_weight_kg) AS total_weight_scaled
        FROM shipments s
        JOIN order_lines ol ON ol.order_line_id = s.order_line_id
        JOIN orders o ON o.order_id = ol.order_id
        JOIN products p ON p.product_id = ol.product_id
        LEFT JOIN customers c ON c.customer_id = o.customer_id
        {where_sql}
        GROUP BY o.customer_id, c.customer_name
        ORDER BY SUM(s.freight_cost) DESC, o.customer_id ASC
        """

        ranked: list[CustomerFreightItem] = []
        evidence_items: list[AnalyticsEvidenceItem] = []

        with self._read_transaction() as db:
            cursor = db.execute(sql, params)
            try:
                rows = cursor.fetchall()
                for idx, row in enumerate(rows[:request.limit]):
                    c_id = row["customer_id"]
                    c_name = row["customer_name"]
                    ship_cnt = row["shipment_count"]
                    line_cnt = row["order_line_count"]
                    tot_freight = decode_scaled_decimal("shipments", "freight_cost", row["total_freight_scaled"]) or Decimal(0)
                    tot_weight_raw = row["total_weight_scaled"]
                    tot_kg = (Decimal(tot_weight_raw) / Decimal(1000)) if tot_weight_raw is not None else Decimal(0)
                    cost_kg = (tot_freight / tot_kg) if tot_kg > Decimal(0) else None

                    confidence = EvidenceConfidence.HIGH if ship_cnt >= 30 else EvidenceConfidence.LOW_VOLUME
                    limits: list[DataLimitation] = []
                    if ship_cnt < 30:
                        limits.append(DataLimitation(
                            code="LOW_VOLUME",
                            description=f"Customer {c_id} has {ship_cnt} shipments (<30).",
                            impact="Elevated variance in freight cost aggregates.",
                        ))

                    item = CustomerFreightItem(
                        rank=idx + 1,
                        customer_id=c_id,
                        customer_name=c_name,
                        total_freight_cost=tot_freight,
                        total_shipped_kg=tot_kg,
                        freight_cost_per_kg=cost_kg,
                        shipment_count=ship_cnt,
                        order_line_count=line_cnt,
                        confidence=confidence,
                        limitations=tuple(limits),
                    )
                    ranked.append(item)

                    evidence_items.append(
                        AnalyticsEvidenceItem(
                            metric_name="customer_freight_spending",
                            calculated_value=tot_freight,
                            unit="currency",
                            date_basis="pickup_date",
                            period_start=filters.start_date,
                            period_end=filters.end_date,
                            confidence=confidence,
                            supporting_evidence=SupportingEvidence(
                                numerator=tot_freight,
                                eligible_rows=ship_cnt,
                                cohort_info={
                                    "rank": item.rank,
                                    "customer_id": c_id,
                                    "customer_name": c_name,
                                    "total_freight_cost": tot_freight,
                                    "total_shipped_kg": tot_kg,
                                    "freight_cost_per_kg": cost_kg,
                                    "shipment_count": ship_cnt,
                                    "order_line_count": line_cnt,
                                }
                            ),
                            limitations=tuple(limits),
                            dimension=BreakdownDimension.CUSTOMER,
                            dimension_value=c_id,
                        )
                    )
            finally:
                cursor.close()

        general_limits = (
            DataLimitation(
                code="COMMON_CURRENCY_UNCONFIRMED",
                description="Monetary values are shown in raw transaction units; common currency code is not confirmed.",
                impact="Comparing values across different currency regimes requires business confirmation.",
            ),
        )

        run_meta = self._get_run_metadata()
        freshness = self.get_freshness()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.CUSTOMER_FREIGHT_RANKING,
            filters_applied=filters,
            items=tuple(evidence_items),
            general_limitations=general_limits,
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            customer_freight_rankings=tuple(ranked),
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def execute_supply_chain_summary(self, request: AnalyticsQueryRequest) -> AnalyticsQueryResult:
        """Generate a focused supply chain delivery and logistics performance summary.

        Reuses canonical M6 KPI services for OTIF, on-time, in-full, freight cost and delay.
        Evaluates primary delivery bottlenecks and inspects recorded shipment delay reasons
        under strict FACT vs HYPOTHESIS separation. Excludes irrelevant manufacturing/inventory metrics.
        """
        filters = request.filters

        # 1. Gather canonical executive delivery and freight KPIs
        otif_res = self._kpi_service.get_kpi_value("otif_pct", filters)
        ontime_res = self._kpi_service.get_kpi_value("on_time_delivery_pct", filters)
        infull_res = self._kpi_service.get_kpi_value("in_full_pct", filters)
        delay_res = self._kpi_service.get_kpi_value("average_delivery_delay", filters)
        freight_res = self._kpi_service.get_kpi_value("total_freight_cost", filters)
        cost_kg_res = self._kpi_service.get_kpi_value("freight_cost_per_kg", filters)
        transit_res = self._kpi_service.get_kpi_value("average_transit_time", filters)

        items: list[AnalyticsEvidenceItem] = [
            self._result_to_evidence(otif_res),
            self._result_to_evidence(ontime_res),
            self._result_to_evidence(infull_res),
            self._result_to_evidence(delay_res),
            self._result_to_evidence(freight_res),
            self._result_to_evidence(cost_kg_res),
            self._result_to_evidence(transit_res),
        ]

        # 2. Bottleneck diagnosis
        otif_val = otif_res.value
        ot_val = ontime_res.value
        if_val = infull_res.value

        if otif_val is None or otif_res.eligible_rows == 0:
            primary_bottleneck = "INSUFFICIENT_DATA"
            bottleneck_desc = "Insufficient eligible order lines to evaluate delivery bottlenecks."
        elif otif_val >= Decimal("95.0"):
            primary_bottleneck = "NONE"
            bottleneck_desc = f"Overall OTIF is healthy at {otif_val:.1f}%. Service standards are met."
        else:
            if ot_val is not None and if_val is not None:
                if ot_val < if_val:
                    primary_bottleneck = "ON_TIME_DELIVERY"
                    bottleneck_desc = (
                        f"Punctuality shortfall is the primary bottleneck: On-Time Delivery is {ot_val:.1f}% "
                        f"while In-Full Fulfillment is {if_val:.1f}% across {otif_res.eligible_rows} order lines."
                    )
                elif if_val < ot_val:
                    primary_bottleneck = "IN_FULL_FULFILLMENT"
                    bottleneck_desc = (
                        f"Quantity shortfall is the primary bottleneck: In-Full Fulfillment is {if_val:.1f}% "
                        f"while On-Time Delivery is {ot_val:.1f}% across {otif_res.eligible_rows} order lines."
                    )
                else:
                    primary_bottleneck = "CONCURRENT_SHORTFALL"
                    bottleneck_desc = (
                        f"Both punctuality and quantity fulfillment contribute equally to the OTIF gap "
                        f"(both at {ot_val:.1f}% across {otif_res.eligible_rows} order lines)."
                    )
            else:
                primary_bottleneck = "UNRESOLVED_COMPONENTS"
                bottleneck_desc = f"Overall OTIF is {otif_val:.1f}%, but component rates could not be fully resolved."

        findings: list[DiagnosticFinding] = [
            DiagnosticFinding(
                label=FindingLabel.FACT,
                summary=f"Overall OTIF is {otif_val:.1f}% (On-Time: {ot_val:.1f}%, In-Full: {if_val:.1f}%) over {otif_res.eligible_rows} eligible lines."
                if otif_val is not None else "Overall OTIF is undefined.",
                metric_name="otif_pct",
                date_basis="promised_delivery_date",
                evidence_ids=(_evidence_id("summary", "otif", str(otif_val)),),
                eligible_rows=otif_res.eligible_rows,
            ),
            DiagnosticFinding(
                label=FindingLabel.FACT,
                summary=bottleneck_desc,
                metric_name="otif_pct",
                date_basis="promised_delivery_date",
                evidence_ids=(_evidence_id("summary", "bottleneck", primary_bottleneck),),
                eligible_rows=otif_res.eligible_rows,
            ),
        ]

        # 3. Shipment delay reasons inspection
        where_clauses: list[str] = []
        params: list[str] = []
        if filters.customer_ids:
            where_clauses.append("o.customer_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.customer_ids))
        if filters.carrier_ids:
            where_clauses.append("s.carrier_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.carrier_ids))
        if filters.product_categories:
            where_clauses.append("p.product_category IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.product_categories))
        if filters.start_date is not None and filters.end_date is not None:
            where_clauses.append("s.actual_delivery_date BETWEEN ? AND ?")
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))

        where_clauses.append("s.delay_reason IS NOT NULL AND trim(s.delay_reason) != ''")
        where_sql = "WHERE " + " AND ".join(where_clauses)

        sql_reasons = f"""
        SELECT s.delay_reason, COUNT(*) AS count
        FROM shipments s
        JOIN order_lines ol ON ol.order_line_id = s.order_line_id
        JOIN orders o ON o.order_id = ol.order_id
        JOIN products p ON p.product_id = ol.product_id
        {where_sql}
        GROUP BY s.delay_reason
        ORDER BY count DESC
        """

        delay_reasons: list[tuple[str, int]] = []
        with self._read_transaction() as db:
            cursor = db.execute(sql_reasons, params)
            try:
                for row in cursor.fetchall():
                    delay_reasons.append((row["delay_reason"], row["count"]))
            finally:
                cursor.close()

        if delay_reasons:
            reasons_summary = ", ".join(f"{reason}: {cnt} shipments" for reason, cnt in delay_reasons[:5])
            findings.append(
                DiagnosticFinding(
                    label=FindingLabel.FACT,
                    summary=f"Prominent recorded shipment delay tags: {reasons_summary}.",
                    metric_name="average_delivery_delay",
                    date_basis="actual_delivery_date",
                    evidence_ids=(_evidence_id("summary", "delay_reasons", str(len(delay_reasons))),),
                    eligible_rows=delay_res.eligible_rows,
                )
            )
            findings.append(
                DiagnosticFinding(
                    label=FindingLabel.HYPOTHESIS,
                    summary="Recorded delay tags represent driver or carrier operational logs; true root causes require dispatch SLA verification.",
                    metric_name="average_delivery_delay",
                    date_basis="actual_delivery_date",
                    evidence_ids=(_evidence_id("summary", "delay_hypothesis", str(len(delay_reasons))),),
                    eligible_rows=delay_res.eligible_rows,
                )
            )

        # 4. Top delayed customer and top freight route highlights
        cust_delay_res = self.execute_customer_delay_ranking(replace(request, limit=1))
        top_delayed_cust = None
        if cust_delay_res.customer_delay_rankings:
            top_c = cust_delay_res.customer_delay_rankings[0]
            top_delayed_cust = f"{top_c.customer_name} ({top_c.late_lines} late lines, {top_c.total_delay_days} delay days)"

        route_res = self.execute_route_analysis(replace(request, limit=1))
        top_route = None
        if route_res.route_analyses:
            top_r = route_res.route_analyses[0]
            top_route = f"{top_r.origin} -> {top_r.destination} (Freight: {top_r.total_freight_cost})"

        summary_obj = SupplyChainSummary(
            otif_pct=otif_val,
            on_time_delivery_pct=ot_val,
            in_full_pct=if_val,
            average_delivery_delay=delay_res.value,
            total_freight_cost=freight_res.value,
            freight_cost_per_kg=cost_kg_res.value,
            average_transit_time=transit_res.value,
            primary_bottleneck=primary_bottleneck,
            bottleneck_description=bottleneck_desc,
            top_delay_reasons=tuple(delay_reasons),
            top_delayed_customer=top_delayed_cust,
            top_freight_route=top_route,
            limitations=tuple(otif_res.limitations if hasattr(otif_res, 'limitations') else ()),
        )

        run_meta = self._get_run_metadata()
        freshness = self.get_freshness()
        return AnalyticsQueryResult(
            operation=AnalyticsOperationType.SUPPLY_CHAIN_SUMMARY,
            filters_applied=filters,
            items=tuple(items),
            general_limitations=summary_obj.limitations,
            run_metadata=run_meta,
            captured_at_utc=encode_utc(datetime.now(timezone.utc)),
            findings=tuple(findings),
            supply_chain_summary=summary_obj,
            freshness=freshness,
            period_spec=request.period_spec,
        )

    def _calculate_carrier_otif(
        self, filters: AnalyticsFilters
    ) -> tuple[list[AnalyticsEvidenceItem], list[DataLimitation]]:
        """Calculate exclusive single-carrier line OTIF and identify split-shipment lines."""
        where_clauses: list[str] = []
        params: list[str] = []

        if filters.customer_ids:
            where_clauses.append("dp.customer_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.customer_ids))
        if filters.product_categories:
            where_clauses.append("dp.product_category IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.product_categories))
        if filters.carrier_ids:
            where_clauses.append("s.carrier_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(filters.carrier_ids))
        if filters.start_date is not None and filters.end_date is not None:
            where_clauses.append("dp.promised_delivery_date BETWEEN ? AND ?")
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        sql = f"""
        WITH line_carriers AS (
            SELECT
                order_line_id,
                COUNT(DISTINCT carrier_id) AS distinct_carriers,
                MIN(carrier_id) AS single_carrier_id
            FROM shipments
            GROUP BY order_line_id
        )
        SELECT DISTINCT
            dp.order_line_id,
            s.carrier_id,
            lc.distinct_carriers,
            dp.line_otif,
            dp.line_on_time,
            dp.line_in_full,
            dp.promised_delivery_date
        FROM vw_delivery_performance dp
        JOIN shipments s ON s.order_line_id = dp.order_line_id
        JOIN line_carriers lc ON lc.order_line_id = dp.order_line_id
        {where_sql}
        """

        carrier_stats: dict[str, dict[str, Any]] = {}
        mixed_line_ids: set[str] = set()

        with self._read_transaction() as db:
            cursor = db.execute(sql, params)
            try:
                for row in cursor.fetchall():
                    carrier = row["carrier_id"]
                    distinct_cnt = row["distinct_carriers"]
                    line_otif = row["line_otif"]

                    if carrier not in carrier_stats:
                        carrier_stats[carrier] = {
                            "exclusive_lines": 0,
                            "exclusive_otif_passes": 0,
                            "exclusive_on_time_passes": 0,
                            "exclusive_in_full_passes": 0,
                            "mixed_lines": 0,
                        }

                    if distinct_cnt == 1:
                        # Strictly single-carrier line: valid for exclusive carrier OTIF
                        if line_otif is not None:
                            carrier_stats[carrier]["exclusive_lines"] += 1
                            if line_otif == 1:
                                carrier_stats[carrier]["exclusive_otif_passes"] += 1
                            if row["line_on_time"] == 1:
                                carrier_stats[carrier]["exclusive_on_time_passes"] += 1
                            if row["line_in_full"] == 1:
                                carrier_stats[carrier]["exclusive_in_full_passes"] += 1
                    else:
                        # Multi-carrier split shipment
                        carrier_stats[carrier]["mixed_lines"] += 1
                        mixed_line_ids.add(row["order_line_id"])
            finally:
                cursor.close()

        items: list[AnalyticsEvidenceItem] = []
        general_limitations: list[DataLimitation] = []

        if mixed_line_ids:
            general_limitations.append(
                DataLimitation(
                    code="SPLIT_SHIPMENT_EXCLUSION",
                    description=(
                        f"Detected {len(mixed_line_ids)} distinct split order lines across multiple carriers. "
                        "Excluded multi-carrier lines from carrier OTIF to prevent duplicated or misleading attribution."
                    ),
                    impact="Exclusive single-carrier delivery lines only are attributed.",
                )
            )

        for carrier_id, stats in sorted(carrier_stats.items()):
            exclusive_lines = stats["exclusive_lines"]
            passes = stats["exclusive_otif_passes"]
            mixed_lines = stats["mixed_lines"]

            limitations: list[DataLimitation] = []
            if mixed_lines > 0:
                limitations.append(
                    DataLimitation(
                        code="MIXED_LINES_EXCLUDED",
                        description=f"{mixed_lines} multi-carrier split lines excluded for carrier {carrier_id}.",
                        impact="Only pure single-carrier lines are evaluated.",
                    )
                )

            if exclusive_lines < 30:
                confidence = EvidenceConfidence.LOW_VOLUME
                limitations.append(
                    DataLimitation(
                        code="LOW_VOLUME",
                        description=f"Carrier {carrier_id} has {exclusive_lines} exclusive lines (<30 sample floor).",
                        impact="Sample size insufficient for definitive ranking.",
                    )
                )
            else:
                confidence = EvidenceConfidence.HIGH

            if exclusive_lines == 0:
                calculated_value = None
                on_time_pct = None
                in_full_pct = None
                confidence = EvidenceConfidence.AMBIGUOUS_ATTRIBUTION
            else:
                calculated_value = (Decimal(passes) / Decimal(exclusive_lines)) * Decimal(100)
                on_time_pct = (Decimal(stats["exclusive_on_time_passes"]) / Decimal(exclusive_lines)) * Decimal(100)
                in_full_pct = (Decimal(stats["exclusive_in_full_passes"]) / Decimal(exclusive_lines)) * Decimal(100)

            items.append(
                AnalyticsEvidenceItem(
                    metric_name="carrier_exclusive_otif_pct",
                    calculated_value=calculated_value,
                    unit="percent",
                    date_basis="promised_delivery_date",
                    period_start=filters.start_date,
                    period_end=filters.end_date,
                    evidence_kind=EvidenceKind.EVIDENCE,
                    confidence=confidence,
                    supporting_evidence=SupportingEvidence(
                        numerator=passes if exclusive_lines > 0 else None,
                        denominator=exclusive_lines if exclusive_lines > 0 else None,
                        eligible_rows=exclusive_lines,
                        excluded_rows=mixed_lines,
                        cohort_info={
                            "carrier_id": carrier_id,
                            "exclusive_lines": exclusive_lines,
                            "exclusive_on_time_pct": on_time_pct,
                            "exclusive_in_full_pct": in_full_pct,
                            "mixed_lines_excluded": mixed_lines,
                        },
                    ),
                    limitations=tuple(limitations),
                    dimension=BreakdownDimension.CARRIER,
                    dimension_value=carrier_id,
                )
            )

        return items, general_limitations

    def _result_to_evidence(
        self,
        result: KPIResult,
        dimension: BreakdownDimension | None = None,
        dimension_value: str | date | None = None,
    ) -> AnalyticsEvidenceItem:
        """Convert a canonical M6 KPIResult to a structured evidence item."""
        limitations: list[DataLimitation] = []
        confidence = EvidenceConfidence.HIGH

        if result.eligible_rows == 0:
            confidence = EvidenceConfidence.INSUFFICIENT_DATA
            limitations.append(
                DataLimitation(
                    code="NO_ELIGIBLE_ROWS",
                    description=f"Zero eligible rows found for {result.key} in selected period/filters.",
                    impact="Metric value is undefined (None).",
                )
            )
        elif result.eligible_rows < 30:
            confidence = EvidenceConfidence.LOW_VOLUME
            limitations.append(
                DataLimitation(
                    code="LOW_SAMPLE_SIZE",
                    description=f"Eligible rows ({result.eligible_rows}) is below the recommended statistical threshold of 30.",
                    impact="Higher variance; interpret cautiously.",
                )
            )

        if result.excluded_rows > 0:
            limitations.append(
                DataLimitation(
                    code="EXCLUDED_ROWS",
                    description=f"{result.excluded_rows} records were excluded due to missing required dates or fields.",
                    impact="Exclusions are omitted from numerator/denominator.",
                )
            )

        return AnalyticsEvidenceItem(
            metric_name=result.key,
            calculated_value=result.value,
            unit=result.unit,
            date_basis=result.date_basis,
            period_start=result.period_start,
            period_end=result.period_end,
            evidence_kind=EvidenceKind.EVIDENCE,
            confidence=confidence,
            supporting_evidence=SupportingEvidence(
                numerator=result.numerator,
                denominator=result.denominator,
                eligible_rows=result.eligible_rows,
                excluded_rows=result.excluded_rows,
                date_unscoped_rows=result.date_unscoped_rows,
                comparison_value=result.comparison_value,
                absolute_change=result.absolute_change,
                percentage_change=result.percentage_change,
            ),
            limitations=tuple(limitations),
            dimension=dimension,
            dimension_value=dimension_value,
        )

    def _get_run_metadata(self) -> dict[str, Any]:
        """Fetch active ingestion run metadata."""
        with self._read_transaction() as db:
            row = db.execute(
                "SELECT ingestion_run_id, status, completed_at, source_row_count, accepted_row_count "
                "FROM ingestion_runs "
                "WHERE status IN ('ANALYTICS_READY', 'AI_PENDING', 'COMPLETED') "
                "ORDER BY received_at DESC, ingestion_run_id DESC LIMIT 1"
            ).fetchone()
            if row:
                return {
                    "ingestion_run_id": row["ingestion_run_id"],
                    "status": row["status"],
                    "completed_at": row["completed_at"],
                    "source_row_count": row["source_row_count"],
                    "accepted_row_count": row["accepted_row_count"],
                }
            return {}
