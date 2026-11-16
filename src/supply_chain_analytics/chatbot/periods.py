"""Deterministic calendar and rolling period resolution for supply chain analytics.

Implements exact calendar-month arithmetic, quarter calculations, and typed
PeriodSpecification contracts without fixed 30/90/180/365-day approximations.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Callable
from zoneinfo import ZoneInfo


DEFAULT_BUSINESS_TIMEZONE = "Asia/Kolkata"


class PeriodKind(StrEnum):
    TRAILING_30_DAYS = "trailing_30_days"
    TRAILING_3_MONTHS = "trailing_3_months"
    TRAILING_6_MONTHS = "trailing_6_months"
    TRAILING_12_MONTHS = "trailing_12_months"
    THIS_MONTH = "this_month"
    LAST_MONTH = "last_month"
    THIS_QUARTER = "this_quarter"
    LAST_QUARTER = "last_quarter"
    MONTH_OVER_MONTH = "month_over_month"
    QUARTER_OVER_QUARTER = "quarter_over_quarter"
    CUSTOM = "custom"


class PeriodMode(StrEnum):
    ROLLING = "rolling"
    CALENDAR_COMPLETE = "calendar_complete"
    CALENDAR_PARTIAL = "calendar_partial"
    CUSTOM = "custom"


@dataclass(frozen=True, slots=True)
class PeriodSpecification:
    """Immutable typed contract defining evaluated period and baseline boundaries."""

    period_id: str
    period_kind: PeriodKind
    period_mode: PeriodMode
    start_date: date
    end_date: date
    baseline_start_date: date | None
    baseline_end_date: date | None
    current_days: int
    baseline_days: int | None
    is_partial: bool
    anchor_date: date
    timezone_name: str
    label: str
    baseline_label: str | None = None
    limitations: tuple[str, ...] = ()


def get_business_today(
    *,
    clock: Callable[[], date] | None = None,
    business_timezone: str = DEFAULT_BUSINESS_TIMEZONE,
) -> date:
    """Return today's date in the configured business timezone, or delegate to injected test clock."""
    if clock is not None:
        return clock()
    try:
        tz = ZoneInfo(business_timezone)
    except Exception:
        tz = ZoneInfo("UTC")
    return datetime.now(tz).date()


def shift_months(anchor: date, months_delta: int) -> date:
    """Shift anchor date by months_delta calendar months, clamping day at month-end.

    Positive delta shifts into the future; negative delta shifts into the past.
    Handles:
    - Leap years: 2024-03-31 shifted -1 month -> 2024-02-29
    - Non-leap years: 2026-03-31 shifted -1 month -> 2026-02-28
    - 30-day months: 2026-05-31 shifted -1 month -> 2026-04-30
    - Year boundaries: 2026-01-15 shifted -1 month -> 2025-12-15
    """
    total_months = (anchor.year * 12 + (anchor.month - 1)) + months_delta
    new_year = total_months // 12
    new_month = (total_months % 12) + 1
    max_days = calendar.monthrange(new_year, new_month)[1]
    return date(new_year, new_month, min(anchor.day, max_days))


def get_quarter(d: date) -> int:
    """Return 1-based quarter (1, 2, 3, or 4) for a date."""
    return (d.month - 1) // 3 + 1


def quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    """Return (start_date, end_date) inclusive for a specific calendar quarter."""
    if not (1 <= quarter <= 4):
        raise ValueError(f"Quarter must be between 1 and 4, got {quarter}")
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    max_days = calendar.monthrange(year, end_month)[1]
    return date(year, start_month, 1), date(year, end_month, max_days)


def resolve_period_specification(
    relative: str | None = None,
    start: str | date | None = None,
    end: str | date | None = None,
    *,
    clock: Callable[[], date] | None = None,
    business_timezone: str = DEFAULT_BUSINESS_TIMEZONE,
) -> PeriodSpecification:
    """Resolve period boundaries, baseline boundaries, and exposure metadata deterministically."""
    if relative and (start or end):
        raise ValueError("Please choose either explicit dates or a relative month.")

    today = get_business_today(clock=clock, business_timezone=business_timezone)

    if relative is not None:
        rel_clean = relative.strip().casefold()
        if rel_clean == PeriodKind.TRAILING_30_DAYS.value:
            current_start = today - timedelta(days=29)
            current_end = today
            baseline_end = current_start - timedelta(days=1)
            baseline_start = baseline_end - timedelta(days=29)
            return PeriodSpecification(
                period_id=f"trailing_30d_{today.isoformat()}",
                period_kind=PeriodKind.TRAILING_30_DAYS,
                period_mode=PeriodMode.ROLLING,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=30,
                baseline_days=30,
                is_partial=False,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Trailing 30 Days ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Preceding 30 Days ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=(),
            )

        if rel_clean == PeriodKind.TRAILING_3_MONTHS.value:
            current_start = shift_months(today, -3) + timedelta(days=1)
            current_end = today
            baseline_end = shift_months(today, -3)
            baseline_start = shift_months(today, -6) + timedelta(days=1)
            curr_days = (current_end - current_start).days + 1
            base_days = (baseline_end - baseline_start).days + 1
            limits: list[str] = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Trailing 3-month windows have unequal calendar days "
                    f"({curr_days} days vs {base_days} days)."
                )
            return PeriodSpecification(
                period_id=f"trailing_3m_{today.isoformat()}",
                period_kind=PeriodKind.TRAILING_3_MONTHS,
                period_mode=PeriodMode.ROLLING,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=False,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Trailing 3 Months ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Preceding 3 Months ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        if rel_clean == PeriodKind.TRAILING_6_MONTHS.value:
            current_start = shift_months(today, -6) + timedelta(days=1)
            current_end = today
            baseline_end = shift_months(today, -6)
            baseline_start = shift_months(today, -12) + timedelta(days=1)
            curr_days = (current_end - current_start).days + 1
            base_days = (baseline_end - baseline_start).days + 1
            limits = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Trailing 6-month windows have unequal calendar days "
                    f"({curr_days} days vs {base_days} days)."
                )
            return PeriodSpecification(
                period_id=f"trailing_6m_{today.isoformat()}",
                period_kind=PeriodKind.TRAILING_6_MONTHS,
                period_mode=PeriodMode.ROLLING,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=False,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Trailing 6 Months ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Preceding 6 Months ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        if rel_clean == PeriodKind.TRAILING_12_MONTHS.value:
            current_start = shift_months(today, -12) + timedelta(days=1)
            current_end = today
            baseline_end = shift_months(today, -12)
            baseline_start = shift_months(today, -24) + timedelta(days=1)
            curr_days = (current_end - current_start).days + 1
            base_days = (baseline_end - baseline_start).days + 1
            limits = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Trailing 12-month windows have unequal calendar days "
                    f"({curr_days} days vs {base_days} days)."
                )
            return PeriodSpecification(
                period_id=f"trailing_12m_{today.isoformat()}",
                period_kind=PeriodKind.TRAILING_12_MONTHS,
                period_mode=PeriodMode.ROLLING,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=False,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Trailing 12 Months ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Preceding 12 Months ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        if rel_clean in (PeriodKind.THIS_MONTH.value, "month_to_date"):
            current_start = today.replace(day=1)
            current_end = today
            curr_days = today.day
            prior_month_end = current_start - timedelta(days=1)
            prior_month_start = prior_month_end.replace(day=1)
            prior_month_max = prior_month_end.day

            clamped_days = min(curr_days, prior_month_max)
            baseline_start = prior_month_start
            baseline_end = prior_month_start + timedelta(days=clamped_days - 1)
            base_days = clamped_days

            limits = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Baseline period clamped to month boundary "
                    f"({base_days} days vs {curr_days} days). Count/volume metrics will reflect this day-count difference."
                )
            return PeriodSpecification(
                period_id=f"mtd_{today.isoformat()}",
                period_kind=PeriodKind.THIS_MONTH,
                period_mode=PeriodMode.CALENDAR_PARTIAL,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=True,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Month-to-Date ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Prior Month Equivalent ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        if rel_clean in (PeriodKind.LAST_MONTH.value, PeriodKind.MONTH_OVER_MONTH.value):
            first_of_this_month = today.replace(day=1)
            current_end = first_of_this_month - timedelta(days=1)
            current_start = current_end.replace(day=1)
            baseline_end = current_start - timedelta(days=1)
            baseline_start = baseline_end.replace(day=1)

            curr_days = (current_end - current_start).days + 1
            base_days = (baseline_end - baseline_start).days + 1
            limits = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Complete calendar months have unequal day counts "
                    f"({curr_days} days vs {base_days} days). Rates and averages are comparable; totals reflect day-count difference."
                )
            return PeriodSpecification(
                period_id=f"mom_{current_start.year}_{current_start.month:02d}",
                period_kind=PeriodKind.LAST_MONTH if rel_clean == PeriodKind.LAST_MONTH.value else PeriodKind.MONTH_OVER_MONTH,
                period_mode=PeriodMode.CALENDAR_COMPLETE,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=False,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Prior Month ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Baseline Month ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        if rel_clean in (PeriodKind.THIS_QUARTER.value, "quarter_to_date"):
            curr_q = get_quarter(today)
            current_start, _ = quarter_bounds(today.year, curr_q)
            current_end = today
            curr_days = (current_end - current_start).days + 1

            if curr_q == 1:
                base_year, base_q = today.year - 1, 4
            else:
                base_year, base_q = today.year, curr_q - 1
            base_q_start, base_q_end = quarter_bounds(base_year, base_q)
            base_q_total_days = (base_q_end - base_q_start).days + 1

            # Strict policy: Prior-quarter baseline must NEVER extend beyond that quarter.
            # Clamp baseline_end to base_q_end if current elapsed days exceed prior quarter length.
            clamped_days = min(curr_days, base_q_total_days)
            baseline_start = base_q_start
            baseline_end = base_q_start + timedelta(days=clamped_days - 1)
            base_days = clamped_days

            limits = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Baseline period clamped to quarter boundary "
                    f"({base_days} days vs {curr_days} days). Count/volume metrics will reflect this day-count difference."
                )

            return PeriodSpecification(
                period_id=f"qtd_{today.year}_Q{curr_q}",
                period_kind=PeriodKind.THIS_QUARTER,
                period_mode=PeriodMode.CALENDAR_PARTIAL,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=True,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Quarter-to-Date ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Prior Quarter Equivalent ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        if rel_clean in (PeriodKind.LAST_QUARTER.value, PeriodKind.QUARTER_OVER_QUARTER.value):
            curr_q = get_quarter(today)
            if curr_q == 1:
                eval_year, eval_q = today.year - 1, 4
            else:
                eval_year, eval_q = today.year, curr_q - 1
            current_start, current_end = quarter_bounds(eval_year, eval_q)

            if eval_q == 1:
                base_year, base_q = eval_year - 1, 4
            else:
                base_year, base_q = eval_year, eval_q - 1
            baseline_start, baseline_end = quarter_bounds(base_year, base_q)

            curr_days = (current_end - current_start).days + 1
            base_days = (baseline_end - baseline_start).days + 1
            limits = []
            if curr_days != base_days:
                limits.append(
                    f"UNEQUAL_PERIOD_EXPOSURE: Complete calendar quarters have unequal day counts "
                    f"({curr_days} days vs {base_days} days). Rates and averages are comparable; totals reflect day-count difference."
                )

            return PeriodSpecification(
                period_id=f"qoq_{eval_year}_Q{eval_q}",
                period_kind=PeriodKind.LAST_QUARTER if rel_clean == PeriodKind.LAST_QUARTER.value else PeriodKind.QUARTER_OVER_QUARTER,
                period_mode=PeriodMode.CALENDAR_COMPLETE,
                start_date=current_start,
                end_date=current_end,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                current_days=curr_days,
                baseline_days=base_days,
                is_partial=False,
                anchor_date=today,
                timezone_name=business_timezone,
                label=f"Prior Quarter ({current_start.isoformat()} to {current_end.isoformat()})",
                baseline_label=f"Baseline Quarter ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
                limitations=tuple(limits),
            )

        raise ValueError(f"That relative period is not supported yet: {relative}")

    # Explicit date range handling
    if (start is None) != (end is None):
        raise ValueError("Please provide both start and end dates.")

    if start is None or end is None:
        raise ValueError("Neither relative period nor explicit start/end dates were provided.")

    d_start = date.fromisoformat(start) if isinstance(start, str) else start
    d_end = date.fromisoformat(end) if isinstance(end, str) else end

    if d_start > d_end:
        raise ValueError("The start date must be on or before the end date.")

    curr_days = (d_end - d_start).days + 1
    baseline_end = d_start - timedelta(days=1)
    baseline_start = baseline_end - timedelta(days=curr_days - 1)
    base_days = curr_days

    return PeriodSpecification(
        period_id=f"custom_{d_start.isoformat()}_{d_end.isoformat()}",
        period_kind=PeriodKind.CUSTOM,
        period_mode=PeriodMode.CUSTOM,
        start_date=d_start,
        end_date=d_end,
        baseline_start_date=baseline_start,
        baseline_end_date=baseline_end,
        current_days=curr_days,
        baseline_days=base_days,
        is_partial=False,
        anchor_date=today,
        timezone_name=business_timezone,
        label=f"Custom Period ({d_start.isoformat()} to {d_end.isoformat()})",
        baseline_label=f"Preceding Equal Period ({baseline_start.isoformat()} to {baseline_end.isoformat()})",
        limitations=(),
    )
