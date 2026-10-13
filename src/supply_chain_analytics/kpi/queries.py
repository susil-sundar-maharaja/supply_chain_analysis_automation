"""Parameterized SQLAlchemy statements for the M6 analytical contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    MetaData,
    Numeric,
    String,
    Table,
    and_,
    case,
    cast,
    exists,
    func,
    literal,
    select,
    true,
)
from sqlalchemy.sql import ColumnElement, Select

from supply_chain_analytics.database import tables
from supply_chain_analytics.kpi.models import (
    AnalyticsFilters,
    BreakdownDimension,
    KPIContractError,
)


_views = MetaData()

production_view = Table(
    "vw_production_performance",
    _views,
    Column("production_order_id", String),
    Column("order_line_id", String),
    Column("plant_id", String),
    Column("order_id", String),
    Column("customer_id", String),
    Column("product_id", String),
    Column("product_category", String),
    Column("supplier_id", String),
    Column("planned_production_qty", BigInteger),
    Column("actual_production_qty", BigInteger),
    Column("planned_start_date", Date),
    Column("actual_start_date", Date),
    Column("planned_completion_date", Date),
    Column("actual_completion_date", Date),
    Column("defective_quantity", BigInteger),
    Column("downtime_minutes", BigInteger),
    schema="analytics",
)

inventory_view = Table(
    "vw_inventory_health",
    _views,
    Column("inventory_record_id", BigInteger),
    Column("order_line_id", String),
    Column("warehouse_id", String),
    Column("order_id", String),
    Column("customer_id", String),
    Column("product_id", String),
    Column("product_category", String),
    Column("supplier_id", String),
    Column("order_date_proxy", Date),
    Column("closing_stock", BigInteger),
    Column("reorder_level", BigInteger),
    Column("stockout_flag", Boolean),
    schema="analytics",
)

delivery_view = Table(
    "vw_delivery_performance",
    _views,
    Column("order_line_id", String),
    Column("order_id", String),
    Column("customer_id", String),
    Column("product_id", String),
    Column("product_category", String),
    Column("supplier_id", String),
    Column("ordered_quantity", BigInteger),
    Column("shipment_count", BigInteger),
    Column("delivered_quantity_total", BigInteger),
    Column("promised_delivery_date", Date),
    Column("final_actual_delivery_date", Date),
    Column("line_in_full", Boolean),
    Column("line_on_time", Boolean),
    Column("line_otif", Boolean),
    schema="analytics",
)

freight_view = Table(
    "vw_freight_cost_analysis",
    _views,
    Column("shipment_id", String),
    Column("order_line_id", String),
    Column("order_id", String),
    Column("customer_id", String),
    Column("product_id", String),
    Column("product_category", String),
    Column("supplier_id", String),
    Column("carrier_id", String),
    Column("vehicle_id", String),
    Column("vehicle_type", String),
    Column("vehicle_capacity_kg", Numeric),
    Column("unit_weight_kg", Numeric),
    Column("pickup_date", Date),
    Column("actual_delivery_date", Date),
    Column("shipped_quantity", BigInteger),
    Column("delivered_quantity", BigInteger),
    Column("damaged_quantity", BigInteger),
    Column("freight_cost", Numeric),
    Column("transit_time_hours", Numeric),
    Column("turnaround_time_hours", Numeric),
    Column("delivery_delay_days", BigInteger),
    schema="analytics",
)


def _period(date_column: ColumnElement, filters: AnalyticsFilters) -> ColumnElement:
    if filters.start_date is None:
        return true()
    return and_(date_column >= filters.start_date, date_column <= filters.end_date)


def _unscoped(date_column: ColumnElement, filters: AnalyticsFilters) -> ColumnElement:
    if filters.start_date is None:
        return literal(0)
    return func.count().filter(date_column.is_(None))


def _count(condition: ColumnElement) -> ColumnElement:
    return func.count().filter(condition)


def _sum(column: ColumnElement, condition: ColumnElement) -> ColumnElement:
    return func.sum(column).filter(condition)


def _avg(column: ColumnElement, condition: ColumnElement) -> ColumnElement:
    return func.avg(column).filter(condition)


def _ratio(numerator: ColumnElement, denominator: ColumnElement, *, percent: bool = True) -> ColumnElement:
    value = cast(numerator, Numeric) / func.nullif(cast(denominator, Numeric), 0)
    return value * 100 if percent else value


def _common_filters(statement: Select, view: Table, filters: AnalyticsFilters) -> Select:
    if filters.customer_ids:
        statement = statement.where(view.c.customer_id.in_(filters.customer_ids))
    if filters.product_categories:
        statement = statement.where(view.c.product_category.in_(filters.product_categories))
    return statement


def service_kpis_statement(filters: AnalyticsFilters) -> Select:
    date_column = delivery_view.c.promised_delivery_date
    period = _period(date_column, filters)
    on_time_eligible = and_(period, delivery_view.c.line_on_time.is_not(None))
    in_full_eligible = and_(period, delivery_view.c.line_in_full.is_not(None))
    otif_eligible = and_(period, delivery_view.c.line_otif.is_not(None))
    scoped = _count(period)
    on_time_count = _count(and_(on_time_eligible, delivery_view.c.line_on_time.is_(True)))
    in_full_count = _count(and_(in_full_eligible, delivery_view.c.line_in_full.is_(True)))
    otif_count = _count(and_(otif_eligible, delivery_view.c.line_otif.is_(True)))
    on_time_denominator = _count(on_time_eligible)
    in_full_denominator = _count(in_full_eligible)
    otif_denominator = _count(otif_eligible)
    statement = select(
        on_time_count.label("on_time_numerator"),
        on_time_denominator.label("on_time_denominator"),
        _ratio(on_time_count, on_time_denominator).label("on_time_value"),
        (scoped - on_time_denominator).label("on_time_excluded"),
        in_full_count.label("in_full_numerator"),
        in_full_denominator.label("in_full_denominator"),
        _ratio(in_full_count, in_full_denominator).label("in_full_value"),
        (scoped - in_full_denominator).label("in_full_excluded"),
        otif_count.label("otif_numerator"),
        otif_denominator.label("otif_denominator"),
        _ratio(otif_count, otif_denominator).label("otif_value"),
        (scoped - otif_denominator).label("otif_excluded"),
        _unscoped(date_column, filters).label("date_unscoped"),
    ).select_from(delivery_view)
    statement = _common_filters(statement, delivery_view, filters)
    if filters.carrier_ids:
        statement = statement.where(
            exists(
                select(literal(1)).select_from(tables.shipments).where(
                    and_(
                        tables.shipments.c.order_line_id == delivery_view.c.order_line_id,
                        tables.shipments.c.carrier_id.in_(filters.carrier_ids),
                    )
                )
            )
        )
    return statement


def manufacturing_kpis_statement(filters: AnalyticsFilters) -> Select:
    actual_date = production_view.c.actual_completion_date
    actual_period = _period(actual_date, filters)
    planned_date = production_view.c.planned_completion_date
    planned_period = _period(planned_date, filters)

    attainment_eligible = and_(actual_period, production_view.c.planned_production_qty > 0)
    attainment_rows = _count(attainment_eligible)
    attainment_actual = _sum(production_view.c.actual_production_qty, attainment_eligible)
    attainment_planned = _sum(production_view.c.planned_production_qty, attainment_eligible)

    yield_eligible = and_(actual_period, production_view.c.actual_production_qty > 0)
    yield_rows = _count(yield_eligible)
    good_quantity = _sum(
        production_view.c.actual_production_qty - production_view.c.defective_quantity,
        yield_eligible,
    )
    defect_quantity = _sum(production_view.c.defective_quantity, yield_eligible)
    actual_quantity = _sum(production_view.c.actual_production_qty, yield_eligible)

    downtime_eligible = and_(actual_period, production_view.c.downtime_minutes.is_not(None))
    downtime_rows = _count(downtime_eligible)
    downtime_total = _sum(production_view.c.downtime_minutes, downtime_eligible)

    schedule_eligible = and_(
        planned_period,
        production_view.c.planned_completion_date.is_not(None),
        production_view.c.actual_completion_date.is_not(None),
    )
    schedule_rows = _count(schedule_eligible)
    schedule_pass = _count(
        and_(
            schedule_eligible,
            production_view.c.actual_completion_date
            <= production_view.c.planned_completion_date,
        )
    )
    actual_scoped = _count(actual_period)
    planned_scoped = _count(planned_period)
    statement = select(
        attainment_actual.label("attainment_numerator"),
        attainment_planned.label("attainment_denominator"),
        _ratio(attainment_actual, attainment_planned).label("attainment_value"),
        attainment_rows.label("attainment_eligible"),
        (actual_scoped - attainment_rows).label("attainment_excluded"),
        schedule_pass.label("schedule_numerator"),
        schedule_rows.label("schedule_denominator"),
        _ratio(schedule_pass, schedule_rows).label("schedule_value"),
        (planned_scoped - schedule_rows).label("schedule_excluded"),
        good_quantity.label("yield_numerator"),
        actual_quantity.label("yield_denominator"),
        _ratio(good_quantity, actual_quantity).label("yield_value"),
        defect_quantity.label("defect_numerator"),
        actual_quantity.label("defect_denominator"),
        _ratio(defect_quantity, actual_quantity).label("defect_value"),
        yield_rows.label("yield_eligible"),
        (actual_scoped - yield_rows).label("yield_excluded"),
        downtime_total.label("downtime_total"),
        downtime_rows.label("downtime_eligible"),
        _avg(production_view.c.downtime_minutes, downtime_eligible).label("downtime_average"),
        (actual_scoped - downtime_rows).label("downtime_excluded"),
        _unscoped(actual_date, filters).label("actual_date_unscoped"),
        _unscoped(planned_date, filters).label("planned_date_unscoped"),
    ).select_from(production_view)
    statement = _common_filters(statement, production_view, filters)
    if filters.plant_ids:
        statement = statement.where(production_view.c.plant_id.in_(filters.plant_ids))
    return statement


def inventory_kpis_statement(filters: AnalyticsFilters) -> Select:
    date_column = inventory_view.c.order_date_proxy
    period = _period(date_column, filters)
    scoped = _count(period)
    stockout_eligible = and_(period, inventory_view.c.stockout_flag.is_not(None))
    stockout_rows = _count(stockout_eligible)
    stockout_count = _count(and_(stockout_eligible, inventory_view.c.stockout_flag.is_(True)))
    reorder_eligible = and_(
        period,
        inventory_view.c.closing_stock.is_not(None),
        inventory_view.c.reorder_level.is_not(None),
    )
    reorder_rows = _count(reorder_eligible)
    reorder_count = _count(
        and_(reorder_eligible, inventory_view.c.closing_stock < inventory_view.c.reorder_level)
    )
    statement = select(
        stockout_count.label("stockout_numerator"),
        stockout_rows.label("stockout_denominator"),
        _ratio(stockout_count, stockout_rows).label("stockout_value"),
        (scoped - stockout_rows).label("stockout_excluded"),
        reorder_count.label("reorder_count"),
        reorder_rows.label("reorder_denominator"),
        _ratio(reorder_count, reorder_rows).label("reorder_value"),
        (scoped - reorder_rows).label("reorder_excluded"),
        _unscoped(date_column, filters).label("date_unscoped"),
    ).select_from(inventory_view)
    statement = _common_filters(statement, inventory_view, filters)
    if filters.warehouse_ids:
        statement = statement.where(inventory_view.c.warehouse_id.in_(filters.warehouse_ids))
    return statement


def delivery_operations_statement(filters: AnalyticsFilters) -> Select:
    date_column = freight_view.c.actual_delivery_date
    period = _period(date_column, filters)
    scoped = _count(period)
    transit_eligible = and_(period, freight_view.c.transit_time_hours.is_not(None))
    turnaround_eligible = and_(period, freight_view.c.turnaround_time_hours.is_not(None))
    delay_eligible = and_(period, freight_view.c.delivery_delay_days.is_not(None))
    damage_eligible = and_(
        period,
        freight_view.c.shipped_quantity > 0,
        freight_view.c.damaged_quantity.is_not(None),
    )
    damage_rows = _count(damage_eligible)
    damage_quantity = _sum(freight_view.c.damaged_quantity, damage_eligible)
    shipped_quantity = _sum(freight_view.c.shipped_quantity, damage_eligible)
    transit_total = _sum(freight_view.c.transit_time_hours, transit_eligible)
    turnaround_total = _sum(freight_view.c.turnaround_time_hours, turnaround_eligible)
    delay_total = _sum(freight_view.c.delivery_delay_days, delay_eligible)
    statement = select(
        _avg(freight_view.c.transit_time_hours, transit_eligible).label("transit_value"),
        transit_total.label("transit_total"),
        _count(transit_eligible).label("transit_eligible"),
        (scoped - _count(transit_eligible)).label("transit_excluded"),
        _avg(freight_view.c.turnaround_time_hours, turnaround_eligible).label("turnaround_value"),
        turnaround_total.label("turnaround_total"),
        _count(turnaround_eligible).label("turnaround_eligible"),
        (scoped - _count(turnaround_eligible)).label("turnaround_excluded"),
        _avg(freight_view.c.delivery_delay_days, delay_eligible).label("delay_value"),
        delay_total.label("delay_total"),
        _count(delay_eligible).label("delay_eligible"),
        (scoped - _count(delay_eligible)).label("delay_excluded"),
        damage_quantity.label("damage_numerator"),
        shipped_quantity.label("damage_denominator"),
        _ratio(damage_quantity, shipped_quantity).label("damage_value"),
        damage_rows.label("damage_eligible"),
        (scoped - damage_rows).label("damage_excluded"),
        _unscoped(date_column, filters).label("date_unscoped"),
    ).select_from(freight_view)
    return _freight_filters(statement, filters)


def freight_kpis_statement(filters: AnalyticsFilters) -> Select:
    date_column = freight_view.c.pickup_date
    period = _period(date_column, filters)
    scoped = _count(period)
    cost_eligible = and_(period, freight_view.c.freight_cost.is_not(None))
    cost_rows = _count(cost_eligible)
    cost_total = _sum(freight_view.c.freight_cost, cost_eligible)
    weight = freight_view.c.shipped_quantity * freight_view.c.unit_weight_kg
    cost_weight_eligible = and_(
        period,
        freight_view.c.freight_cost.is_not(None),
        freight_view.c.shipped_quantity > 0,
        freight_view.c.unit_weight_kg.is_not(None),
        freight_view.c.unit_weight_kg > 0,
    )
    cost_weight_rows = _count(cost_weight_eligible)
    cost_weight_numerator = _sum(freight_view.c.freight_cost, cost_weight_eligible)
    cost_weight_denominator = _sum(weight, cost_weight_eligible)
    utilization_eligible = and_(
        period,
        freight_view.c.vehicle_capacity_kg.is_not(None),
        freight_view.c.vehicle_capacity_kg > 0,
        freight_view.c.unit_weight_kg.is_not(None),
        freight_view.c.shipped_quantity.is_not(None),
    )
    utilization_rows = _count(utilization_eligible)
    utilization_weight = _sum(weight, utilization_eligible)
    utilization_capacity = _sum(freight_view.c.vehicle_capacity_kg, utilization_eligible)
    statement = select(
        cost_total.label("freight_total"),
        cost_rows.label("freight_eligible"),
        (scoped - cost_rows).label("freight_excluded"),
        _avg(freight_view.c.freight_cost, cost_eligible).label("freight_average"),
        cost_weight_numerator.label("cost_per_kg_numerator"),
        cost_weight_denominator.label("cost_per_kg_denominator"),
        _ratio(cost_weight_numerator, cost_weight_denominator, percent=False).label("cost_per_kg_value"),
        cost_weight_rows.label("cost_per_kg_eligible"),
        (scoped - cost_weight_rows).label("cost_per_kg_excluded"),
        utilization_weight.label("utilization_numerator"),
        utilization_capacity.label("utilization_denominator"),
        _ratio(utilization_weight, utilization_capacity).label("utilization_value"),
        utilization_rows.label("utilization_eligible"),
        (scoped - utilization_rows).label("utilization_excluded"),
        _unscoped(date_column, filters).label("date_unscoped"),
    ).select_from(freight_view)
    return _freight_filters(statement, filters)


def _freight_filters(statement: Select, filters: AnalyticsFilters) -> Select:
    statement = _common_filters(statement, freight_view, filters)
    if filters.carrier_ids:
        statement = statement.where(freight_view.c.carrier_id.in_(filters.carrier_ids))
    return statement


@dataclass(frozen=True)
class BreakdownSpec:
    view: Table
    date_column: ColumnElement
    eligible: Callable[[ColumnElement], ColumnElement]
    numerator: Callable[[ColumnElement], ColumnElement]
    denominator: Callable[[ColumnElement], ColumnElement] | None
    calculation: str
    dimensions: frozenset[BreakdownDimension]


SERVICE_DIMENSIONS = frozenset(
    {
        BreakdownDimension.CUSTOMER,
        BreakdownDimension.PRODUCT,
        BreakdownDimension.PRODUCT_CATEGORY,
        BreakdownDimension.SUPPLIER,
        BreakdownDimension.WEEK,
        BreakdownDimension.MONTH,
    }
)
PRODUCTION_DIMENSIONS = SERVICE_DIMENSIONS | {BreakdownDimension.PLANT}
INVENTORY_DIMENSIONS = SERVICE_DIMENSIONS | {BreakdownDimension.WAREHOUSE}
FREIGHT_DIMENSIONS = SERVICE_DIMENSIONS | {
    BreakdownDimension.CARRIER,
    BreakdownDimension.VEHICLE_TYPE,
}


def _flag_spec(column: ColumnElement) -> tuple[Callable, Callable, Callable]:
    return (
        lambda period: and_(period, column.is_not(None)),
        lambda eligible: _count(and_(eligible, column.is_(True))),
        lambda eligible: _count(eligible),
    )


_otif_eligible, _otif_numerator, _otif_denominator = _flag_spec(delivery_view.c.line_otif)
_on_time_eligible, _on_time_numerator, _on_time_denominator = _flag_spec(delivery_view.c.line_on_time)
_in_full_eligible, _in_full_numerator, _in_full_denominator = _flag_spec(delivery_view.c.line_in_full)


BREAKDOWN_SPECS: dict[str, BreakdownSpec] = {
    "otif_pct": BreakdownSpec(delivery_view, delivery_view.c.promised_delivery_date, _otif_eligible, _otif_numerator, _otif_denominator, "percent", SERVICE_DIMENSIONS),
    "on_time_delivery_pct": BreakdownSpec(delivery_view, delivery_view.c.promised_delivery_date, _on_time_eligible, _on_time_numerator, _on_time_denominator, "percent", SERVICE_DIMENSIONS),
    "in_full_pct": BreakdownSpec(delivery_view, delivery_view.c.promised_delivery_date, _in_full_eligible, _in_full_numerator, _in_full_denominator, "percent", SERVICE_DIMENSIONS),
    "production_attainment_pct": BreakdownSpec(
        production_view,
        production_view.c.actual_completion_date,
        lambda period: and_(period, production_view.c.planned_production_qty > 0),
        lambda eligible: _sum(production_view.c.actual_production_qty, eligible),
        lambda eligible: _sum(production_view.c.planned_production_qty, eligible),
        "percent",
        PRODUCTION_DIMENSIONS,
    ),
    "schedule_adherence_pct": BreakdownSpec(production_view, production_view.c.planned_completion_date, lambda period: and_(period, production_view.c.planned_completion_date.is_not(None), production_view.c.actual_completion_date.is_not(None)), lambda eligible: _count(and_(eligible, production_view.c.actual_completion_date <= production_view.c.planned_completion_date)), lambda eligible: _count(eligible), "percent", PRODUCTION_DIMENSIONS),
    "defect_rate_pct": BreakdownSpec(production_view, production_view.c.actual_completion_date, lambda period: and_(period, production_view.c.actual_production_qty > 0), lambda eligible: _sum(production_view.c.defective_quantity, eligible), lambda eligible: _sum(production_view.c.actual_production_qty, eligible), "percent", PRODUCTION_DIMENSIONS),
    "good_yield_pct": BreakdownSpec(production_view, production_view.c.actual_completion_date, lambda period: and_(period, production_view.c.actual_production_qty > 0), lambda eligible: _sum(production_view.c.actual_production_qty - production_view.c.defective_quantity, eligible), lambda eligible: _sum(production_view.c.actual_production_qty, eligible), "percent", PRODUCTION_DIMENSIONS),
    "downtime_total": BreakdownSpec(production_view, production_view.c.actual_completion_date, lambda period: and_(period, production_view.c.downtime_minutes.is_not(None)), lambda eligible: _sum(production_view.c.downtime_minutes, eligible), None, "total", PRODUCTION_DIMENSIONS),
    "downtime_average": BreakdownSpec(production_view, production_view.c.actual_completion_date, lambda period: and_(period, production_view.c.downtime_minutes.is_not(None)), lambda eligible: _sum(production_view.c.downtime_minutes, eligible), lambda eligible: _count(eligible), "average", PRODUCTION_DIMENSIONS),
    "stockout_rate_pct": BreakdownSpec(inventory_view, inventory_view.c.order_date_proxy, lambda period: and_(period, inventory_view.c.stockout_flag.is_not(None)), lambda eligible: _count(and_(eligible, inventory_view.c.stockout_flag.is_(True))), lambda eligible: _count(eligible), "percent", INVENTORY_DIMENSIONS),
    "reorder_breach_count": BreakdownSpec(inventory_view, inventory_view.c.order_date_proxy, lambda period: and_(period, inventory_view.c.closing_stock.is_not(None), inventory_view.c.reorder_level.is_not(None)), lambda eligible: _count(and_(eligible, inventory_view.c.closing_stock < inventory_view.c.reorder_level)), lambda eligible: _count(eligible), "count", INVENTORY_DIMENSIONS),
    "reorder_breach_pct": BreakdownSpec(inventory_view, inventory_view.c.order_date_proxy, lambda period: and_(period, inventory_view.c.closing_stock.is_not(None), inventory_view.c.reorder_level.is_not(None)), lambda eligible: _count(and_(eligible, inventory_view.c.closing_stock < inventory_view.c.reorder_level)), lambda eligible: _count(eligible), "percent", INVENTORY_DIMENSIONS),
    "average_transit_time": BreakdownSpec(freight_view, freight_view.c.actual_delivery_date, lambda period: and_(period, freight_view.c.transit_time_hours.is_not(None)), lambda eligible: _sum(freight_view.c.transit_time_hours, eligible), lambda eligible: _count(eligible), "average", FREIGHT_DIMENSIONS),
    "average_turnaround_time": BreakdownSpec(freight_view, freight_view.c.actual_delivery_date, lambda period: and_(period, freight_view.c.turnaround_time_hours.is_not(None)), lambda eligible: _sum(freight_view.c.turnaround_time_hours, eligible), lambda eligible: _count(eligible), "average", FREIGHT_DIMENSIONS),
    "average_delivery_delay": BreakdownSpec(freight_view, freight_view.c.actual_delivery_date, lambda period: and_(period, freight_view.c.delivery_delay_days.is_not(None)), lambda eligible: _sum(freight_view.c.delivery_delay_days, eligible), lambda eligible: _count(eligible), "average", FREIGHT_DIMENSIONS),
    "damage_pct": BreakdownSpec(freight_view, freight_view.c.actual_delivery_date, lambda period: and_(period, freight_view.c.shipped_quantity > 0, freight_view.c.damaged_quantity.is_not(None)), lambda eligible: _sum(freight_view.c.damaged_quantity, eligible), lambda eligible: _sum(freight_view.c.shipped_quantity, eligible), "percent", FREIGHT_DIMENSIONS),
    "total_freight_cost": BreakdownSpec(freight_view, freight_view.c.pickup_date, lambda period: and_(period, freight_view.c.freight_cost.is_not(None)), lambda eligible: _sum(freight_view.c.freight_cost, eligible), None, "total", FREIGHT_DIMENSIONS),
    "average_freight_cost": BreakdownSpec(freight_view, freight_view.c.pickup_date, lambda period: and_(period, freight_view.c.freight_cost.is_not(None)), lambda eligible: _sum(freight_view.c.freight_cost, eligible), lambda eligible: _count(eligible), "average", FREIGHT_DIMENSIONS),
    "freight_cost_per_kg": BreakdownSpec(freight_view, freight_view.c.pickup_date, lambda period: and_(period, freight_view.c.freight_cost.is_not(None), freight_view.c.shipped_quantity > 0, freight_view.c.unit_weight_kg.is_not(None), freight_view.c.unit_weight_kg > 0), lambda eligible: _sum(freight_view.c.freight_cost, eligible), lambda eligible: _sum(freight_view.c.shipped_quantity * freight_view.c.unit_weight_kg, eligible), "ratio", FREIGHT_DIMENSIONS),
    "vehicle_utilization_pct": BreakdownSpec(freight_view, freight_view.c.pickup_date, lambda period: and_(period, freight_view.c.vehicle_capacity_kg.is_not(None), freight_view.c.vehicle_capacity_kg > 0, freight_view.c.unit_weight_kg.is_not(None), freight_view.c.shipped_quantity.is_not(None)), lambda eligible: _sum(freight_view.c.shipped_quantity * freight_view.c.unit_weight_kg, eligible), lambda eligible: _sum(freight_view.c.vehicle_capacity_kg, eligible), "percent", FREIGHT_DIMENSIONS),
}


def breakdown_statement(
    kpi_key: str,
    dimension: BreakdownDimension,
    filters: AnalyticsFilters,
) -> Select:
    try:
        spec = BREAKDOWN_SPECS[kpi_key]
    except KeyError as exc:
        raise KPIContractError(f"breakdown is not implemented for KPI {kpi_key!r}") from exc
    if dimension not in spec.dimensions:
        raise KPIContractError(f"{dimension.value} breakdown is unsupported for {kpi_key}")
    group = _dimension_expression(spec.view, spec.date_column, dimension)
    period = _period(spec.date_column, filters)
    eligible_condition = spec.eligible(period)
    numerator = spec.numerator(eligible_condition)
    denominator = (
        spec.denominator(eligible_condition)
        if spec.denominator is not None
        else cast(literal(None), Numeric)
    )
    if spec.calculation in {"total", "count"}:
        value = numerator
    else:
        value = _ratio(
            numerator,
            denominator,
            percent=spec.calculation == "percent",
        )
    scoped = _count(period)
    eligible_rows = _count(eligible_condition)
    statement = (
        select(
            group.label("dimension_value"),
            numerator.label("numerator"),
            denominator.label("denominator"),
            value.label("value"),
            eligible_rows.label("eligible_rows"),
            (scoped - eligible_rows).label("excluded_rows"),
        )
        .select_from(spec.view)
        .group_by(group)
        .order_by(group)
        .where(period)
    )
    if dimension in {BreakdownDimension.WEEK, BreakdownDimension.MONTH}:
        statement = statement.where(spec.date_column.is_not(None))
    statement = _apply_view_filters(statement, spec.view, filters)
    return statement


def _dimension_expression(view: Table, date_column: ColumnElement, dimension: BreakdownDimension) -> ColumnElement:
    names = {
        BreakdownDimension.PLANT: "plant_id",
        BreakdownDimension.WAREHOUSE: "warehouse_id",
        BreakdownDimension.CUSTOMER: "customer_id",
        BreakdownDimension.PRODUCT: "product_id",
        BreakdownDimension.PRODUCT_CATEGORY: "product_category",
        BreakdownDimension.SUPPLIER: "supplier_id",
        BreakdownDimension.CARRIER: "carrier_id",
        BreakdownDimension.VEHICLE_TYPE: "vehicle_type",
    }
    if dimension in names:
        return view.c[names[dimension]]
    if dimension is BreakdownDimension.WEEK:
        return cast(func.date_trunc("week", date_column), Date)
    if dimension is BreakdownDimension.MONTH:
        return cast(func.date_trunc("month", date_column), Date)
    raise KPIContractError(f"unsupported breakdown dimension {dimension.value}")


def _apply_view_filters(statement: Select, view: Table, filters: AnalyticsFilters) -> Select:
    statement = _common_filters(statement, view, filters)
    if view is production_view and filters.plant_ids:
        statement = statement.where(view.c.plant_id.in_(filters.plant_ids))
    if view is inventory_view and filters.warehouse_ids:
        statement = statement.where(view.c.warehouse_id.in_(filters.warehouse_ids))
    if view is freight_view and filters.carrier_ids:
        statement = statement.where(view.c.carrier_id.in_(filters.carrier_ids))
    if view is delivery_view and filters.carrier_ids:
        statement = statement.where(
            exists(select(literal(1)).select_from(tables.shipments).where(and_(tables.shipments.c.order_line_id == view.c.order_line_id, tables.shipments.c.carrier_id.in_(filters.carrier_ids))))
        )
    return statement
