"""Test-only derived KPI precision; source/stored contracts remain exact."""
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal, localcontext

import pytest

from supply_chain_analytics.kpi.models import KPIResult, KPITrendPoint, TrendInterval
from supply_chain_analytics.kpi.service import META
from tests.sqlite_poc.parity import (
    KPI_COMPARISON_QUANTUM, compare_kpis, compare_tables, compare_values,
    kpi_precision_equivalences,
)
from tests.sqlite_poc.test_parity import business_fixture, RUN

# All nine distinct raw value pairs from the reported 127 differences.
PAIRS = (
    ("freight_cost_per_kg", "1.00033333333333333333", "1.000333333333333333333333333"),
    ("freight_cost_per_kg", "1.00041666666666666667", "1.000416666666666666666666667"),
    ("freight_cost_per_kg", "1.00048484848484848485", "1.000484848484848484848484848"),
    ("freight_cost_per_kg", "1.00066666666666666667", "1.000666666666666666666666667"),
    ("average_freight_cost", "30.0145454545454545", "30.01454545454545454545454545"),
    ("production_attainment_pct", "91.66666666666666666700", "91.66666666666666666666666667"),
    ("production_attainment_pct", "95.83333333333333333300", "95.83333333333333333333333333"),
    ("production_attainment_pct", "96.66666666666666666700", "96.66666666666666666666666667"),
    ("production_attainment_pct", "98.48484848484848484800", "98.48484848484848484848484848"),
)


def result(key="average_freight_cost", value="30.0145454545454545"):
    label, unit, basis = META[key]
    return KPIResult(key, label, Decimal(value), unit, Decimal("330.16"), 11,
                     11, 1, 0, date(2026, 1, 1), date(2026, 1, 31), basis)


@pytest.mark.parametrize("key,pg_value,sq_value", PAIRS)
def test_observed_residues_in_headlines_previous_breakdowns_and_trends(key, pg_value, sq_value):
    pg, sq = result(key, pg_value), result(key, sq_value)
    headline_pg = {"scope": {"bundle": {"results": [pg]}, "previous": {"results": [pg]},
                             "breakdowns": {"x": [{"result": pg}]}}}
    headline_sq = {"scope": {"bundle": {"results": [sq]}, "previous": {"results": [sq]},
                             "breakdowns": {"x": [{"result": sq}]}}}
    assert compare_kpis(headline_pg, headline_sq) == ()
    audit = kpi_precision_equivalences(headline_pg, headline_sq)
    assert len(audit) == 3
    assert audit[0].postgresql == Decimal(pg_value) and audit[0].sqlite == Decimal(sq_value)
    with localcontext() as context:
        context.prec = 80
        assert audit[0].delta == Decimal(sq_value) - Decimal(pg_value)
    assert pg.value == Decimal(pg_value)  # Inputs remain unmodified.
    trend_pg = KPITrendPoint(key, TrendInterval.MONTH, date(2026, 1, 1),
                            pg.value, pg.numerator, pg.denominator, 11, 1)
    trend_sq = replace(trend_pg, value=sq.value)
    assert compare_kpis({"trend": [trend_pg]}, {"trend": [trend_sq]}) == ()


@pytest.mark.parametrize("field", ["comparison_value", "absolute_change", "percentage_change"])
def test_calculated_comparison_fields_have_the_same_policy(field):
    pg = replace(result(), **{field: Decimal("1.333333333333333333")})
    sq = replace(pg, **{field: Decimal("1.333333333333333333333333333")})
    assert compare_kpis({"result": pg}, {"result": sq}) == ()
    assert kpi_precision_equivalences({"result": pg}, {"result": sq})[0].column == f"result.{field}"


@pytest.mark.parametrize("key", tuple(META))
def test_genuine_value_errors_fail_for_every_canonical_kpi(key):
    pg = result(key)
    sq = replace(pg, value=pg.value + Decimal("0.000002"))
    differences = compare_kpis({"result": pg}, {"result": sq})
    assert len(differences) == 1
    assert differences[0].postgresql == pg.value and differences[0].sqlite == sq.value
    assert differences[0].delta == Decimal("0.000002")


@pytest.mark.parametrize("field", ["numerator", "denominator", "eligible_rows", "excluded_rows", "date_unscoped_rows"])
def test_even_sub_resolution_component_and_count_changes_fail(field):
    pg = result()
    sq = replace(pg, **{field: Decimal(getattr(pg, field)) + Decimal("0.000000000000001")},
                 value=Decimal("30.01454545454545454545454545"))
    differences = compare_kpis({"result": pg}, {"result": sq})
    assert {item.column for item in differences} == {f"result.{field}", "result.value"}
    assert kpi_precision_equivalences({"result": pg}, {"result": sq}) == ()


@pytest.mark.parametrize("key", ["downtime_total", "reorder_breach_count", "total_freight_cost"])
@pytest.mark.parametrize("field", ["value", "comparison_value", "absolute_change"])
def test_totals_counts_and_their_absolute_changes_are_exact(key, field):
    pg = replace(result(key), **{field: Decimal("30")})
    sq = replace(pg, **{field: Decimal("30.000000000001")})
    assert compare_kpis({"result": pg}, {"result": sq})[0].column == f"result.{field}"


def test_rounding_boundary_is_strict_even_for_an_extremely_small_difference():
    pg = result(value="1.000000499999999999")
    sq = replace(pg, value=Decimal("1.000000500000000001"))
    assert compare_kpis({"result": pg}, {"result": sq})
    assert kpi_precision_equivalences({"result": pg}, {"result": sq}) == ()
    assert KPI_COMPARISON_QUANTUM == Decimal("0.000001")
    # Deterministic half-even ties, not a relative or magnitude-based tolerance.
    assert compare_kpis({"r": result(value="1.0000005")}, {"r": result(value="1.0000004")}) == ()


@pytest.mark.parametrize("first,second", [(None, Decimal(0)), (Decimal(0), Decimal("1E-20")),
                                         (Decimal("-1E-20"), Decimal("1E-20"))])
def test_null_zero_and_sign_behavior_is_not_normalized(first, second):
    pg, sq = replace(result(), value=first), replace(result(), value=second)
    assert compare_kpis({"result": pg}, {"result": sq})


def test_unknown_shapes_and_plain_numeric_fields_remain_exact():
    pg, sq = Decimal("1.333333333333333333"), Decimal("1.333333333333333333333333333")
    assert compare_kpis({"value": pg}, {"value": sq})
    assert compare_values("source", "row", pg, sq)
    assert compare_kpis({"record": {"key": "unknown", "value": pg}},
                        {"record": {"key": "unknown", "value": sq}})
    assert compare_kpis({"record": {"key": {"x": 1}, "value": pg}},
                        {"record": {"key": {"x": 1}, "value": sq}})


def test_dates_filters_and_lineage_remain_exact():
    pg = result()
    sq = replace(pg, period_end=date(2026, 2, 1), value=Decimal("30.01454545454545454545454545"))
    assert {d.column for d in compare_kpis({"r": pg}, {"r": sq})} == {"r.period_end", "r.value"}
    assert compare_kpis({"filters": {"customer_ids": ["CUS9001"]}},
                        {"filters": {"customer_ids": ["CUS9002"]}})
    first, second = business_fixture(), business_fixture()
    second["order_lines"][0]["unit_price"] += Decimal("0.000000000000001")
    assert any(d.column.endswith("unit_price") for d in compare_tables(first, second, run_ids=(RUN,)))
    second = business_fixture()
    second["orders"][0]["ingestion_run_id"] = "wrong-run"
    assert compare_tables(first, second, run_ids=(RUN,))
    assert compare_values("dq", "event", {"after_value": Decimal("1.25")},
                          {"after_value": Decimal("1.250000000000001")})
    assert compare_values("dates", "row", date(2026, 1, 1), datetime(2026, 1, 1))
