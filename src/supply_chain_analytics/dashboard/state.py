"""Per-session dashboard filter state and domain-safe M6 filters."""

from __future__ import annotations

from datetime import date
from typing import Any

from supply_chain_analytics.kpi import AnalyticsFilters


SHARED_FILTER_KEYS = ("start_date", "end_date", "customer_ids", "product_categories")
DOMAIN_FILTER_KEYS = {
    "Manufacturing": ("plant_ids",),
    "Inventory": ("warehouse_ids",),
    "Delivery & Freight": ("carrier_ids",),
}
BUSINESS_PAGES = frozenset(
    {"Executive Overview", "Manufacturing", "Inventory", "Delivery & Freight", "Customer & Product"}
)


def empty_filter_context() -> dict[str, Any]:
    return {
        "start_date": None,
        "end_date": None,
        "customer_ids": (),
        "product_categories": (),
        "plant_ids": (),
        "warehouse_ids": (),
        "carrier_ids": (),
    }


def filters_for_page(page_title: str, context: dict[str, Any]) -> AnalyticsFilters:
    """Build only the M6 filters supported by the selected page's domain."""
    if page_title not in BUSINESS_PAGES:
        return AnalyticsFilters()

    values: dict[str, Any] = {
        "start_date": context.get("start_date"),
        "end_date": context.get("end_date"),
        "customer_ids": tuple(context.get("customer_ids", ())),
        "product_categories": tuple(context.get("product_categories", ())),
    }
    for key in DOMAIN_FILTER_KEYS.get(page_title, ()):
        values[key] = tuple(context.get(key, ()))
    return AnalyticsFilters(**values)


def normalize_date_range(value: Any) -> tuple[date | None, date | None]:
    if isinstance(value, (tuple, list)) and len(value) == 2:
        start, end = value
        if isinstance(start, date) and isinstance(end, date):
            return start, end
    return None, None
