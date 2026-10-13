from datetime import date

from supply_chain_analytics.dashboard.state import empty_filter_context, filters_for_page


def test_filter_context_is_reduced_to_supported_page_domain() -> None:
    context = empty_filter_context()
    context.update(
        {
            "start_date": date(2026, 1, 1),
            "end_date": date(2026, 1, 31),
            "customer_ids": ("C-1",),
            "product_categories": ("Tools",),
            "plant_ids": ("P-1",),
            "warehouse_ids": ("W-1",),
            "carrier_ids": ("CAR-1",),
        }
    )

    executive = filters_for_page("Executive Overview", context)
    assert executive.plant_ids == ()
    assert executive.warehouse_ids == ()
    assert executive.carrier_ids == ()
    assert executive.customer_ids == ("C-1",)
    assert executive.start_date == date(2026, 1, 1)

    manufacturing = filters_for_page("Manufacturing", context)
    assert manufacturing.plant_ids == ("P-1",)
    assert manufacturing.warehouse_ids == ()
    assert manufacturing.carrier_ids == ()

    inventory = filters_for_page("Inventory", context)
    assert inventory.warehouse_ids == ("W-1",)
    assert inventory.plant_ids == ()

    delivery = filters_for_page("Delivery & Freight", context)
    assert delivery.carrier_ids == ("CAR-1",)
    assert delivery.plant_ids == ()
    assert delivery.warehouse_ids == ()


def test_operational_pages_do_not_receive_business_kpi_filters() -> None:
    context = empty_filter_context()
    context["customer_ids"] = ("C-1",)
    assert filters_for_page("Data Quality", context).customer_ids == ()
    assert filters_for_page("Run History", context).customer_ids == ()
