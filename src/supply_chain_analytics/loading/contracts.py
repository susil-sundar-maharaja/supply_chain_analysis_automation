"""Shared table, lineage and foreign-key specifications; no database I/O."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DatabaseTableSpec:
    name: str
    schema: str
    temp_name: str
    key: str
    columns: tuple[str, ...]
    business_columns: tuple[str, ...]
    master: bool = False

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}"


# Apply after dataclass creation; the legacy repository re-exports this class.
DatabaseTableSpec.__module__ = "supply_chain_analytics.loading.repository"


def _spec(name: str, key: str, columns: tuple[str, ...], *, master: bool = False) -> DatabaseTableSpec:
    lineage = ("first_seen_run_id", "last_seen_run_id") if master else ("ingestion_run_id",)
    return DatabaseTableSpec(
        name=name,
        schema="analytics",
        temp_name=f"m5_{name}",
        key=key,
        columns=columns + lineage,
        business_columns=tuple(column for column in columns if column != key),
        master=master,
    )


DATABASE_SPECS = (
    _spec("customers", "customer_id", ("customer_id", "customer_name", "customer_type"), master=True),
    _spec("products", "product_id", ("product_id", "product_name", "product_category", "default_unit_weight_kg"), master=True),
    _spec("suppliers", "supplier_id", ("supplier_id", "supplier_name", "supplier_city", "supplier_lead_time_days", "supplier_rating"), master=True),
    _spec("plants", "plant_id", ("plant_id", "plant_city"), master=True),
    _spec("warehouses", "warehouse_id", ("warehouse_id", "warehouse_city"), master=True),
    _spec("carriers", "carrier_id", ("carrier_id", "carrier_name"), master=True),
    _spec("vehicles", "vehicle_id", ("vehicle_id", "vehicle_type", "vehicle_capacity_kg"), master=True),
    _spec("orders", "order_id", ("order_id", "customer_id", "order_date", "order_status")),
    _spec("order_lines", "order_line_id", ("order_line_id", "order_id", "product_id", "supplier_id", "ordered_quantity", "unit_price", "order_value", "unit_weight_kg", "total_weight_kg")),
    _spec("production_records", "production_order_id", ("production_order_id", "order_line_id", "plant_id", "planned_production_qty", "actual_production_qty", "planned_start_date", "actual_start_date", "planned_completion_date", "actual_completion_date", "defective_quantity", "downtime_minutes")),
    _spec("inventory_fulfillment", "order_line_id", ("order_line_id", "warehouse_id", "opening_stock", "received_quantity", "available_stock", "dispatched_quantity", "closing_stock", "reorder_level", "stockout_flag")),
    _spec("shipments", "shipment_id", ("shipment_id", "order_line_id", "carrier_id", "vehicle_id", "origin", "destination", "distance_km", "pickup_date", "promised_delivery_date", "actual_delivery_date", "shipped_quantity", "delivered_quantity", "damaged_quantity", "shipment_status", "freight_cost", "freight_cost_per_kg", "pickup_timestamp", "delivered_timestamp", "transit_time_hours", "turnaround_time_hours", "on_time_flag", "in_full_flag", "otif_flag", "vehicle_utilization_pct", "delivery_delay_days", "damage_pct", "delay_reason")),
)

SPEC_BY_NAME = {spec.name: spec for spec in DATABASE_SPECS}

FK_REQUIREMENTS = (
    ("orders", "customer_id", "customers", "customer_id"),
    ("order_lines", "order_id", "orders", "order_id"),
    ("order_lines", "product_id", "products", "product_id"),
    ("order_lines", "supplier_id", "suppliers", "supplier_id"),
    ("production_records", "order_line_id", "order_lines", "order_line_id"),
    ("production_records", "plant_id", "plants", "plant_id"),
    ("inventory_fulfillment", "order_line_id", "order_lines", "order_line_id"),
    ("inventory_fulfillment", "warehouse_id", "warehouses", "warehouse_id"),
    ("shipments", "order_line_id", "order_lines", "order_line_id"),
    ("shipments", "carrier_id", "carriers", "carrier_id"),
    ("shipments", "vehicle_id", "vehicles", "vehicle_id"),
)
