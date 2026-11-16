"""Golden tests for calendar and rolling period foundation (CHATBOT-M5 Stage 1).

Verifies:
1. Trailing 30 days: exactly 30 calendar days inclusive
2. Rolling 3, 6, 12 months: exact calendar arithmetic (not 90/180/365 approximations)
3. Month-end clamping across 28/29/30/31-day months
4. February 28 (non-leap) vs February 29 (leap)
5. December -> January year boundary transitions
6. Complete calendar Month-over-Month (MoM)
7. Month-to-date (MTD) partial MoM
8. Complete calendar Quarter-over-Quarter (QoQ)
9. Quarter-to-date (QTD) quarter-length mismatch clamping policy
10. Continuous window alignment (no gaps, no overlaps between baseline and current)
11. Day exposure differences and limitation disclosure
12. Invalid or ambiguous date inputs
13. Timezone-sensitive day resolution (Asia/Kolkata vs UTC)
14. Compatibility with existing resolution.resolve_dates
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import pytest

from supply_chain_analytics.chatbot.periods import (
    DEFAULT_BUSINESS_TIMEZONE,
    PeriodKind,
    PeriodMode,
    PeriodSpecification,
    get_business_today,
    get_quarter,
    quarter_bounds,
    resolve_period_specification,
    shift_months,
)
from supply_chain_analytics.chatbot.resolution import ClarificationNeeded, resolve_dates


# --- 1. shift_months calendar arithmetic ---

def test_shift_months_standard():
    # 2026-10-15 shifted back by 1, 3, 6, 12 months
    anchor = date(2026, 10, 15)
    assert shift_months(anchor, -1) == date(2026, 9, 15)
    assert shift_months(anchor, -3) == date(2026, 7, 15)
    assert shift_months(anchor, -6) == date(2026, 4, 15)
    assert shift_months(anchor, -12) == date(2025, 10, 15)


def test_shift_months_month_end_clamping_non_leap():
    # March 31, 2026 shifted back 1 month -> February 2026 has 28 days
    anchor = date(2026, 3, 31)
    shifted = shift_months(anchor, -1)
    assert shifted == date(2026, 2, 28)

    # May 31, 2026 shifted back 1 month -> April has 30 days
    anchor_may = date(2026, 5, 31)
    assert shift_months(anchor_may, -1) == date(2026, 4, 30)


def test_shift_months_month_end_clamping_leap_year():
    # March 31, 2024 shifted back 1 month -> February 2024 has 29 days (leap year)
    anchor = date(2024, 3, 31)
    shifted = shift_months(anchor, -1)
    assert shifted == date(2024, 2, 29)

    # February 29, 2024 shifted back 12 months -> February 2023 has 28 days
    leap_day = date(2024, 2, 29)
    assert shift_months(leap_day, -12) == date(2023, 2, 28)


def test_shift_months_year_transitions():
    # January 15, 2026 shifted back 1 month -> December 15, 2025
    anchor = date(2026, 1, 15)
    assert shift_months(anchor, -1) == date(2025, 12, 15)

    # January 31, 2026 shifted back 2 months -> November 30, 2025 (Nov has 30 days)
    anchor_jan31 = date(2026, 1, 31)
    assert shift_months(anchor_jan31, -2) == date(2025, 11, 30)

    # Forward shift: December 31, 2025 shifted forward 2 months -> February 28, 2026
    anchor_dec31 = date(2025, 12, 31)
    assert shift_months(anchor_dec31, 2) == date(2026, 2, 28)


# --- 2. Trailing 30 days ---

def test_trailing_30_days_boundaries():
    anchor = date(2026, 10, 30)
    spec = resolve_period_specification(relative="trailing_30_days", clock=lambda: anchor)

    # Current window: [2026-10-01, 2026-10-30] -> exactly 30 days inclusive
    assert spec.start_date == date(2026, 10, 1)
    assert spec.end_date == date(2026, 10, 30)
    assert spec.current_days == 30

    # Baseline window: [2026-09-01, 2026-09-30] -> exactly 30 days inclusive
    assert spec.baseline_start_date == date(2026, 9, 1)
    assert spec.baseline_end_date == date(2026, 9, 30)
    assert spec.baseline_days == 30

    # No gap, no overlap between baseline and current
    assert spec.baseline_end_date + timedelta(days=1) == spec.start_date
    assert spec.period_mode == PeriodMode.ROLLING
    assert spec.is_partial is False
    assert len(spec.limitations) == 0


# --- 3. Rolling 3, 6, 12 months ---

def test_trailing_3_months_not_90_days():
    # Anchor: 2026-10-30
    # shift_months(2026-10-30, -3) = 2026-07-30
    # Current start = 2026-07-31
    # Current end = 2026-10-30
    # Days in [2026-07-31, 2026-10-30]:
    # July 31 (1) + Aug (31) + Sep (30) + Oct 1-30 (30) = 92 days
    anchor = date(2026, 10, 30)
    spec = resolve_period_specification(relative="trailing_3_months", clock=lambda: anchor)

    assert spec.start_date == date(2026, 7, 31)
    assert spec.end_date == date(2026, 10, 30)
    assert spec.current_days == 92  # Explicitly verified != 90 days!

    # Baseline:
    # shift_months(2026-10-30, -6) = 2026-04-30
    # Baseline start = 2026-05-01
    # Baseline end = 2026-07-30
    # Days in [2026-05-01, 2026-07-30]:
    # May (31) + Jun (30) + Jul 1-30 (30) = 91 days
    assert spec.baseline_start_date == date(2026, 5, 1)
    assert spec.baseline_end_date == date(2026, 7, 30)
    assert spec.baseline_days == 91

    # Contiguous boundary: July 30 -> July 31
    assert spec.baseline_end_date + timedelta(days=1) == spec.start_date
    assert any("UNEQUAL_PERIOD_EXPOSURE" in lim for lim in spec.limitations)


def test_trailing_6_months_not_180_days():
    anchor = date(2026, 10, 30)
    spec = resolve_period_specification(relative="trailing_6_months", clock=lambda: anchor)

    # shift_months(2026-10-30, -6) = 2026-04-30 -> start: 2026-05-01
    assert spec.start_date == date(2026, 5, 1)
    assert spec.end_date == date(2026, 10, 30)
    # May(31) + Jun(30) + Jul(31) + Aug(31) + Sep(30) + Oct(30) = 183 days
    assert spec.current_days == 183  # Explicitly != 180 days!

    # Baseline: shift_months(2026-10-30, -12) = 2025-10-30 -> start: 2025-10-31
    # Baseline end: 2026-04-30
    assert spec.baseline_start_date == date(2025, 10, 31)
    assert spec.baseline_end_date == date(2026, 4, 30)
    assert spec.baseline_end_date + timedelta(days=1) == spec.start_date


def test_trailing_12_months_not_365_fixed():
    # If a leap day is contained: 2024-06-30 trailing 12 months covers Feb 29, 2024
    anchor = date(2024, 6, 30)
    spec = resolve_period_specification(relative="trailing_12_months", clock=lambda: anchor)

    # shift_months(2024-06-30, -12) = 2023-06-30 -> start: 2023-07-01
    assert spec.start_date == date(2023, 7, 1)
    assert spec.end_date == date(2024, 6, 30)
    # 2023-07-01 to 2024-06-30 is exactly a leap year span = 366 days!
    assert spec.current_days == 366  # Explicitly 366 days!

    # Baseline: 2022-07-01 to 2023-06-30 = 365 days
    assert spec.baseline_start_date == date(2022, 7, 1)
    assert spec.baseline_end_date == date(2023, 6, 30)
    assert spec.baseline_days == 365
    assert spec.baseline_end_date + timedelta(days=1) == spec.start_date


# --- 4. Month-over-Month (Complete vs Partial MTD) ---

def test_complete_calendar_mom():
    # Anchor in October 2026: evaluates complete September 2026 vs August 2026
    anchor = date(2026, 10, 15)
    spec = resolve_period_specification(relative="month_over_month", clock=lambda: anchor)

    assert spec.start_date == date(2026, 9, 1)
    assert spec.end_date == date(2026, 9, 30)
    assert spec.current_days == 30

    assert spec.baseline_start_date == date(2026, 8, 1)
    assert spec.baseline_end_date == date(2026, 8, 31)
    assert spec.baseline_days == 31

    assert spec.period_mode == PeriodMode.CALENDAR_COMPLETE
    assert spec.is_partial is False
    assert any("30 days vs 31 days" in lim for lim in spec.limitations)


def test_month_to_date_mtd_partial():
    # Anchor: October 15, 2026 (day 15)
    anchor = date(2026, 10, 15)
    spec = resolve_period_specification(relative="this_month", clock=lambda: anchor)

    assert spec.start_date == date(2026, 10, 1)
    assert spec.end_date == date(2026, 10, 15)
    assert spec.current_days == 15
    assert spec.is_partial is True

    # Baseline: September 1 to September 15 (15 days)
    assert spec.baseline_start_date == date(2026, 9, 1)
    assert spec.baseline_end_date == date(2026, 9, 15)
    assert spec.baseline_days == 15
    assert len(spec.limitations) == 0


def test_month_to_date_mtd_clamped_boundary():
    # Anchor: March 31, 2026 (day 31). Prior month is February 2026 (28 days).
    anchor = date(2026, 3, 31)
    spec = resolve_period_specification(relative="this_month", clock=lambda: anchor)

    assert spec.start_date == date(2026, 3, 1)
    assert spec.end_date == date(2026, 3, 31)
    assert spec.current_days == 31

    # Baseline clamped to Feb 28 (cannot overflow into March!)
    assert spec.baseline_start_date == date(2026, 2, 1)
    assert spec.baseline_end_date == date(2026, 2, 28)
    assert spec.baseline_days == 28
    assert any("clamped to month boundary" in lim for lim in spec.limitations)


# --- 5. Quarter-over-Quarter and QTD Clamping Policy ---

def test_quarter_bounds_oracle():
    assert quarter_bounds(2026, 1) == (date(2026, 1, 1), date(2026, 3, 31))
    assert quarter_bounds(2026, 2) == (date(2026, 4, 1), date(2026, 6, 30))
    assert quarter_bounds(2026, 3) == (date(2026, 7, 1), date(2026, 9, 30))
    assert quarter_bounds(2026, 4) == (date(2026, 10, 1), date(2026, 12, 31))
    with pytest.raises(ValueError):
        quarter_bounds(2026, 5)


def test_complete_calendar_qoq():
    # Anchor in Q4 (Oct 15, 2026) -> Evaluates Q3 2026 vs Q2 2026
    anchor = date(2026, 10, 15)
    spec = resolve_period_specification(relative="quarter_over_quarter", clock=lambda: anchor)

    # Q3 2026: Jul 1 to Sep 30 (92 days)
    assert spec.start_date == date(2026, 7, 1)
    assert spec.end_date == date(2026, 9, 30)
    assert spec.current_days == 92

    # Q2 2026: Apr 1 to Jun 30 (91 days)
    assert spec.baseline_start_date == date(2026, 4, 1)
    assert spec.baseline_end_date == date(2026, 6, 30)
    assert spec.baseline_days == 91
    assert spec.period_mode == PeriodMode.CALENDAR_COMPLETE
    assert spec.is_partial is False


def test_complete_calendar_qoq_q1_to_q4_transition():
    # Anchor in Q1 (Feb 10, 2026) -> Evaluates Q4 2025 vs Q3 2025
    anchor = date(2026, 2, 10)
    spec = resolve_period_specification(relative="last_quarter", clock=lambda: anchor)

    assert spec.start_date == date(2025, 10, 1)
    assert spec.end_date == date(2025, 12, 31)
    assert spec.baseline_start_date == date(2025, 7, 1)
    assert spec.baseline_end_date == date(2025, 9, 30)


def test_quarter_to_date_qtd_standard():
    # Anchor: May 10, 2026 in Q2 (day 40 of Q2)
    anchor = date(2026, 5, 10)
    spec = resolve_period_specification(relative="this_quarter", clock=lambda: anchor)

    # Q2 starts April 1. April has 30 days + 10 days of May = 40 days
    assert spec.start_date == date(2026, 4, 1)
    assert spec.end_date == date(2026, 5, 10)
    assert spec.current_days == 40
    assert spec.is_partial is True

    # Baseline is Q1 2026 (Jan 1 + 39 days -> Feb 9)
    # Jan has 31 days + 9 days in Feb = 40 days
    assert spec.baseline_start_date == date(2026, 1, 1)
    assert spec.baseline_end_date == date(2026, 2, 9)
    assert spec.baseline_days == 40
    assert len(spec.limitations) == 0


def test_quarter_to_date_qtd_quarter_length_mismatch_clamping_policy():
    """OPERATOR REQUIREMENT 2 VERIFICATION:

    Current Q2 2026 has 91 days (Apr 30 + May 31 + Jun 30 = 91).
    Previous Q1 2026 has 90 days (Jan 31 + Feb 28 + Mar 31 = 90).

    On day 91 of Q2 (2026-06-30), baseline must NEVER extend beyond Q1 (i.e. Never reach April 1).
    Baseline must be clamped strictly to 2026-03-31 with unequal exposure disclosure.
    """
    anchor = date(2026, 6, 30)  # Last day of Q2 2026 (day 91)
    spec = resolve_period_specification(relative="this_quarter", clock=lambda: anchor)

    assert spec.start_date == date(2026, 4, 1)
    assert spec.end_date == date(2026, 6, 30)
    assert spec.current_days == 91

    # Baseline MUST NOT be date(2026, 4, 1)! It MUST be clamped to date(2026, 3, 31)!
    assert spec.baseline_start_date == date(2026, 1, 1)
    assert spec.baseline_end_date == date(2026, 3, 31)
    assert spec.baseline_days == 90
    assert spec.baseline_end_date < spec.start_date

    # Limitation must be recorded
    assert any("clamped to quarter boundary" in lim for lim in spec.limitations)
    assert any("90 days vs 91 days" in lim for lim in spec.limitations)


# --- 6. Custom equal-day period ---

def test_custom_equal_day_comparison():
    spec = resolve_period_specification(start="2026-05-10", end="2026-05-19")
    assert spec.start_date == date(2026, 5, 10)
    assert spec.end_date == date(2026, 5, 19)
    assert spec.current_days == 10

    # Baseline is preceding 10 days: [2026-04-30, 2026-05-09]
    assert spec.baseline_start_date == date(2026, 4, 30)
    assert spec.baseline_end_date == date(2026, 5, 9)
    assert spec.baseline_days == 10
    assert spec.baseline_end_date + timedelta(days=1) == spec.start_date


def test_invalid_date_inputs():
    with pytest.raises(ValueError, match="Please choose either explicit dates or a relative month."):
        resolve_period_specification(relative="trailing_30_days", start="2026-01-01")

    with pytest.raises(ValueError, match="Please provide both start and end dates."):
        resolve_period_specification(start="2026-01-01")

    with pytest.raises(ValueError, match="The start date must be on or before the end date."):
        resolve_period_specification(start="2026-05-20", end="2026-05-10")

    with pytest.raises(ValueError, match="That relative period is not supported yet"):
        resolve_period_specification(relative="invalid_window")


# --- 7. Timezone Policy ---

def test_business_today_timezone_provenance():
    # Test that business timezone Asia/Kolkata is used by default
    today = get_business_today()
    expected = datetime.now(ZoneInfo(DEFAULT_BUSINESS_TIMEZONE)).date()
    assert today == expected

    # Test clock injection overrides timezone
    frozen = date(2025, 12, 25)
    assert get_business_today(clock=lambda: frozen) == frozen


# --- 8. Existing resolve_dates compatibility ---

def test_resolve_dates_m1_m4_compatibility():
    # Existing relative 'last_month'
    start, end = resolve_dates(None, None, "last_month", lambda: date(2026, 11, 6))
    assert start == date(2026, 10, 1)
    assert end == date(2026, 10, 31)

    # Existing relative 'this_month'
    start, end = resolve_dates(None, None, "this_month", lambda: date(2026, 11, 6))
    assert start == date(2026, 11, 1)
    assert end == date(2026, 11, 6)

    # Unsupported period raises ClarificationNeeded
    with pytest.raises(ClarificationNeeded):
        resolve_dates(None, None, "unsupported_period", lambda: date(2026, 11, 6))

    # Explicit dates
    start, end = resolve_dates("2026-04-01", "2026-04-30", None, lambda: date(2026, 11, 6))
    assert start == date(2026, 4, 1)
    assert end == date(2026, 4, 30)

    # Invalid range raises ClarificationNeeded
    with pytest.raises(ClarificationNeeded, match="The start date must be on or before the end date."):
        resolve_dates("2026-04-30", "2026-04-01", None, lambda: date(2026, 11, 6))

    # New M5 trailing periods work through resolve_dates
    start_30d, end_30d = resolve_dates(None, None, "trailing_30_days", lambda: date(2026, 10, 30))
    assert start_30d == date(2026, 10, 1)
    assert end_30d == date(2026, 10, 30)

    start_12m, end_12m = resolve_dates(None, None, "trailing_12_months", lambda: date(2026, 10, 30))
    assert start_12m == date(2025, 10, 31)
    assert end_12m == date(2026, 10, 30)
