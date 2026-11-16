"""Immutable public contracts for the M6 KPI layer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Iterable


class KPIContractError(ValueError):
    """Raised when a caller requests an unsupported analytical contract."""


class TrendInterval(StrEnum):
    WEEK = "week"
    MONTH = "month"


class BreakdownDimension(StrEnum):
    PLANT = "plant"
    WAREHOUSE = "warehouse"
    CUSTOMER = "customer"
    PRODUCT = "product"
    PRODUCT_CATEGORY = "product_category"
    SUPPLIER = "supplier"
    CARRIER = "carrier"
    VEHICLE_TYPE = "vehicle_type"
    WEEK = "week"
    MONTH = "month"


def _normalized(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(value) for value in values))


@dataclass(frozen=True, slots=True)
class AnalyticsFilters:
    """Validated, immutable filters accepted by the KPI service."""

    start_date: date | None = None
    end_date: date | None = None
    plant_ids: tuple[str, ...] = ()
    warehouse_ids: tuple[str, ...] = ()
    customer_ids: tuple[str, ...] = ()
    product_categories: tuple[str, ...] = ()
    carrier_ids: tuple[str, ...] = ()
    origin: str | None = None
    destination: str | None = None

    def __post_init__(self) -> None:
        if (self.start_date is None) != (self.end_date is None):
            raise KPIContractError("start_date and end_date must be supplied together")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise KPIContractError("start_date must be on or before end_date")
        for field_name in (
            "plant_ids",
            "warehouse_ids",
            "customer_ids",
            "product_categories",
            "carrier_ids",
        ):
            values = _normalized(getattr(self, field_name))
            if any(not value.strip() for value in values):
                raise KPIContractError(f"{field_name} cannot contain blank values")
            object.__setattr__(self, field_name, values)


Numeric = Decimal | int


@dataclass(frozen=True, slots=True)
class KPIResult:
    key: str
    label: str
    value: Decimal | None
    unit: str
    numerator: Numeric | None
    denominator: Numeric | None
    eligible_rows: int
    excluded_rows: int
    date_unscoped_rows: int
    period_start: date | None
    period_end: date | None
    date_basis: str
    comparison_value: Decimal | None = None
    absolute_change: Decimal | None = None
    percentage_change: Decimal | None = None


@dataclass(frozen=True, slots=True)
class KPIBundle:
    domain: str
    filters: AnalyticsFilters
    results: tuple[KPIResult, ...]


@dataclass(frozen=True, slots=True)
class KPIBreakdown:
    kpi_key: str
    dimension: BreakdownDimension
    dimension_value: str | date | None
    result: KPIResult


@dataclass(frozen=True, slots=True)
class KPITrendPoint:
    kpi_key: str
    interval: TrendInterval
    period_start: date
    value: Decimal | None
    numerator: Numeric | None
    denominator: Numeric | None
    eligible_rows: int
    excluded_rows: int

