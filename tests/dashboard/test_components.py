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


def _freight_point(year, month, value):
    return KPITrendPoint("total_freight_cost", TrendInterval.MONTH, date(year, month, 1),
                         None if value is None else Decimal(value), None, None, 1, 0)


def test_freight_spend_shows_four_newest_complete_months_with_changes() -> None:
    points = tuple(_freight_point(2026, m, v) for m, v in
                   ((3, "1000"), (4, "1200"), (5, "1200"), (6, "900"), (7, "1000.50"), (8, "1100")))
    rows = components.freight_spend_months(points, date(2026, 9, 15))
    assert [r.month for r in rows] == [date(2026, 5, 1), date(2026, 6, 1), date(2026, 7, 1), date(2026, 8, 1)]
    # first bar's change uses April (outside the 4-month window)
    assert (rows[0].change_amount, rows[0].change_pct, rows[0].direction) == (Decimal("0"), Decimal("0.00"), "No change")
    assert (rows[1].change_amount, rows[1].change_pct, rows[1].direction) == (Decimal("-300"), Decimal("-25.00"), "Decrease")
    assert (rows[2].change_amount, rows[2].change_pct, rows[2].direction) == (Decimal("100.50"), Decimal("11.17"), "Increase")
    assert rows[3].value == Decimal("1100") and rows[3].change_amount == Decimal("99.50")


def test_freight_spend_excludes_current_partial_and_future_months() -> None:
    points = (_freight_point(2026, 8, "100"), _freight_point(2026, 9, "50"), _freight_point(2026, 10, "70"))
    rows = components.freight_spend_months(points, date(2026, 9, 15))
    assert [r.month for r in rows] == [date(2026, 8, 1)]


def test_freight_spend_excludes_months_truncated_by_filter_dates() -> None:
    from supply_chain_analytics.kpi import AnalyticsFilters

    points = tuple(_freight_point(2026, m, "100") for m in (5, 6, 7, 8))
    filters = AnalyticsFilters(start_date=date(2026, 6, 10), end_date=date(2026, 8, 15))
    rows = components.freight_spend_months(points, date(2026, 9, 15), filters)
    assert [r.month for r in rows] == [date(2026, 7, 1)]
    full = AnalyticsFilters(start_date=date(2026, 6, 1), end_date=date(2026, 8, 31))
    assert [r.month for r in components.freight_spend_months(points, date(2026, 9, 15), full)] == [
        date(2026, 6, 1), date(2026, 7, 1), date(2026, 8, 1)]


def test_freight_spend_change_ignores_previous_month_truncated_by_filter_start() -> None:
    from supply_chain_analytics.kpi import AnalyticsFilters

    points = (_freight_point(2026, 6, "10"), _freight_point(2026, 7, "100"), _freight_point(2026, 8, "100"))
    filters = AnalyticsFilters(start_date=date(2026, 6, 10), end_date=date(2026, 8, 31))
    rows = components.freight_spend_months(points, date(2026, 9, 15), filters)
    assert [r.month for r in rows] == [date(2026, 7, 1), date(2026, 8, 1)]
    assert (rows[0].change_amount, rows[0].change_pct, rows[0].direction) == (None, None, None)
    assert (rows[1].change_amount, rows[1].direction) == (Decimal("0"), "No change")


def test_freight_spend_change_is_not_available_without_usable_previous_month() -> None:
    points = (_freight_point(2026, 3, "0"), _freight_point(2026, 4, "10"),
              _freight_point(2026, 6, "20"), _freight_point(2026, 7, None), _freight_point(2026, 8, "30"))
    rows = {r.month.month: r for r in components.freight_spend_months(points, date(2026, 9, 1), n=5)}
    for month in (4, 6, 8):  # previous zero, missing, None
        assert (rows[month].change_amount, rows[month].change_pct, rows[month].direction) == (None, None, None)
    assert rows[7].value is None and rows[7].change_amount is None
    assert components.freight_spend_months((), date(2026, 9, 1)) == ()


def _spend_rows(*values):
    points = tuple(_freight_point(2026, 4 + i, v) for i, v in enumerate(values))
    return components.freight_spend_months(points, date(2026, 12, 1))


def test_freight_spend_chart_shows_bars_with_rupee_change_labels(monkeypatch) -> None:
    figures, infos = [], []
    monkeypatch.setattr(components.st, "plotly_chart", lambda figure, **kwargs: figures.append((figure, kwargs)))
    monkeypatch.setattr(components.st, "info", lambda message, **kwargs: infos.append(message))
    components.render_freight_spend_chart(_spend_rows("1000", "1100", "990", "1500"))
    figure, kwargs = figures[0]
    bar = figure.data[0]
    assert kwargs["alt"] == "Monthly freight spend, last 4 complete months"
    assert list(bar.x) == ["Apr 2026", "May 2026", "Jun 2026", "Jul 2026"]
    assert list(bar.y) == [1000.0, 1100.0, 990.0, 1500.0]
    assert bar.customdata[0].endswith("Change: n/a")
    assert "₹1,100.00" in bar.customdata[1] and "₹+100.00 (+10.00%) Increase" in bar.customdata[1]
    assert "₹-110.00 (-10.00%) Decrease" in bar.customdata[2]
    assert infos == []


def test_freight_spend_chart_explains_fewer_than_four_months(monkeypatch) -> None:
    infos = []
    monkeypatch.setattr(components.st, "plotly_chart", lambda *a, **k: None)
    monkeypatch.setattr(components.st, "info", lambda message, **kwargs: infos.append(message))
    components.render_freight_spend_chart(_spend_rows("1000", "1100"))
    assert infos == ["Only 2 complete months of freight data available for the selected filters."]
    infos.clear()
    components.render_freight_spend_chart(_spend_rows("1000"))
    assert infos == ["Only 1 complete month of freight data available for the selected filters."]


def test_freight_spend_chart_without_rows_shows_empty_message(monkeypatch) -> None:
    shown, charts = [], []
    monkeypatch.setattr(components, "analytical_empty_message", lambda: "EMPTY")
    monkeypatch.setattr(components, "render_no_data", shown.append)
    monkeypatch.setattr(components.st, "plotly_chart", lambda *a, **k: charts.append(1))
    components.render_freight_spend_chart(())
    assert shown == ["EMPTY"] and charts == []
