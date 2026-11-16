"""Golden mathematical and causal boundary tests for CHATBOT-M4 Diagnostic Foundation.

Verifies:
1. Exact two-effect rate-change decomposition reconciliation across matched, new, and absent segments.
2. Population shift and changing denominator effects.
3. Average KPI decomposition reconciliation.
4. Additive total / count direct delta reconciliation.
5. Zero denominator and unsupported breakdown handling.
6. Strict causal separation: FACT vs HYPOTHESIS vs RECOMMENDATION.
7. OTIF down + On-Time up does NOT claim proven In-Full causation.
8. Recorded delay_reason tags are treated as hypotheses, not proven causes.
9. Cross-domain order-line grain safety (no row multiplication from 1:N shipments).
10. All 20 canonical KPI diagnostic recipes registered with valid metadata.
11. Preservation of canonical M6 formula definitions and EXPECTED fixtures.
"""
from datetime import date
from decimal import Decimal
import sqlite3
from uuid import UUID
import pytest

from supply_chain_analytics.chatbot.contracts import (
    DataLimitation,
    DecompositionResult,
    DiagnosticFinding,
    EvidenceConfidence,
    FindingLabel,
    SegmentDecomposition,
)
from supply_chain_analytics.chatbot.diagnostic_recipes import (
    DIAGNOSTIC_RECIPES,
    DiagnosticMetricType,
    DiagnosticRecipe,
    MeasurementGrain,
    get_recipe,
)
from supply_chain_analytics.chatbot.diagnostic_engine import (
    decompose_rate_change,
    inspect_otif_components,
    inspect_order_line_cross_domain_overlap,
    inspect_shipment_delay_reasons,
)
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension
from supply_chain_analytics.sqlite_poc_kpi import SPECS
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401 - guarded fixtures
from tests.sqlite_storage.test_processing import context  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_kpi import EXPECTED


# ============================================================================
# 1. 20-KPI RECIPE REGISTRATION & METADATA TESTS
# ============================================================================

def test_all_20_kpi_recipes_registered():
    """Verify all 20 canonical KPIs from META are registered with exact schema alignment."""
    assert len(DIAGNOSTIC_RECIPES) == 20
    assert set(DIAGNOSTIC_RECIPES.keys()) == set(META.keys())

    for kpi_key, (expected_label, expected_unit, expected_basis) in META.items():
        recipe = get_recipe(kpi_key)
        assert recipe.kpi_key == kpi_key
        assert recipe.label == expected_label
        assert recipe.date_basis == expected_basis
        assert len(recipe.valid_dimensions) > 0
        assert recipe.grain in (
            MeasurementGrain.ORDER_LINE,
            MeasurementGrain.PRODUCTION_ORDER,
            MeasurementGrain.INVENTORY_RECORD,
            MeasurementGrain.SHIPMENT,
        )
        assert recipe.metric_type in (
            DiagnosticMetricType.RATIO_PERCENTAGE,
            DiagnosticMetricType.RATIO_SUMS,
            DiagnosticMetricType.AVERAGE,
            DiagnosticMetricType.ADDITIVE_SUM,
        )
        # Verify view matches SPECS
        assert recipe.view_name == SPECS[kpi_key].view


def test_recipe_unknown_key_raises_key_error():
    """Verify get_recipe raises KeyError for unknown KPI keys."""
    with pytest.raises(KeyError, match="No diagnostic recipe registered"):
        get_recipe("unsupported_custom_kpi")


# ============================================================================
# 2. EXACT MATHEMATICAL DECOMPOSITION TESTS
# ============================================================================

def test_ratio_decomposition_matched_equal_denominators():
    """Verify decomposition when denominators are constant (pure intensity effect)."""
    # Current: Total N=110, D=150 -> 73.333333%
    curr = {
        "A": (Decimal("80"), Decimal("100")),
        "B": (Decimal("30"), Decimal("50")),
    }
    # Baseline: Total N=130, D=150 -> 86.666667%
    base = {
        "A": (Decimal("90"), Decimal("100")),
        "B": (Decimal("40"), Decimal("50")),
    }
    res = decompose_rate_change("otif_pct", BreakdownDimension.CUSTOMER, curr, base)

    assert res.is_reconciled is True
    assert res.reconciliation_discrepancy <= Decimal("1e-6")

    # Expected delta: (110/150 - 130/150) * 100 = -20/150 * 100 = -13.33333333333333%
    expected_delta = (Decimal("110") / Decimal("150") - Decimal("130") / Decimal("150")) * Decimal("100")
    assert abs(res.total_change - expected_delta) <= Decimal("1e-6")
    assert abs(res.reconciled_change - expected_delta) <= Decimal("1e-6")

    # When D is identical, denominator effects must be exactly zero
    assert res.sum_denominator_effects == Decimal("0")
    assert abs(res.sum_numerator_effects - expected_delta) <= Decimal("1e-6")


def test_ratio_decomposition_with_population_and_denominator_shifts():
    """Verify exact two-effect decomposition when both numerators and denominators change."""
    # Current: A: 70/100 (70%), B: 50/100 (50%) -> Total 120/200 = 60.0%
    curr = {
        "A": (Decimal("70"), Decimal("100")),
        "B": (Decimal("50"), Decimal("100")),
    }
    # Baseline: A: 80/100 (80%), B: 20/50 (40%) -> Total 100/150 = 66.666667%
    base = {
        "A": (Decimal("80"), Decimal("100")),
        "B": (Decimal("20"), Decimal("50")),
    }
    res = decompose_rate_change("otif_pct", BreakdownDimension.CUSTOMER, curr, base)

    assert res.is_reconciled is True
    assert res.reconciliation_discrepancy <= Decimal("1e-6")

    # Independently calculated expected values:
    # R_curr = 120/200 * 100 = 60.0%
    # R_base = 100/150 * 100 = 66.66666666666667%
    # total_change = -6.66666666666667%
    expected_total_change = Decimal("60.0") - (Decimal("100") / Decimal("150") * Decimal("100"))
    assert abs(res.total_change - expected_total_change) <= Decimal("1e-6")

    # D_curr = 200, D_base = 150. inv_denom_diff = 1/200 - 1/150 = -1/600
    # Num effect A = (70 - 80)/200 * 100 = -5.0
    # Den effect A = 80 * (-1/600) * 100 = -80/6 = -13.33333333333333
    # Num effect B = (50 - 20)/200 * 100 = +15.0
    # Den effect B = 20 * (-1/600) * 100 = -20/6 = -3.33333333333333
    seg_a = next(s for s in res.segments if s.segment_value == "A")
    seg_b = next(s for s in res.segments if s.segment_value == "B")

    assert abs(seg_a.numerator_effect - Decimal("-5.0")) <= Decimal("1e-6")
    assert abs(seg_a.denominator_effect - (Decimal("-80") / Decimal("6"))) <= Decimal("1e-6")
    assert abs(seg_b.numerator_effect - Decimal("15.0")) <= Decimal("1e-6")
    assert abs(seg_b.denominator_effect - (Decimal("-20") / Decimal("6"))) <= Decimal("1e-6")

    # Sum of effects must equal total change
    assert abs(res.reconciled_change - expected_total_change) <= Decimal("1e-6")


def test_segment_appearance_and_disappearance():
    """Verify decomposition handles new segments (appearance) and lost segments (disappearance)."""
    # Current has segment A (matched) and segment C (NEW)
    curr = {
        "A": (Decimal("50"), Decimal("100")),
        "C": (Decimal("30"), Decimal("50")),
    }
    # Baseline has segment A (matched) and segment B (ABSENT in current)
    base = {
        "A": (Decimal("60"), Decimal("100")),
        "B": (Decimal("40"), Decimal("80")),
    }
    res = decompose_rate_change("otif_pct", BreakdownDimension.CUSTOMER, curr, base)

    assert res.is_reconciled is True
    assert res.reconciliation_discrepancy <= Decimal("1e-6")

    status_map = {s.segment_value: s.status for s in res.segments}
    assert status_map["A"] == "MATCHED"
    assert status_map["B"] == "ABSENT_SEGMENT"
    assert status_map["C"] == "NEW_SEGMENT"

    # New segment C has 0 baseline, so its denominator effect is 0
    seg_c = next(s for s in res.segments if s.segment_value == "C")
    assert seg_c.denominator_effect == Decimal("0")
    assert seg_c.numerator_effect == (Decimal("30") / Decimal("150")) * Decimal("100")

    # Absent segment B has 0 current numerator
    seg_b = next(s for s in res.segments if s.segment_value == "B")
    assert seg_b.current_numerator == Decimal("0")
    assert seg_b.current_denominator == Decimal("0")


def test_average_metric_decomposition_reconciliation():
    """Verify Class B average metric (average_transit_time in hours, unscaled)."""
    # Current: Route X: 100 hrs / 10 shipments, Route Y: 150 hrs / 10 shipments -> Total 250/20 = 12.5 hrs
    curr = {
        "X": (Decimal("100"), Decimal("10")),
        "Y": (Decimal("150"), Decimal("10")),
    }
    # Baseline: Route X: 90 hrs / 10 shipments, Route Y: 110 hrs / 10 shipments -> Total 200/20 = 10.0 hrs
    base = {
        "X": (Decimal("90"), Decimal("10")),
        "Y": (Decimal("110"), Decimal("10")),
    }
    res = decompose_rate_change("average_transit_time", BreakdownDimension.CARRIER, curr, base)

    assert res.is_reconciled is True
    assert res.reconciliation_discrepancy <= Decimal("1e-6")
    assert res.total_change == Decimal("2.5")
    assert res.reconciled_change == Decimal("2.5")


def test_additive_sum_decomposition_reconciliation():
    """Verify Class A additive sum metric (downtime_total in minutes)."""
    curr = {
        "Plant1": (Decimal("120"), None),
        "Plant2": (Decimal("80"), None),
        "Plant3": (Decimal("45"), None),  # New
    }
    base = {
        "Plant1": (Decimal("100"), None),
        "Plant2": (Decimal("90"), None),
    }
    res = decompose_rate_change("downtime_total", BreakdownDimension.PLANT, curr, base)

    assert res.is_reconciled is True
    # Curr = 245, Base = 190, Delta = +55
    assert res.total_change == Decimal("55")
    assert res.reconciled_change == Decimal("55")
    assert res.sum_denominator_effects == Decimal("0")


def test_zero_denominator_abstention():
    """Verify zero denominator in current or baseline returns ZERO_DENOMINATOR limitation."""
    curr = {"A": (Decimal("0"), Decimal("0"))}
    base = {"A": (Decimal("50"), Decimal("100"))}

    res = decompose_rate_change("otif_pct", BreakdownDimension.CUSTOMER, curr, base)

    assert res.is_reconciled is False
    assert len(res.limitations) == 1
    assert res.limitations[0].code == "ZERO_DENOMINATOR"
    assert res.total_change is None


def test_unsupported_breakdown_abstention():
    """Verify requesting an unsupported dimension produces UNSUPPORTED_BREAKDOWN limitation."""
    curr = {"CR1": (Decimal("80"), Decimal("100"))}
    base = {"CR1": (Decimal("85"), Decimal("100"))}

    # CARRIER is not a valid breakdown dimension for otif_pct in canonical M6
    res = decompose_rate_change("otif_pct", BreakdownDimension.CARRIER, curr, base)

    assert res.is_reconciled is False
    assert len(res.limitations) == 1
    assert res.limitations[0].code == "UNSUPPORTED_BREAKDOWN"


# ============================================================================
# 3. STRICT CAUSAL BOUNDARY TESTS
# ============================================================================

def test_otif_down_ontime_up_does_not_claim_in_full_cause():
    """Verify OTIF down with On-Time up produces FACT observations and HYPOTHESIS, not proven cause."""
    findings = inspect_otif_components(
        otif_current=Decimal("82.0"),
        otif_baseline=Decimal("90.0"),
        on_time_current=Decimal("94.0"),
        on_time_baseline=Decimal("91.0"),
        in_full_current=Decimal("85.0"),
        in_full_baseline=Decimal("98.0"),
        eligible_lines=150,
    )

    labels = [f.label for f in findings]
    assert FindingLabel.FACT in labels
    assert FindingLabel.HYPOTHESIS in labels

    # Confirm facts
    fact_summaries = [f.summary for f in findings if f.label == FindingLabel.FACT]
    assert any("OTIF decreased by 8.00 percentage points" in s for s in fact_summaries)
    assert any("On-Time Delivery increased by 3.00 percentage points" in s for s in fact_summaries)
    assert any("In-Full Delivery decreased by 13.00 percentage points" in s for s in fact_summaries)

    # Confirm hypothesis is strictly labeled as hypothesis and disclaims sole causation
    hypo_summaries = [f.summary for f in findings if f.label == FindingLabel.HYPOTHESIS]
    assert len(hypo_summaries) == 1
    assert "potential contributing factor" in hypo_summaries[0]
    assert "order-line level overlap must be verified rather than assumed as sole causation" in hypo_summaries[0]


def test_delay_reason_labeled_as_hypothesis(permanent_db):
    """Verify shipment delay_reason tags are treated as operator tags (FACT) and unverified causality (HYPOTHESIS)."""
    store, _ = permanent_db
    with store.transaction(write=True) as db:
        db.execute("UPDATE shipments SET delay_reason='Road Traffic Congestion' WHERE shipment_id='SH1'")
    with store.transaction(write=False) as db:
        findings = inspect_shipment_delay_reasons(db, ["L1"])

    assert len(findings) == 2
    assert findings[0].label == FindingLabel.FACT
    assert "Road Traffic Congestion" in findings[0].summary
    assert findings[1].label == FindingLabel.HYPOTHESIS
    assert "do not constitute independently audited causal proof" in findings[1].summary


# ============================================================================
# 4. CROSS-DOMAIN GRAIN SAFETY TESTS
# ============================================================================

def test_cross_domain_aggregates_at_order_line_grain_preventing_shipment_multiplication(permanent_db):
    """Verify order line to inventory/production join aggregates to line grain, preventing fan-out."""
    store, _ = permanent_db
    # Seed multiple shipments for line L1
    with store.transaction(write=True) as db:
        db.execute("""INSERT INTO shipments
            (shipment_id,order_line_id,carrier_id,vehicle_id,origin,destination,distance_km,
             pickup_date,promised_delivery_date,actual_delivery_date,shipped_quantity,
             delivered_quantity,damaged_quantity,freight_cost,transit_time_hours,ingestion_run_id)
             SELECT 'SH1-SPLIT-B',order_line_id,carrier_id,vehicle_id,origin,destination,distance_km,
                    pickup_date,promised_delivery_date,actual_delivery_date,5,5,0,50,
                    transit_time_hours,ingestion_run_id FROM shipments WHERE shipment_id='SH1'""")
        db.execute("UPDATE inventory_fulfillment SET stockout_flag=1 WHERE order_line_id='L1'")

    with store.transaction(write=False) as db:
        # Check that querying cross domain for L1 evaluates exactly 1 eligible row, not multiplied by 2 shipments
        findings = inspect_order_line_cross_domain_overlap(db, ["L1"])

    stockout_fact = next(f for f in findings if f.label == FindingLabel.FACT and f.metric_name == "stockout_rate_pct")
    assert stockout_fact.eligible_rows == 1
    assert stockout_fact.details["failing_lines"] == 1
    assert stockout_fact.details["stockout_lines"] == 1


# ============================================================================
# 5. CANONICAL M6 KPI PRESERVATION TESTS
# ============================================================================

@pytest.mark.parametrize("key", tuple(EXPECTED))
def test_all_20_canonical_kpis_parity_preserved(permanent_db, key):
    """Verify all 20 canonical M6 KPI calculations match authoritative EXPECTED fixtures unchanged."""
    store, _ = permanent_db
    from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
    service = SQLiteKPIService(store)
    bundle = service.get_executive_kpis(AnalyticsFilters())

    matching = [r for r in bundle.results if r.key == key]
    assert len(matching) == 1
    res = matching[0]

    expected_val, expected_num, expected_den, expected_elig, expected_excl = EXPECTED[key]
    assert res.value == expected_val
    assert res.numerator == expected_num
    assert res.denominator == expected_den
    assert res.eligible_rows == expected_elig
    assert res.excluded_rows == expected_excl
