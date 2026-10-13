"""Public M6 KPI service over the row-safe analytical views."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import ContextManager, Mapping

from sqlalchemy import Connection, Engine

from supply_chain_analytics.kpi.models import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIBreakdown,
    KPIBundle,
    KPIContractError,
    KPIResult,
    KPITrendPoint,
    TrendInterval,
)
from supply_chain_analytics.kpi.queries import (
    breakdown_statement,
    delivery_operations_statement,
    freight_kpis_statement,
    inventory_kpis_statement,
    manufacturing_kpis_statement,
    service_kpis_statement,
)


PERCENTAGE_KEYS = frozenset(
    {
        "otif_pct",
        "on_time_delivery_pct",
        "in_full_pct",
        "production_attainment_pct",
        "schedule_adherence_pct",
        "defect_rate_pct",
        "good_yield_pct",
        "stockout_rate_pct",
        "reorder_breach_pct",
        "damage_pct",
        "vehicle_utilization_pct",
    }
)

META: Mapping[str, tuple[str, str, str]] = {
    "otif_pct": ("OTIF", "percent", "promised_delivery_date"),
    "on_time_delivery_pct": ("On-Time Delivery", "percent", "promised_delivery_date"),
    "in_full_pct": ("In-Full", "percent", "promised_delivery_date"),
    "production_attainment_pct": ("Production Attainment", "percent", "actual_completion_date"),
    "schedule_adherence_pct": ("Schedule Adherence", "percent", "planned_completion_date"),
    "defect_rate_pct": ("Defect Rate", "percent", "actual_completion_date"),
    "good_yield_pct": ("Good Yield", "percent", "actual_completion_date"),
    "downtime_total": ("Downtime Total", "minutes", "actual_completion_date"),
    "downtime_average": ("Downtime Average", "minutes", "actual_completion_date"),
    "stockout_rate_pct": ("Stock-Out Rate", "percent", "order_date_proxy"),
    "reorder_breach_count": ("Reorder Breach Count", "count", "order_date_proxy"),
    "reorder_breach_pct": ("Reorder Breach", "percent", "order_date_proxy"),
    "average_transit_time": ("Average Transit Time", "hours", "actual_delivery_date"),
    "average_turnaround_time": ("Average Turnaround Time", "hours", "actual_delivery_date"),
    "average_delivery_delay": ("Average Delivery Delay", "days", "actual_delivery_date"),
    "damage_pct": ("Damage", "percent", "actual_delivery_date"),
    "total_freight_cost": ("Total Freight Cost", "currency", "pickup_date"),
    "average_freight_cost": ("Average Freight Cost", "currency", "pickup_date"),
    "freight_cost_per_kg": ("Freight Cost per KG", "currency/kg", "pickup_date"),
    "vehicle_utilization_pct": ("Vehicle Utilization", "percent", "pickup_date"),
}


class KPIService:
    """Read-only KPI façade for callers using an Engine or owned Connection."""

    def __init__(self, connectable: Engine | Connection) -> None:
        self._connectable = connectable

    def get_executive_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        self._validate(filters, "executive")
        results = (
            self.get_delivery_freight_kpis(filters).results
            + self.get_manufacturing_kpis(filters).results
            + self.get_inventory_kpis(filters).results
        )
        order = {key: index for index, key in enumerate(META)}
        return KPIBundle("executive", filters, tuple(sorted(results, key=lambda item: order[item.key])))

    def get_manufacturing_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        self._validate(filters, "manufacturing")
        with self._connection() as connection:
            current = self._manufacturing(connection, filters)
            previous = self._previous_results(connection, filters, self._manufacturing)
        return KPIBundle("manufacturing", filters, self._comparisons(current, previous))

    def get_inventory_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        self._validate(filters, "inventory")
        with self._connection() as connection:
            current = self._inventory(connection, filters)
            previous = self._previous_results(connection, filters, self._inventory)
        return KPIBundle("inventory", filters, self._comparisons(current, previous))

    def get_delivery_freight_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        self._validate(filters, "delivery_freight")
        with self._connection() as connection:
            current = self._delivery_freight(connection, filters)
            previous = self._previous_results(connection, filters, self._delivery_freight)
        return KPIBundle("delivery_freight", filters, self._comparisons(current, previous))

    def get_otif_trend(
        self,
        filters: AnalyticsFilters,
        interval: TrendInterval,
    ) -> tuple[KPITrendPoint, ...]:
        return self._trend("otif_pct", filters, interval)

    def get_production_trend(
        self,
        filters: AnalyticsFilters,
        interval: TrendInterval,
    ) -> tuple[KPITrendPoint, ...]:
        return self._trend("production_attainment_pct", filters, interval)

    def get_stockout_by_warehouse(
        self, filters: AnalyticsFilters = AnalyticsFilters()
    ) -> tuple[KPIBreakdown, ...]:
        return self.get_kpi_breakdown("stockout_rate_pct", BreakdownDimension.WAREHOUSE, filters)

    def get_freight_by_carrier(
        self, filters: AnalyticsFilters = AnalyticsFilters()
    ) -> tuple[KPIBreakdown, ...]:
        return self.get_kpi_breakdown("total_freight_cost", BreakdownDimension.CARRIER, filters)

    def get_kpi_breakdown(
        self,
        kpi_key: str,
        dimension: BreakdownDimension,
        filters: AnalyticsFilters = AnalyticsFilters(),
    ) -> tuple[KPIBreakdown, ...]:
        if not isinstance(dimension, BreakdownDimension):
            raise KPIContractError("dimension must be an approved BreakdownDimension")
        domain = _domain_for_key(kpi_key)
        self._validate(filters, domain)
        statement = breakdown_statement(kpi_key, dimension, filters)
        with self._connection() as connection:
            rows = connection.execute(statement).mappings().all()
        label, unit, date_basis = META[kpi_key]
        return tuple(
            KPIBreakdown(
                kpi_key=kpi_key,
                dimension=dimension,
                dimension_value=row["dimension_value"],
                result=KPIResult(
                    key=kpi_key,
                    label=label,
                    value=_decimal(row["value"]),
                    unit=unit,
                    numerator=_numeric(row["numerator"]),
                    denominator=_numeric(row["denominator"]),
                    eligible_rows=int(row["eligible_rows"] or 0),
                    excluded_rows=int(row["excluded_rows"] or 0),
                    date_unscoped_rows=0,
                    period_start=filters.start_date,
                    period_end=filters.end_date,
                    date_basis=date_basis,
                ),
            )
            for row in rows
        )

    def _trend(
        self,
        key: str,
        filters: AnalyticsFilters,
        interval: TrendInterval,
    ) -> tuple[KPITrendPoint, ...]:
        if not isinstance(interval, TrendInterval):
            raise KPIContractError("interval must be TrendInterval.WEEK or TrendInterval.MONTH")
        dimension = (
            BreakdownDimension.WEEK
            if interval is TrendInterval.WEEK
            else BreakdownDimension.MONTH
        )
        breakdown = self.get_kpi_breakdown(key, dimension, filters)
        return tuple(
            KPITrendPoint(
                kpi_key=key,
                interval=interval,
                period_start=item.dimension_value,
                value=item.result.value,
                numerator=item.result.numerator,
                denominator=item.result.denominator,
                eligible_rows=item.result.eligible_rows,
                excluded_rows=item.result.excluded_rows,
            )
            for item in breakdown
        )

    def _manufacturing(self, connection: Connection, filters: AnalyticsFilters) -> tuple[KPIResult, ...]:
        row = connection.execute(manufacturing_kpis_statement(filters)).mappings().one()
        actual_unscoped = int(row["actual_date_unscoped"] or 0)
        planned_unscoped = int(row["planned_date_unscoped"] or 0)
        return (
            self._result("production_attainment_pct", filters, row["attainment_value"], row["attainment_numerator"], row["attainment_denominator"], row["attainment_eligible"], row["attainment_excluded"], actual_unscoped),
            self._result("schedule_adherence_pct", filters, row["schedule_value"], row["schedule_numerator"], row["schedule_denominator"], row["schedule_denominator"], row["schedule_excluded"], planned_unscoped),
            self._result("defect_rate_pct", filters, row["defect_value"], row["defect_numerator"], row["defect_denominator"], row["yield_eligible"], row["yield_excluded"], actual_unscoped),
            self._result("good_yield_pct", filters, row["yield_value"], row["yield_numerator"], row["yield_denominator"], row["yield_eligible"], row["yield_excluded"], actual_unscoped),
            self._result("downtime_total", filters, row["downtime_total"], row["downtime_total"], None, row["downtime_eligible"], row["downtime_excluded"], actual_unscoped),
            self._result("downtime_average", filters, row["downtime_average"], row["downtime_total"], row["downtime_eligible"], row["downtime_eligible"], row["downtime_excluded"], actual_unscoped),
        )

    def _inventory(self, connection: Connection, filters: AnalyticsFilters) -> tuple[KPIResult, ...]:
        row = connection.execute(inventory_kpis_statement(filters)).mappings().one()
        unscoped = int(row["date_unscoped"] or 0)
        return (
            self._result("stockout_rate_pct", filters, row["stockout_value"], row["stockout_numerator"], row["stockout_denominator"], row["stockout_denominator"], row["stockout_excluded"], unscoped),
            self._result("reorder_breach_count", filters, row["reorder_count"], row["reorder_count"], row["reorder_denominator"], row["reorder_denominator"], row["reorder_excluded"], unscoped),
            self._result("reorder_breach_pct", filters, row["reorder_value"], row["reorder_count"], row["reorder_denominator"], row["reorder_denominator"], row["reorder_excluded"], unscoped),
        )

    def _delivery_freight(self, connection: Connection, filters: AnalyticsFilters) -> tuple[KPIResult, ...]:
        service = connection.execute(service_kpis_statement(filters)).mappings().one()
        delivery = connection.execute(delivery_operations_statement(filters)).mappings().one()
        freight = connection.execute(freight_kpis_statement(filters)).mappings().one()
        service_unscoped = int(service["date_unscoped"] or 0)
        delivery_unscoped = int(delivery["date_unscoped"] or 0)
        freight_unscoped = int(freight["date_unscoped"] or 0)
        return (
            self._result("otif_pct", filters, service["otif_value"], service["otif_numerator"], service["otif_denominator"], service["otif_denominator"], service["otif_excluded"], service_unscoped),
            self._result("on_time_delivery_pct", filters, service["on_time_value"], service["on_time_numerator"], service["on_time_denominator"], service["on_time_denominator"], service["on_time_excluded"], service_unscoped),
            self._result("in_full_pct", filters, service["in_full_value"], service["in_full_numerator"], service["in_full_denominator"], service["in_full_denominator"], service["in_full_excluded"], service_unscoped),
            self._result("average_transit_time", filters, delivery["transit_value"], delivery["transit_total"], delivery["transit_eligible"], delivery["transit_eligible"], delivery["transit_excluded"], delivery_unscoped),
            self._result("average_turnaround_time", filters, delivery["turnaround_value"], delivery["turnaround_total"], delivery["turnaround_eligible"], delivery["turnaround_eligible"], delivery["turnaround_excluded"], delivery_unscoped),
            self._result("average_delivery_delay", filters, delivery["delay_value"], delivery["delay_total"], delivery["delay_eligible"], delivery["delay_eligible"], delivery["delay_excluded"], delivery_unscoped),
            self._result("damage_pct", filters, delivery["damage_value"], delivery["damage_numerator"], delivery["damage_denominator"], delivery["damage_eligible"], delivery["damage_excluded"], delivery_unscoped),
            self._result("total_freight_cost", filters, freight["freight_total"], freight["freight_total"], None, freight["freight_eligible"], freight["freight_excluded"], freight_unscoped),
            self._result("average_freight_cost", filters, freight["freight_average"], freight["freight_total"], freight["freight_eligible"], freight["freight_eligible"], freight["freight_excluded"], freight_unscoped),
            self._result("freight_cost_per_kg", filters, freight["cost_per_kg_value"], freight["cost_per_kg_numerator"], freight["cost_per_kg_denominator"], freight["cost_per_kg_eligible"], freight["cost_per_kg_excluded"], freight_unscoped),
            self._result("vehicle_utilization_pct", filters, freight["utilization_value"], freight["utilization_numerator"], freight["utilization_denominator"], freight["utilization_eligible"], freight["utilization_excluded"], freight_unscoped),
        )

    def _result(
        self,
        key: str,
        filters: AnalyticsFilters,
        value,
        numerator,
        denominator,
        eligible,
        excluded,
        unscoped,
    ) -> KPIResult:
        label, unit, date_basis = META[key]
        return KPIResult(
            key=key,
            label=label,
            value=_decimal(value),
            unit=unit,
            numerator=_numeric(numerator),
            denominator=_numeric(denominator),
            eligible_rows=int(eligible or 0),
            excluded_rows=int(excluded or 0),
            date_unscoped_rows=int(unscoped or 0),
            period_start=filters.start_date,
            period_end=filters.end_date,
            date_basis=date_basis,
        )

    def _previous_results(self, connection, filters, fetcher):
        if filters.start_date is None:
            return ()
        days = (filters.end_date - filters.start_date).days + 1
        previous_end = filters.start_date - timedelta(days=1)
        previous_start = previous_end - timedelta(days=days - 1)
        previous_filters = replace(filters, start_date=previous_start, end_date=previous_end)
        return fetcher(connection, previous_filters)

    def _comparisons(
        self,
        current: tuple[KPIResult, ...],
        previous: tuple[KPIResult, ...],
    ) -> tuple[KPIResult, ...]:
        if not previous:
            return current
        prior = {item.key: item for item in previous}
        results = []
        for item in current:
            previous_value = prior[item.key].value
            absolute = None
            percentage = None
            if item.value is not None and previous_value is not None:
                absolute = item.value - previous_value
                if previous_value != 0:
                    percentage = absolute / abs(previous_value) * Decimal(100)
            results.append(
                replace(
                    item,
                    comparison_value=previous_value,
                    absolute_change=absolute,
                    percentage_change=percentage,
                )
            )
        return tuple(results)

    def _validate(self, filters: AnalyticsFilters, domain: str) -> None:
        unsupported: list[str] = []
        if domain in {"manufacturing"}:
            if filters.warehouse_ids:
                unsupported.append("warehouse_ids")
            if filters.carrier_ids:
                unsupported.append("carrier_ids")
        elif domain in {"inventory"}:
            if filters.plant_ids:
                unsupported.append("plant_ids")
            if filters.carrier_ids:
                unsupported.append("carrier_ids")
        elif domain in {"delivery_freight", "service", "freight"}:
            if filters.plant_ids:
                unsupported.append("plant_ids")
            if filters.warehouse_ids:
                unsupported.append("warehouse_ids")
        elif domain == "executive":
            if filters.plant_ids:
                unsupported.append("plant_ids")
            if filters.warehouse_ids:
                unsupported.append("warehouse_ids")
            if filters.carrier_ids:
                unsupported.append("carrier_ids")
        if unsupported:
            joined = ", ".join(unsupported)
            raise KPIContractError(f"unsupported filters for {domain}: {joined}")

    def _connection(self) -> ContextManager[Connection]:
        if isinstance(self._connectable, Connection):
            return nullcontext(self._connectable)
        return self._connectable.connect()


def _domain_for_key(key: str) -> str:
    if key not in META:
        raise KPIContractError(f"unknown KPI key {key!r}")
    if key in {
        "production_attainment_pct",
        "schedule_adherence_pct",
        "defect_rate_pct",
        "good_yield_pct",
        "downtime_total",
        "downtime_average",
    }:
        return "manufacturing"
    if key in {"stockout_rate_pct", "reorder_breach_count", "reorder_breach_pct"}:
        return "inventory"
    return "delivery_freight"


def _decimal(value) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _numeric(value) -> Decimal | int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return _decimal(value)

