"""Canonical M6 labels, units, date bases and percentage classification."""

from typing import Mapping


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
