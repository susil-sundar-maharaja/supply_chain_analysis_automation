"""Reusable, design-system-aligned dashboard presentation components."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from typing import Iterable
from uuid import UUID

import plotly.graph_objects as go
import streamlit as st

from supply_chain_analytics.kpi import KPIBreakdown, KPIResult
from supply_chain_analytics.dashboard.state import DOMAIN_FILTER_KEYS, SHARED_FILTER_KEYS


PRIMARY = "#17324D"
SECONDARY = "#3F6B8A"
ACCENT = "#0F766E"
MUTED = "#5B6775"


def format_number(value: Decimal | int | float | None, places: int = 2) -> str:
    if value is None:
        return "—"
    quantum = Decimal(1).scaleb(-places)
    number = Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP)
    return f"{number:,.{places}f}"


def format_timestamp(value: datetime | None) -> str:
    """Label UTC only when a source timestamp actually carries a timezone."""
    if value is None:
        return "Time unavailable"
    if value.tzinfo is None or value.utcoffset() is None:
        return value.strftime("%Y-%m-%d %H:%M (timezone unspecified)")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _hover_number(value: Decimal | int | float | None) -> str:
    if value is None:
        return ""
    text = format(Decimal(str(value)), ",f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _hover_detail(label: str, value: Decimal | int | float | None) -> str:
    return f"<br>{label}: {_hover_number(value)}" if value is not None else ""


NO_ANALYTICAL_DATA = (
    "No analytical data is available yet. Complete an ingestion and loading run, "
    "then refresh the dashboard."
)
NO_FILTER_MATCH = "No data matches the selected filters. Try adjusting or resetting the filters."


def analytical_empty_message() -> str:
    if st.session_state.get("dashboard_has_successful_load") is False:
        return NO_ANALYTICAL_DATA
    context = st.session_state.get("filter_context", {})
    active_keys = (*SHARED_FILTER_KEYS, *DOMAIN_FILTER_KEYS.get(st.session_state.get("dashboard_page_title", ""), ()))
    if st.session_state.get("dashboard_has_successful_load") and any(context.get(key) for key in active_keys):
        return NO_FILTER_MATCH
    return "No analytical results are available for this view."


def format_kpi_value(result: KPIResult, *, has_successful_load: bool | None = None) -> str:
    if has_successful_load is False or (has_successful_load and result.eligible_rows == 0) or result.value is None:
        return "No data"
    places = 2 if result.unit in {"percent", "currency/kg"} else 2
    value = format_number(result.value, places)
    if result.unit == "percent":
        return f"{value}%"
    if result.unit == "currency":
        return f"{value} currency"
    if result.unit == "currency/kg":
        return f"{value} currency/kg"
    if result.unit == "count":
        return format_number(result.value, 0)
    return f"{value} {result.unit}"


def format_comparison(result: KPIResult) -> str | None:
    if result.absolute_change is not None:
        change = format_number(result.absolute_change, 2)
        if result.unit == "percent":
            return f"{change} percentage points"
        return f"{change} {result.unit}"
    if result.percentage_change is not None:
        return f"{format_number(result.percentage_change, 2)}% change"
    return None


def render_page_header(title: str, subtitle: str) -> None:
    st.title(title)
    if subtitle:
        st.caption(subtitle)


def render_kpi_cards(results: Iterable[KPIResult], *, columns: int = 4) -> None:
    items = tuple(results)
    # Two columns leave enough room for long freight values with the sidebar open.
    row_width = min(columns, 2)
    for offset in range(0, len(items), row_width):
        row = st.columns(min(row_width, len(items) - offset), gap="small")
        for column, result in zip(row, items[offset : offset + row_width], strict=False):
            with column:
                with st.container(border=True, height="stretch"):
                    st.caption(result.label)
                    st.subheader(format_kpi_value(result, has_successful_load=st.session_state.get("dashboard_has_successful_load")))
                    delta = format_comparison(result)
                    if delta:
                        st.caption(f"vs. previous period: {delta}")
                    if result.denominator is not None:
                        st.caption(
                            f"{format_number(result.numerator, 2)} / "
                            f"{format_number(result.denominator, 2)} eligible basis"
                        )
                    if result.excluded_rows:
                        st.caption(f"Excluded rows: {result.excluded_rows:,}")


def render_no_data(message: str) -> None:
    st.info(message, icon=":material/info:")


def render_safe_error(message: str) -> None:
    st.error(message, icon=":material/error:")


def safe_fetch(context: str, query, *args):
    try:
        return query(*args)
    except Exception as exc:
        from supply_chain_analytics.dashboard.queries import log_query_failure

        log_query_failure(context, exc)
        render_safe_error(present_query_error(exc))
        return None


def render_kpi_table(results: Iterable[KPIResult]) -> None:
    rows = []
    for result in results:
        rows.append(
            {
                "KPI": result.label,
                "Value": format_kpi_value(result, has_successful_load=st.session_state.get("dashboard_has_successful_load")),
                "Comparison": format_comparison(result) or "—",
                "Numerator": format_number(result.numerator, 2),
                "Denominator": format_number(result.denominator, 2),
                "Eligible": result.eligible_rows,
                "Excluded": result.excluded_rows,
                "Date basis": result.date_basis.replace("_", " "),
            }
        )
    st.dataframe(rows, hide_index=True, width="stretch", height=420)


def render_trend_chart(title: str, points, *, color: str = ACCENT) -> None:
    if not points:
        render_no_data(analytical_empty_message())
        return
    if not any(point.value is not None for point in points):
        render_no_data(analytical_empty_message())
        return
    figure = go.Figure(
        go.Scatter(
            x=[point.period_start for point in points],
            y=[float(point.value) if point.value is not None else None for point in points],
            mode="lines+markers",
            line={"color": color, "width": 2},
            marker={"color": color, "size": 7},
            customdata=[
                f"{point.period_start:%Y-%m-%d}<br>Value: "
                + (f"{format_number(point.value)}%" if point.value is not None else "No data")
                + _hover_detail("Numerator", point.numerator)
                + _hover_detail("Denominator", point.denominator)
                + f"<br>Eligible: {point.eligible_rows:,}<br>Excluded: {point.excluded_rows:,}"
                for point in points
            ],
            hovertemplate="%{customdata}<extra></extra>",
        )
    )
    figure.update_layout(
        title=title,
        xaxis_title="Period start",
        yaxis_title="Percentage (%)",
        margin={"l": 16, "r": 16, "t": 56, "b": 16},
        paper_bgcolor="white",
        plot_bgcolor="white",
        font={"color": PRIMARY, "family": "Segoe UI, sans-serif"},
    )
    figure.update_xaxes(showgrid=False)
    figure.update_yaxes(gridcolor="#D6DCE4")
    st.plotly_chart(figure, width="stretch", alt=title)


@dataclass(frozen=True, slots=True)
class FreightSpendMonth:
    month: date
    value: Decimal | None
    change_amount: Decimal | None
    change_pct: Decimal | None
    direction: str | None


def _month_end(month_start: date) -> date:
    return month_start.replace(day=monthrange(month_start.year, month_start.month)[1])


def _previous_month(month_start: date) -> date:
    return (month_start.replace(day=1) - timedelta(days=1)).replace(day=1)


def freight_spend_months(points, today: date, filters=None, n: int = 4) -> tuple[FreightSpendMonth, ...]:
    """Last ``n`` complete months of freight spend with change vs the previous calendar month."""
    values = {point.period_start: point.value for point in points}
    start = getattr(filters, "start_date", None)
    end = getattr(filters, "end_date", None)
    current_month = today.replace(day=1)
    complete = sorted(
        month for month in values
        if month < current_month
        and (start is None or month >= start)
        and (end is None or _month_end(month) <= end)
    )
    rows = []
    for month in complete[-n:] if n > 0 else ():
        value = values[month]
        previous_month = _previous_month(month)
        previous = values.get(previous_month) if previous_month in complete else None
        amount = pct = direction = None
        if value is not None and previous:
            amount = value - previous
            pct = (amount / previous * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            direction = "Increase" if amount > 0 else "Decrease" if amount < 0 else "No change"
        rows.append(FreightSpendMonth(month, value, amount, pct, direction))
    return tuple(rows)


def _signed(value: Decimal) -> str:
    return ("+" if value > 0 else "") + format_number(value)


def _freight_change_text(row: FreightSpendMonth) -> str:
    if row.change_amount is None or row.change_pct is None:
        return "n/a"
    return f"₹{_signed(row.change_amount)} ({_signed(row.change_pct)}%) {row.direction}"


def render_freight_spend_chart(rows, *, requested: int = 4) -> None:
    rows = tuple(rows)
    if not rows:
        render_no_data(analytical_empty_message())
        return
    figure = go.Figure(
        go.Bar(
            x=[f"{row.month:%b %Y}" for row in rows],
            y=[float(row.value) if row.value is not None else None for row in rows],
            marker_color=ACCENT,
            text=[f"₹{format_number(row.value)}" for row in rows],
            textposition="outside",
            customdata=[
                f"{row.month:%b %Y}<br>Freight cost: ₹{format_number(row.value)}"
                f"<br>Change: {_freight_change_text(row)}"
                for row in rows
            ],
            hovertemplate="%{customdata}<extra></extra>",
        )
    )
    figure.update_layout(
        title="Monthly freight spend",
        xaxis_title="Month",
        yaxis_title="Freight cost (₹)",
        margin={"l": 16, "r": 16, "t": 56, "b": 16},
        paper_bgcolor="white",
        plot_bgcolor="white",
        font={"color": PRIMARY, "family": "Segoe UI, sans-serif"},
    )
    figure.update_xaxes(showgrid=False)
    figure.update_yaxes(gridcolor="#D6DCE4")
    st.plotly_chart(figure, width="stretch", alt="Monthly freight spend, last 4 complete months")
    if len(rows) < requested:
        noun = "month" if len(rows) == 1 else "months"
        st.info(f"Only {len(rows)} complete {noun} of freight data available for the selected filters.")


def _breakdown_display(row: KPIBreakdown) -> dict[str, str]:
    return {
        "Dimension": str(row.dimension_value) if row.dimension_value is not None else "Unknown",
        "Value": format_kpi_value(row.result, has_successful_load=st.session_state.get("dashboard_has_successful_load")),
        "Unit": row.result.unit,
        "Numerator": format_number(row.result.numerator, 2),
        "Denominator": format_number(row.result.denominator, 2),
        "Eligible": f"{row.result.eligible_rows:,}",
        "Excluded": f"{row.result.excluded_rows:,}",
    }


def _breakdown_hover_text(row: KPIBreakdown) -> str:
    dimension = escape(str(row.dimension_value) if row.dimension_value is not None else "Unknown")
    return (
        f"{escape(row.dimension.value.replace('_', ' ').title())}: {dimension}"
        f"<br>{escape(row.result.label)}: {format_kpi_value(row.result, has_successful_load=True)}"
        + _hover_detail("Numerator", row.result.numerator)
        + _hover_detail("Denominator", row.result.denominator)
    )


def render_breakdown(rows: Iterable[KPIBreakdown], *, title: str, chart_alt: str) -> None:
    items = tuple(rows)
    if not items:
        render_no_data(analytical_empty_message())
        return
    ranked = sorted(
        items,
        key=lambda item: (
            item.result.value is not None,
            item.result.value if item.result.value is not None else Decimal("-Infinity"),
        ),
        reverse=True,
    )
    plotted = ranked[:25]
    values = [
        float(item.result.value) if item.result.value is not None else None
        for item in plotted
    ]
    figure = go.Figure(
        go.Bar(
            x=values,
            y=[str(item.dimension_value) for item in plotted],
            orientation="h",
            marker_color=ACCENT,
            customdata=[_breakdown_hover_text(item) for item in plotted],
            hovertemplate="%{customdata}<extra></extra>",
        )
    )
    figure.update_layout(
        title=title,
        xaxis_title=f"Value ({items[0].result.unit})",
        yaxis_title=items[0].dimension.value.replace("_", " ").title(),
        yaxis={"autorange": "reversed"},
        margin={"l": 16, "r": 16, "t": 56, "b": 16},
        paper_bgcolor="white",
        plot_bgcolor="white",
        font={"color": PRIMARY, "family": "Segoe UI, sans-serif"},
    )
    figure.update_xaxes(gridcolor="#D6DCE4", zeroline=True)
    figure.update_yaxes(showgrid=False)
    if len(items) > len(plotted):
        st.caption(f"Chart shows the 25 highest returned values out of {len(items):,} groups.")
    st.plotly_chart(figure, width="stretch", alt=chart_alt)
    st.dataframe(
        [_breakdown_display(item) for item in plotted],
        hide_index=True,
        width="stretch",
        height=min(420, 42 + 35 * len(plotted)),
    )


def render_count_chart(title: str, rows, *, category_key: str, count_key: str, alt: str) -> None:
    if not rows:
        render_no_data("No data was recorded for this view.")
        return
    figure = go.Figure(
        go.Bar(
            x=[str(row[category_key]) for row in rows],
            y=[int(row[count_key]) for row in rows],
            marker_color=SECONDARY,
            hovertemplate="%{x}<br>Records: %{y:,}<extra></extra>",
        )
    )
    figure.update_layout(
        title=title,
        xaxis_title=category_key.replace("_", " ").title(),
        yaxis_title="Records",
        margin={"l": 16, "r": 16, "t": 56, "b": 16},
        paper_bgcolor="white",
        plot_bgcolor="white",
        font={"color": PRIMARY, "family": "Segoe UI, sans-serif"},
    )
    figure.update_yaxes(rangemode="tozero", gridcolor="#D6DCE4")
    figure.update_xaxes(showgrid=False)
    st.plotly_chart(figure, width="stretch", alt=alt)


def render_records(records, *, columns: dict[str, str], height: int = 360) -> None:
    """Render explicitly selected, already bounded/safe query fields."""
    if not records:
        render_no_data("No records match this view.")
        return
    display = []
    for record in records:
        row = {}
        for field, label in columns.items():
            value = record.get(field)
            if isinstance(value, UUID):
                value = str(value)
            elif isinstance(value, datetime):
                value = format_timestamp(value)
            elif isinstance(value, date):
                value = value.isoformat()
            elif value is None:
                value = "—"
            elif isinstance(value, int) and field.endswith("_count"):
                value = f"{value:,}"
            row[label] = value
        display.append(row)
    st.dataframe(display, hide_index=True, width="stretch", height=height)


def present_query_error(exc: Exception) -> str:
    """Map known query failures to safe user-facing text without exception data."""
    import sys
    from supply_chain_analytics.config.settings import MissingDatabaseUrlError
    from supply_chain_analytics.kpi import KPIContractError

    import sqlite3
    from supply_chain_analytics.database.sqlite_storage import SQLiteStorageError
    from supply_chain_analytics.etl.models import ETLTechnicalError
    from supply_chain_analytics.sqlite_ops.configuration import startup_error_message
    if isinstance(exc, (SQLiteStorageError, sqlite3.DatabaseError, ETLTechnicalError)):
        return startup_error_message(exc)
    # An actual legacy connection error already has its defining module loaded.
    # Inspect it without pulling PostgreSQL dependencies into SQLite error UI.
    legacy = sys.modules.get("supply_chain_analytics.database.connection")
    legacy_errors = ((legacy.DatabaseConnectionError, legacy.DatabaseConfigurationError)
                     if legacy is not None else ())
    if isinstance(exc, (*legacy_errors, MissingDatabaseUrlError)):
        return "PostgreSQL is unavailable or not configured. Check the local database settings and try again."
    if isinstance(exc, KPIContractError):
        return "This filter or KPI breakdown is not supported. Choose a supported selection."
    return "Dashboard data could not be loaded. Try refreshing or check the application logs."
