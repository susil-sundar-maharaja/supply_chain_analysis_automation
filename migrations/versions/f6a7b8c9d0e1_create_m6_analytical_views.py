"""Create the four row-safe M6 analytical views.

Revision ID: f6a7b8c9d0e1
Revises: c8f2a1d4e6b7
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "f6a7b8c9d0e1"
down_revision = "c8f2a1d4e6b7"
branch_labels = None
depends_on = None


PRODUCTION_VIEW = sa.text(
    """
    CREATE VIEW analytics.vw_production_performance AS
    SELECT
        pr.production_order_id,
        pr.order_line_id,
        pr.plant_id,
        ol.order_id,
        o.customer_id,
        ol.product_id,
        p.product_category,
        ol.supplier_id,
        pr.planned_production_qty,
        pr.actual_production_qty,
        pr.planned_start_date,
        pr.actual_start_date,
        pr.planned_completion_date,
        pr.actual_completion_date,
        pr.defective_quantity,
        pr.downtime_minutes,
        pr.ingestion_run_id
    FROM analytics.production_records AS pr
    JOIN analytics.order_lines AS ol
      ON ol.order_line_id = pr.order_line_id
    JOIN analytics.orders AS o
      ON o.order_id = ol.order_id
    JOIN analytics.products AS p
      ON p.product_id = ol.product_id
    """
)


INVENTORY_VIEW = sa.text(
    """
    CREATE VIEW analytics.vw_inventory_health AS
    SELECT
        i.inventory_record_id,
        i.order_line_id,
        i.warehouse_id,
        ol.order_id,
        o.customer_id,
        ol.product_id,
        p.product_category,
        ol.supplier_id,
        o.order_date AS order_date_proxy,
        i.opening_stock,
        i.received_quantity,
        i.available_stock,
        i.dispatched_quantity,
        i.closing_stock,
        i.reorder_level,
        i.stockout_flag,
        i.ingestion_run_id
    FROM analytics.inventory_fulfillment AS i
    JOIN analytics.order_lines AS ol
      ON ol.order_line_id = i.order_line_id
    JOIN analytics.orders AS o
      ON o.order_id = ol.order_id
    JOIN analytics.products AS p
      ON p.product_id = ol.product_id
    """
)


DELIVERY_VIEW = sa.text(
    """
    CREATE VIEW analytics.vw_delivery_performance AS
    WITH shipment_rollup AS (
        SELECT
            ol.order_line_id,
            ol.order_id,
            o.customer_id,
            ol.product_id,
            p.product_category,
            ol.supplier_id,
            ol.ordered_quantity,
            ol.ingestion_run_id,
            COUNT(s.shipment_id) AS shipment_count,
            COUNT(s.delivered_quantity) AS delivered_quantity_count,
            COALESCE(SUM(s.delivered_quantity), 0) AS delivered_quantity_total,
            COUNT(s.promised_delivery_date) AS promised_date_count,
            COUNT(DISTINCT s.promised_delivery_date) AS promised_date_distinct_count,
            MIN(s.promised_delivery_date) AS promised_date_candidate,
            COUNT(s.actual_delivery_date) AS actual_date_count,
            MAX(s.actual_delivery_date) AS final_actual_delivery_date
        FROM analytics.order_lines AS ol
        JOIN analytics.orders AS o
          ON o.order_id = ol.order_id
        JOIN analytics.products AS p
          ON p.product_id = ol.product_id
        LEFT JOIN analytics.shipments AS s
          ON s.order_line_id = ol.order_line_id
        GROUP BY
            ol.order_line_id,
            ol.order_id,
            o.customer_id,
            ol.product_id,
            p.product_category,
            ol.supplier_id,
            ol.ordered_quantity,
            ol.ingestion_run_id
    )
    SELECT
        order_line_id,
        order_id,
        customer_id,
        product_id,
        product_category,
        supplier_id,
        ordered_quantity,
        shipment_count,
        delivered_quantity_total,
        CASE
            WHEN shipment_count > 0
             AND promised_date_count = shipment_count
             AND promised_date_distinct_count = 1
            THEN promised_date_candidate
        END AS promised_delivery_date,
        final_actual_delivery_date,
        CASE
            WHEN shipment_count > 0
             AND delivered_quantity_count = shipment_count
            THEN delivered_quantity_total >= ordered_quantity
        END AS line_in_full,
        CASE
            WHEN shipment_count > 0
             AND promised_date_count = shipment_count
             AND promised_date_distinct_count = 1
             AND actual_date_count = shipment_count
            THEN final_actual_delivery_date <= promised_date_candidate
        END AS line_on_time,
        CASE
            WHEN shipment_count > 0
             AND delivered_quantity_count = shipment_count
             AND promised_date_count = shipment_count
             AND promised_date_distinct_count = 1
             AND actual_date_count = shipment_count
            THEN
                final_actual_delivery_date <= promised_date_candidate
                AND delivered_quantity_total >= ordered_quantity
        END AS line_otif,
        ingestion_run_id
    FROM shipment_rollup
    """
)


FREIGHT_VIEW = sa.text(
    """
    CREATE VIEW analytics.vw_freight_cost_analysis AS
    SELECT
        s.shipment_id,
        s.order_line_id,
        ol.order_id,
        o.customer_id,
        ol.product_id,
        p.product_category,
        ol.supplier_id,
        s.carrier_id,
        s.vehicle_id,
        v.vehicle_type,
        v.vehicle_capacity_kg,
        ol.unit_weight_kg,
        s.pickup_date,
        s.actual_delivery_date,
        s.shipped_quantity,
        s.delivered_quantity,
        s.damaged_quantity,
        s.freight_cost,
        s.transit_time_hours,
        s.turnaround_time_hours,
        s.delivery_delay_days,
        s.ingestion_run_id
    FROM analytics.shipments AS s
    JOIN analytics.order_lines AS ol
      ON ol.order_line_id = s.order_line_id
    JOIN analytics.orders AS o
      ON o.order_id = ol.order_id
    JOIN analytics.products AS p
      ON p.product_id = ol.product_id
    JOIN analytics.vehicles AS v
      ON v.vehicle_id = s.vehicle_id
    """
)


def upgrade() -> None:
    op.execute(PRODUCTION_VIEW)
    op.execute(INVENTORY_VIEW)
    op.execute(DELIVERY_VIEW)
    op.execute(FREIGHT_VIEW)


def downgrade() -> None:
    op.execute(sa.text("DROP VIEW analytics.vw_freight_cost_analysis"))
    op.execute(sa.text("DROP VIEW analytics.vw_delivery_performance"))
    op.execute(sa.text("DROP VIEW analytics.vw_inventory_health"))
    op.execute(sa.text("DROP VIEW analytics.vw_production_performance"))
