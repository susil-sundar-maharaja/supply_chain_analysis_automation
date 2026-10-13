from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from supply_chain_analytics.dashboard import components

from supply_chain_analytics.dashboard.components import (
    format_comparison,
    format_kpi_value,
    format_number,
    format_timestamp,
    present_query_error,
)
from supply_chain_analytics.kpi import BreakdownDimension, KPIBreakdown, KPIResult, KPITrendPoint, TrendInterval


def result(*, value, unit, absolute=None, percentage=None):
    return KPIResult(
        key="test",
        label="Test",
        value=value,
        unit=unit,
        numerator=1,
        denominator=2,
        eligible_rows=2,
        excluded_rows=0,
        date_unscoped_rows=0,
        period_start=None,
        period_end=None,
        date_basis="test",
        absolute_change=absolute,
        percentage_change=percentage,
    )


def test_formatters_keep_none_neutral_currency_and_percentage_points() -> None:
    assert format_kpi_value(result(value=None, unit="percent")) == "No data"
    assert format_kpi_value(result(value=Decimal("12.345"), unit="percent")) == "12.35%"
    assert format_kpi_value(result(value=Decimal("4"), unit="currency")) == "4.00 currency"
    assert format_kpi_value(result(value=Decimal("2.5"), unit="currency/kg")) == "2.50 currency/kg"
    assert format_comparison(result(value=Decimal("12"), unit="percent", absolute=Decimal("1.5"))) == "1.50 percentage points"
    assert format_comparison(result(value=Decimal("12"), unit="hours", percentage=Decimal("5"))) == "5.00% change"
    assert format_number(None) == "—"


def test_error_message_does_not_echo_untrusted_exception_text() -> None:
    secret = "DATABASE_URL=postgresql://private:password@host/db"
    text = present_query_error(RuntimeError(secret))
    assert secret not in text
    assert "password" not in text


def test_count_distinguishes_no_load_real_zero_and_no_eligible_rows() -> None:
    count = replace(result(value=Decimal("0"), unit="count"), eligible_rows=2)
    assert format_kpi_value(count, has_successful_load=False) == "No data"
    assert format_kpi_value(count, has_successful_load=True) == "0"
    assert format_kpi_value(replace(count, eligible_rows=0), has_successful_load=True) == "No data"


def test_timestamp_labels_only_verified_utc_and_handles_missing() -> None:
    instant = datetime(2026, 10, 13, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert format_timestamp(instant) == "2026-10-13 12:00 UTC"
    assert format_timestamp(instant.astimezone(timezone.utc)) == "2026-10-13 12:00 UTC"
    assert format_timestamp(instant.replace(tzinfo=None)) == "2026-10-13 17:30 (timezone unspecified)"
    assert format_timestamp(None) == "Time unavailable"


def test_breakdown_hover_omits_null_fields_and_formats_units() -> None:
    freight = replace(result(value=Decimal("8196699.3"), unit="currency"),
                      label="Total Freight Cost", numerator=Decimal("8196699.3"), denominator=None)
    row = KPIBreakdown("total_freight_cost", BreakdownDimension.CARRIER, "CAR003", freight)
    text = components._breakdown_hover_text(row)
    assert "Carrier: CAR003" in text
    assert "Total Freight Cost: 8,196,699.30 currency" in text
    assert "Numerator: 8,196,699.3" in text
    assert "Denominator" not in text
    assert "null" not in text.lower()

    percent = replace(result(value=Decimal("70.456"), unit="percent"),
                      label="OTIF", numerator=245, denominator=325)
    text = components._breakdown_hover_text(KPIBreakdown("otif_pct", BreakdownDimension.CUSTOMER, "CUS001", percent))
    assert "OTIF: 70.46%" in text
    assert "Numerator: 245" in text
    assert "Denominator: 325" in text

    precise = replace(percent, numerator=Decimal("245.123456"))
    text = components._breakdown_hover_text(KPIBreakdown("otif_pct", BreakdownDimension.CUSTOMER, "CUS001", precise))
    assert "Numerator: 245.123456" in text

    absent = replace(percent, value=None, numerator=None, denominator=None)
    text = components._breakdown_hover_text(KPIBreakdown("otif_pct", BreakdownDimension.CUSTOMER, "CUS002", absent))
    assert "OTIF: No data" in text
    assert "Numerator" not in text and "Denominator" not in text


def test_rendered_breakdown_and_trend_use_preformatted_hover(monkeypatch) -> None:
    figures = []
    monkeypatch.setattr(components.st, "plotly_chart", lambda figure, **kwargs: figures.append(figure))
    monkeypatch.setattr(components.st, "dataframe", lambda *args, **kwargs: None)
    freight = replace(result(value=Decimal("8196699.3"), unit="currency"),
                      label="Total Freight Cost", numerator=Decimal("8196699.3"), denominator=None)
    row = KPIBreakdown("total_freight_cost", BreakdownDimension.CARRIER, "CAR003", freight)
    components.render_breakdown((row,), title="Freight", chart_alt="Freight chart")
    assert figures[0].data[0].hovertemplate == "%{customdata}<extra></extra>"
    assert "Denominator" not in figures[0].data[0].customdata[0]

    point = KPITrendPoint("otif_pct", TrendInterval.MONTH, date(2026, 10, 1),
                          Decimal("75.38"), 245, 325, 325, 0)
    components.render_trend_chart("OTIF trend", (point,))
    assert "75.38%" in figures[1].data[0].customdata[0]
    assert "Numerator: 245" in figures[1].data[0].customdata[0]
    assert "Denominator: 325" in figures[1].data[0].customdata[0]
    assert "null" not in figures[1].data[0].customdata[0].lower()
