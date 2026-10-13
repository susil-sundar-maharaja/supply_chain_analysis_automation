from __future__ import annotations

from datetime import date

import pytest

from supply_chain_analytics.kpi import AnalyticsFilters, KPIContractError, KPIService


def test_filters_are_immutable_normalized_and_deduplicated() -> None:
    filters = AnalyticsFilters(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        plant_ids=("P1", "P1", "P2"),
    )
    assert filters.plant_ids == ("P1", "P2")
    with pytest.raises(AttributeError):
        filters.plant_ids = ()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start_date": date(2026, 1, 1)},
        {"end_date": date(2026, 1, 1)},
        {"start_date": date(2026, 2, 1), "end_date": date(2026, 1, 1)},
        {"carrier_ids": ("",)},
    ],
)
def test_invalid_filter_contracts_are_rejected(kwargs) -> None:
    with pytest.raises(KPIContractError):
        AnalyticsFilters(**kwargs)


def test_raw_grouping_values_are_rejected_before_database_access() -> None:
    service = KPIService(object())
    with pytest.raises(KPIContractError, match="interval must be"):
        service.get_otif_trend(AnalyticsFilters(), "quarter")  # type: ignore[arg-type]
    with pytest.raises(KPIContractError, match="dimension must be"):
        service.get_kpi_breakdown("otif_pct", "customer")  # type: ignore[arg-type]
