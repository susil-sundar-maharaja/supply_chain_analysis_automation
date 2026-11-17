"""Read-only M6-compatible KPIs over the isolated SQLite prototype views."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
import json
import sqlite3
from typing import Callable, Mapping

from supply_chain_analytics.kpi.models import (
    AnalyticsFilters, BreakdownDimension, KPIBreakdown, KPIBundle,
    KPIContractError, KPIResult, KPITrendPoint, TrendInterval,
)
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.sqlite_poc_schema import connect_prototype, decode_scaled_decimal


PAGE_ROWS = 512
_PRODUCTION = "vw_production_performance"
_INVENTORY = "vw_inventory_health"
_DELIVERY = "vw_delivery_performance"
_FREIGHT = "vw_freight_cost_analysis"
_COMMON = ("customer_ids", "product_categories")
_COUNTED = frozenset({
    "otif_pct", "on_time_delivery_pct", "in_full_pct", "schedule_adherence_pct",
    "stockout_rate_pct", "reorder_breach_count", "reorder_breach_pct",
})
_PERCENT = frozenset({
    "otif_pct", "on_time_delivery_pct", "in_full_pct",
    "production_attainment_pct", "schedule_adherence_pct", "defect_rate_pct",
    "good_yield_pct", "stockout_rate_pct", "reorder_breach_pct", "damage_pct",
    "vehicle_utilization_pct",
})


def _scaled(row: sqlite3.Row, table: str, column: str) -> Decimal | None:
    return decode_scaled_decimal(table, column, row[column])


@dataclass(frozen=True)
class _Spec:
    view: str
    date_column: str
    measure: Callable[[sqlite3.Row], tuple[int | Decimal, int | Decimal | None] | None]
    dimensions: frozenset[BreakdownDimension]


_SERVICE_DIMENSIONS = frozenset({
    BreakdownDimension.CUSTOMER, BreakdownDimension.PRODUCT,
    BreakdownDimension.PRODUCT_CATEGORY, BreakdownDimension.SUPPLIER,
    BreakdownDimension.WEEK, BreakdownDimension.MONTH,
})
_PRODUCTION_DIMENSIONS = _SERVICE_DIMENSIONS | {BreakdownDimension.PLANT}
_INVENTORY_DIMENSIONS = _SERVICE_DIMENSIONS | {BreakdownDimension.WAREHOUSE}
_FREIGHT_DIMENSIONS = _SERVICE_DIMENSIONS | {
    BreakdownDimension.CARRIER, BreakdownDimension.VEHICLE_TYPE,
}


def _flag(row: sqlite3.Row, column: str) -> tuple[int, int] | None:
    value = row[column]
    return (int(value), 1) if value is not None else None


def _attainment(row: sqlite3.Row) -> tuple[int, int] | None:
    return (row["actual_production_qty"], row["planned_production_qty"]) if row["planned_production_qty"] > 0 else None


def _schedule(row: sqlite3.Row) -> tuple[int, int] | None:
    planned, actual = row["planned_completion_date"], row["actual_completion_date"]
    return (int(actual <= planned), 1) if planned is not None and actual is not None else None


def _yield(row: sqlite3.Row, *, good: bool) -> tuple[int, int] | None:
    actual = row["actual_production_qty"]
    if actual <= 0:
        return None
    defects = row["defective_quantity"]
    return (actual - defects if good else defects, actual)


def _downtime(row: sqlite3.Row, *, average: bool) -> tuple[int, int | None] | None:
    value = row["downtime_minutes"]
    return (value, 1 if average else None) if value is not None else None


def _reorder(row: sqlite3.Row) -> tuple[int, int] | None:
    closing, level = row["closing_stock"], row["reorder_level"]
    return (int(closing < level), 1) if closing is not None and level is not None else None


def _average(row: sqlite3.Row, column: str) -> tuple[int | Decimal, int] | None:
    value = row[column]
    if value is None:
        return None
    if column in {"transit_time_hours", "turnaround_time_hours"}:
        value = _scaled(row, "shipments", column)
    return (value, 1)


def _damage(row: sqlite3.Row) -> tuple[int, int] | None:
    quantity, damaged = row["shipped_quantity"], row["damaged_quantity"]
    return (damaged, quantity) if quantity > 0 and damaged is not None else None


def _freight_cost(row: sqlite3.Row, *, average: bool) -> tuple[Decimal, int | None] | None:
    cost = _scaled(row, "shipments", "freight_cost")
    return (cost, 1 if average else None) if cost is not None else None


def _cost_per_kg(row: sqlite3.Row) -> tuple[Decimal, Decimal] | None:
    cost = _scaled(row, "shipments", "freight_cost")
    weight = _scaled(row, "order_lines", "unit_weight_kg")
    quantity = row["shipped_quantity"]
    return (cost, quantity * weight) if cost is not None and quantity > 0 and weight is not None and weight > 0 else None


def _utilization(row: sqlite3.Row) -> tuple[Decimal, Decimal] | None:
    capacity = _scaled(row, "vehicles", "vehicle_capacity_kg")
    weight = _scaled(row, "order_lines", "unit_weight_kg")
    quantity = row["shipped_quantity"]
    return (quantity * weight, capacity) if capacity is not None and capacity > 0 and weight is not None and quantity is not None else None


SPECS: Mapping[str, _Spec] = {
    "otif_pct": _Spec(_DELIVERY, "promised_delivery_date", lambda r: _flag(r, "line_otif"), _SERVICE_DIMENSIONS),
    "on_time_delivery_pct": _Spec(_DELIVERY, "promised_delivery_date", lambda r: _flag(r, "line_on_time"), _SERVICE_DIMENSIONS),
    "in_full_pct": _Spec(_DELIVERY, "promised_delivery_date", lambda r: _flag(r, "line_in_full"), _SERVICE_DIMENSIONS),
    "production_attainment_pct": _Spec(_PRODUCTION, "actual_completion_date", _attainment, _PRODUCTION_DIMENSIONS),
    "schedule_adherence_pct": _Spec(_PRODUCTION, "planned_completion_date", _schedule, _PRODUCTION_DIMENSIONS),
    "defect_rate_pct": _Spec(_PRODUCTION, "actual_completion_date", lambda r: _yield(r, good=False), _PRODUCTION_DIMENSIONS),
    "good_yield_pct": _Spec(_PRODUCTION, "actual_completion_date", lambda r: _yield(r, good=True), _PRODUCTION_DIMENSIONS),
    "downtime_total": _Spec(_PRODUCTION, "actual_completion_date", lambda r: _downtime(r, average=False), _PRODUCTION_DIMENSIONS),
    "downtime_average": _Spec(_PRODUCTION, "actual_completion_date", lambda r: _downtime(r, average=True), _PRODUCTION_DIMENSIONS),
    "stockout_rate_pct": _Spec(_INVENTORY, "order_date_proxy", lambda r: _flag(r, "stockout_flag"), _INVENTORY_DIMENSIONS),
    "reorder_breach_count": _Spec(_INVENTORY, "order_date_proxy", _reorder, _INVENTORY_DIMENSIONS),
    "reorder_breach_pct": _Spec(_INVENTORY, "order_date_proxy", _reorder, _INVENTORY_DIMENSIONS),
    "average_transit_time": _Spec(_FREIGHT, "actual_delivery_date", lambda r: _average(r, "transit_time_hours"), _FREIGHT_DIMENSIONS),
    "average_turnaround_time": _Spec(_FREIGHT, "actual_delivery_date", lambda r: _average(r, "turnaround_time_hours"), _FREIGHT_DIMENSIONS),
    "average_delivery_delay": _Spec(_FREIGHT, "actual_delivery_date", lambda r: _average(r, "delivery_delay_days"), _FREIGHT_DIMENSIONS),
    "damage_pct": _Spec(_FREIGHT, "actual_delivery_date", _damage, _FREIGHT_DIMENSIONS),
    "total_freight_cost": _Spec(_FREIGHT, "pickup_date", lambda r: _freight_cost(r, average=False), _FREIGHT_DIMENSIONS),
    "average_freight_cost": _Spec(_FREIGHT, "pickup_date", lambda r: _freight_cost(r, average=True), _FREIGHT_DIMENSIONS),
    "freight_cost_per_kg": _Spec(_FREIGHT, "pickup_date", _cost_per_kg, _FREIGHT_DIMENSIONS),
    "vehicle_utilization_pct": _Spec(_FREIGHT, "pickup_date", _utilization, _FREIGHT_DIMENSIONS),
}


@dataclass
class _Aggregate:
    scoped: int = 0
    unscoped: int = 0
    eligible: int = 0
    numerator: int | Decimal | None = None
    denominator: int | Decimal | None = None

    def consume(self, spec: _Spec, row: sqlite3.Row, start: date | None, end: date | None) -> None:
        raw_date = row[spec.date_column]
        if start is not None and raw_date is None:
            self.unscoped += 1
        if start is not None and (raw_date is None or not start.isoformat() <= raw_date <= end.isoformat()):
            return
        self.scoped += 1
        parts = spec.measure(row)
        if parts is None:
            return
        numerator, denominator = parts
        self.eligible += 1
        self.numerator = numerator if self.numerator is None else _exact_add(self.numerator, numerator)
        if denominator is not None:
            self.denominator = denominator if self.denominator is None else _exact_add(self.denominator, denominator)


def _exact_add(left: int | Decimal, right: int | Decimal) -> int | Decimal:
    if isinstance(left, int) and isinstance(right, int):
        return left + right  # Python integers cannot overflow at 64 bits.
    first, second = Decimal(left), Decimal(right)
    low_exponent = min(first.as_tuple().exponent, second.as_tuple().exponent)
    precision = max(first.adjusted(), second.adjusted()) - low_exponent + 2
    with localcontext() as context:
        context.prec = max(precision, 28)
        return first + second


def _value(key: str, numerator: int | Decimal | None, denominator: int | Decimal | None) -> Decimal | None:
    if key in {"downtime_total", "total_freight_cost", "reorder_breach_count"}:
        return Decimal(numerator) if numerator is not None else None
    if denominator is None or denominator == 0 or numerator is None:
        return None
    ratio = Decimal(numerator) / Decimal(denominator)
    return ratio * 100 if key in _PERCENT else ratio


def _result(key: str, filters: AnalyticsFilters, aggregate: _Aggregate, *, breakdown: bool = False) -> KPIResult:
    label, unit, basis = META[key]
    numerator = aggregate.numerator if aggregate.eligible else (0 if key in _COUNTED else None)
    denominator = aggregate.denominator if aggregate.eligible else (0 if key in _COUNTED or key in {"downtime_average", "average_transit_time", "average_turnaround_time", "average_delivery_delay", "average_freight_cost"} else None)
    if key in {"downtime_total", "total_freight_cost"}:
        denominator = None
    return KPIResult(
        key=key, label=label, value=_value(key, numerator, denominator), unit=unit,
        numerator=numerator, denominator=denominator, eligible_rows=aggregate.eligible,
        excluded_rows=aggregate.scoped - aggregate.eligible,
        date_unscoped_rows=0 if breakdown else aggregate.unscoped,
        period_start=filters.start_date, period_end=filters.end_date, date_basis=basis,
    )


def _domain(key: str) -> str:
    if key not in SPECS:
        raise KPIContractError(f"unknown KPI key {key!r}")
    view = SPECS[key].view
    return "manufacturing" if view == _PRODUCTION else "inventory" if view == _INVENTORY else "delivery_freight"


def _validate(filters: AnalyticsFilters, domain: str) -> None:
    if not isinstance(filters, AnalyticsFilters):
        raise KPIContractError("filters must be AnalyticsFilters")
    if domain == "manufacturing":
        unsupported = ("warehouse_ids", "carrier_ids")
    elif domain == "inventory":
        unsupported = ("plant_ids", "carrier_ids")
    elif domain == "executive":
        unsupported = ("plant_ids", "warehouse_ids", "carrier_ids")
    else:
        unsupported = ("plant_ids", "warehouse_ids")
    present = [name for name in unsupported if getattr(filters, name)]
    if present:
        raise KPIContractError(f"unsupported filters for {domain}: {', '.join(present)}")


def _where(view: str, filters: AnalyticsFilters) -> tuple[str, list[str]]:
    columns = {
        "customer_ids": "customer_id", "product_categories": "product_category",
        "plant_ids": "plant_id", "warehouse_ids": "warehouse_id", "carrier_ids": "carrier_id",
    }
    conditions: list[str] = []
    params: list[str] = []
    allowed = list(_COMMON)
    if view == _PRODUCTION:
        allowed.append("plant_ids")
    if view == _INVENTORY:
        allowed.append("warehouse_ids")
    if view == _FREIGHT:
        allowed.append("carrier_ids")
    for name in allowed:
        values = getattr(filters, name)
        if values:
            conditions.append(f"{columns[name]} IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(values))
    if view == _DELIVERY and filters.carrier_ids:
        values = filters.carrier_ids
        conditions.append(
            "EXISTS (SELECT 1 FROM shipments AS s WHERE s.order_line_id = "
            "vw_delivery_performance.order_line_id AND "
            "s.carrier_id IN (SELECT value FROM json_each(?)))"
        )
        params.append(json.dumps(values))
    return (" WHERE " + " AND ".join(conditions) if conditions else ""), params


def _pages(cursor: sqlite3.Cursor):
    while page := cursor.fetchmany(PAGE_ROWS):
        yield from page


def _execute(db: sqlite3.Connection, sql: str, params: list[str]) -> sqlite3.Cursor:
    try:
        return db.execute(sql, params)
    except sqlite3.OperationalError as exc:
        if "integer overflow" in str(exc).lower():
            raise OverflowError("SQLite analytical view integer overflow") from exc
        raise


def _previous(filters: AnalyticsFilters) -> AnalyticsFilters | None:
    if filters.start_date is None:
        return None
    days = (filters.end_date - filters.start_date).days + 1
    previous_end = filters.start_date - timedelta(days=1)
    return replace(filters, start_date=previous_end - timedelta(days=days - 1), end_date=previous_end)


def _comparison(current: KPIResult, previous: KPIResult | None) -> KPIResult:
    if previous is None:
        return current
    prior = previous.value
    absolute = current.value - prior if current.value is not None and prior is not None else None
    percentage = absolute / abs(prior) * 100 if absolute is not None and prior != 0 else None
    return replace(current, comparison_value=prior, absolute_change=absolute, percentage_change=percentage)


_DIMENSION_COLUMNS = {
    BreakdownDimension.PLANT: "plant_id", BreakdownDimension.WAREHOUSE: "warehouse_id",
    BreakdownDimension.CUSTOMER: "customer_id", BreakdownDimension.PRODUCT: "product_id",
    BreakdownDimension.PRODUCT_CATEGORY: "product_category",
    BreakdownDimension.SUPPLIER: "supplier_id", BreakdownDimension.CARRIER: "carrier_id",
    BreakdownDimension.VEHICLE_TYPE: "vehicle_type",
}


def _dimension_sql(dimension: BreakdownDimension, basis: str) -> str:
    if dimension in _DIMENSION_COLUMNS:
        return _DIMENSION_COLUMNS[dimension]
    if dimension is BreakdownDimension.MONTH:
        return f"substr({basis}, 1, 7) || '-01'"
    if dimension is BreakdownDimension.WEEK:
        return f"date({basis}, '-' || ((CAST(strftime('%w', {basis}) AS INTEGER) + 6) % 7) || ' days')"
    raise KPIContractError(f"unsupported breakdown dimension {dimension.value}")


class SQLitePoCKPIService:
    """Open the S2-A database for bounded, read-only KPI queries."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = Path(database_path)

    def get_executive_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        _validate(filters, "executive")
        results = self.get_delivery_freight_kpis(filters).results + self.get_manufacturing_kpis(filters).results + self.get_inventory_kpis(filters).results
        order = {key: index for index, key in enumerate(META)}
        return KPIBundle("executive", filters, tuple(sorted(results, key=lambda item: order[item.key])))

    def get_manufacturing_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        return self._bundle("manufacturing", filters)

    def get_inventory_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        return self._bundle("inventory", filters)

    def get_delivery_freight_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        return self._bundle("delivery_freight", filters)

    def _bundle(self, domain: str, filters: AnalyticsFilters) -> KPIBundle:
        _validate(filters, domain)
        keys = tuple(key for key in META if _domain(key) == domain)
        current = {key: _Aggregate() for key in keys}
        previous_filters = _previous(filters)
        previous = {key: _Aggregate() for key in keys} if previous_filters else None
        views = dict.fromkeys(SPECS[key].view for key in keys)
        with closing(connect_prototype(self._database_path)) as db:
            db.row_factory = sqlite3.Row
            for view in views:
                view_keys = tuple(key for key in keys if SPECS[key].view == view)
                where, params = _where(view, filters)
                try:
                    for row in _pages(_execute(db, f"SELECT * FROM {view}{where}", params)):
                        for key in view_keys:
                            spec = SPECS[key]
                            current[key].consume(spec, row, filters.start_date, filters.end_date)
                            if previous is not None:
                                previous[key].consume(spec, row, previous_filters.start_date, previous_filters.end_date)
                except sqlite3.OperationalError as exc:
                    if "integer overflow" in str(exc).lower():
                        raise OverflowError("SQLite analytical view integer overflow") from exc
                    raise
        results = tuple(_comparison(
            _result(key, filters, current[key]),
            _result(key, previous_filters, previous[key]) if previous is not None else None,
        ) for key in keys)
        return KPIBundle(domain, filters, results)

    def get_kpi_breakdown(
        self, kpi_key: str, dimension: BreakdownDimension,
        filters: AnalyticsFilters = AnalyticsFilters(),
    ) -> tuple[KPIBreakdown, ...]:
        if not isinstance(dimension, BreakdownDimension):
            raise KPIContractError("dimension must be an approved BreakdownDimension")
        domain = _domain(kpi_key)
        _validate(filters, domain)
        spec = SPECS[kpi_key]
        if dimension not in spec.dimensions:
            raise KPIContractError(f"{dimension.value} breakdown is unsupported for {kpi_key}")
        expression = _dimension_sql(dimension, spec.date_column)
        where, params = _where(spec.view, filters)
        conditions = [where[7:]] if where else []
        if filters.start_date is not None:
            conditions.append(f"{spec.date_column} BETWEEN ? AND ?")
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))
        if dimension in {BreakdownDimension.WEEK, BreakdownDimension.MONTH}:
            conditions.append(f"{spec.date_column} IS NOT NULL")
        predicate = " WHERE " + " AND ".join(conditions) if conditions else ""
        sql = f"SELECT *, {expression} AS _dimension_value FROM {spec.view}{predicate} ORDER BY _dimension_value IS NULL, _dimension_value"
        results: list[KPIBreakdown] = []
        with closing(connect_prototype(self._database_path)) as db:
            db.row_factory = sqlite3.Row
            group = object()
            aggregate = _Aggregate()
            try:
                for row in _pages(_execute(db, sql, params)):
                    value = row["_dimension_value"]
                    if group != value:
                        if aggregate.scoped:
                            results.append(self._breakdown(kpi_key, dimension, group, filters, aggregate))
                        group, aggregate = value, _Aggregate()
                    aggregate.consume(spec, row, filters.start_date, filters.end_date)
                if aggregate.scoped:
                    results.append(self._breakdown(kpi_key, dimension, group, filters, aggregate))
            except sqlite3.OperationalError as exc:
                if "integer overflow" in str(exc).lower():
                    raise OverflowError("SQLite analytical view integer overflow") from exc
                raise
        return tuple(results)

    @staticmethod
    def _breakdown(key: str, dimension: BreakdownDimension, value: str | None, filters: AnalyticsFilters, aggregate: _Aggregate) -> KPIBreakdown:
        if value is not None and dimension in {BreakdownDimension.WEEK, BreakdownDimension.MONTH}:
            value = date.fromisoformat(value)
        return KPIBreakdown(key, dimension, value, _result(key, filters, aggregate, breakdown=True))

    def get_stockout_by_warehouse(self, filters: AnalyticsFilters = AnalyticsFilters()) -> tuple[KPIBreakdown, ...]:
        return self.get_kpi_breakdown("stockout_rate_pct", BreakdownDimension.WAREHOUSE, filters)

    def get_freight_by_carrier(self, filters: AnalyticsFilters = AnalyticsFilters()) -> tuple[KPIBreakdown, ...]:
        return self.get_kpi_breakdown("total_freight_cost", BreakdownDimension.CARRIER, filters)

    def _trend(self, key: str, filters: AnalyticsFilters, interval: TrendInterval) -> tuple[KPITrendPoint, ...]:
        if not isinstance(interval, TrendInterval):
            raise KPIContractError("interval must be TrendInterval.WEEK or TrendInterval.MONTH")
        dimension = BreakdownDimension.WEEK if interval is TrendInterval.WEEK else BreakdownDimension.MONTH
        return tuple(KPITrendPoint(
            kpi_key=key, interval=interval, period_start=item.dimension_value,
            value=item.result.value, numerator=item.result.numerator,
            denominator=item.result.denominator, eligible_rows=item.result.eligible_rows,
            excluded_rows=item.result.excluded_rows,
        ) for item in self.get_kpi_breakdown(key, dimension, filters))

    def get_otif_trend(self, filters: AnalyticsFilters, interval: TrendInterval) -> tuple[KPITrendPoint, ...]:
        return self._trend("otif_pct", filters, interval)

    def get_production_trend(self, filters: AnalyticsFilters, interval: TrendInterval) -> tuple[KPITrendPoint, ...]:
        return self._trend("production_attainment_pct", filters, interval)

    def get_freight_cost_trend(self, filters: AnalyticsFilters, interval: TrendInterval) -> tuple[KPITrendPoint, ...]:
        return self._trend("total_freight_cost", filters, interval)
