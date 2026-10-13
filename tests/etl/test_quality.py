from __future__ import annotations

import pandas as pd
import pytest

from supply_chain_analytics.etl import quality as quality_module
from supply_chain_analytics.etl.models import Action, ReasonCode
from supply_chain_analytics.etl.quality import evaluate_quality
from supply_chain_analytics.etl.schemas import normalize_and_coerce

def run_quality(raw: pd.DataFrame):
    coerced = normalize_and_coerce(raw)
    return evaluate_quality(
        __import__("uuid").uuid4(), raw, coerced.dataframe, coerced.invalid_type_masks
    )


def test_critical_missing_quarantines_but_kpi_missing_does_not(raw_factory) -> None:
    raw = raw_factory(2)
    raw.loc[2, "order_id"] = ""
    raw.loc[3, "freight_cost"] = ""
    outcome = run_quality(raw)
    assert outcome.reconciliation.quarantined_source_rows == frozenset({2})
    assert any(
        event.source_row_number == 3
        and event.rule_code == ReasonCode.KPI_FIELD_MISSING
        for event in outcome.dq_events
    )


def test_master_recovery_is_audited_but_unit_price_is_not_inferred(raw_factory) -> None:
    raw = raw_factory(2)
    raw.loc[2, "customer_name"] = ""
    raw.loc[2, "unit_price"] = ""
    outcome = run_quality(raw)
    assert outcome.accepted_dataframe.at[2, "customer_name"] == raw.at[3, "customer_name"]
    assert pd.isna(outcome.accepted_dataframe.at[2, "unit_price"])
    assert any(
        event.source_row_number == 2
        and event.field_name == "customer_name"
        and event.rule_code == ReasonCode.SAFE_CORRECTION
        for event in outcome.dq_events
    )


def test_ambiguous_master_mapping_quarantines_all_members(raw_factory) -> None:
    raw = raw_factory(2)
    raw.loc[3, "customer_name"] = "Conflicting Customer"
    outcome = run_quality(raw)
    assert outcome.reconciliation.quarantined_source_rows == frozenset({2, 3})


def test_exact_and_canonical_duplicates_are_removed(raw_factory) -> None:
    raw = raw_factory(3)
    raw.loc[3] = raw.loc[2]
    raw.loc[4] = raw.loc[2]
    raw.loc[4, "customer_name"] = f"  {raw.loc[2, 'customer_name']}  "
    outcome = run_quality(raw)
    assert outcome.reconciliation.removed_duplicate_rows == 2
    assert outcome.reconciliation.is_balanced
    assert {event.rule_code for event in outcome.dq_events} >= {
        ReasonCode.EXACT_DUPLICATE,
        ReasonCode.DUPLICATE_BUSINESS_KEY,
    }


def test_conflicting_business_key_quarantines_all_survivors(raw_factory) -> None:
    raw = raw_factory(2)
    raw.loc[3, "order_line_id"] = raw.loc[2, "order_line_id"]
    outcome = run_quality(raw)
    assert outcome.reconciliation.quarantined_source_rows == frozenset({2, 3})


def test_business_invariants_quarantine_and_two_approved_rules_only_warn(raw_factory) -> None:
    raw = raw_factory(4)
    raw.loc[2, "ordered_quantity"] = "0"
    raw.loc[3, "delivered_quantity"] = str(int(raw.loc[3, "shipped_quantity"]) + 1)
    raw.loc[4, "available_stock"] = str(int(raw.loc[4, "available_stock"]) + 1)
    raw.loc[5, "received_quantity"] = str(int(raw.loc[5, "received_quantity"]) + 1)
    raw.loc[5, "available_stock"] = str(int(raw.loc[5, "available_stock"]) + 1)
    raw.loc[5, "closing_stock"] = str(int(raw.loc[5, "closing_stock"]) + 1)
    outcome = run_quality(raw)
    assert outcome.reconciliation.quarantined_source_rows == frozenset({2, 3, 4})
    assert 5 in outcome.reconciliation.accepted_source_rows
    assert any(
        event.source_row_number == 5
        and event.rule_code == ReasonCode.BUSINESS_RULE_VIOLATION
        and event.action == Action.FLAG
        for event in outcome.dq_events
    )


def test_derived_values_correct_with_09_hour_turnaround_and_uncapped_utilization(raw_factory) -> None:
    raw = raw_factory(1)
    raw.loc[2, "order_value"] = "1"
    raw.loc[2, "turnaround_time_hours"] = "1"
    raw.loc[2, "vehicle_capacity_kg"] = "1"
    raw.loc[2, "vehicle_utilization_pct"] = "1"
    original_status = raw.loc[2, "shipment_status"]
    outcome = run_quality(raw)
    accepted = outcome.accepted_dataframe.loc[2]
    assert accepted["order_value"] != 1
    expected_tat = (
        accepted["delivered_timestamp"]
        - (accepted["order_date"] + pd.Timedelta(hours=9))
    ).total_seconds() / 3600
    assert abs(float(accepted["turnaround_time_hours"]) - round(expected_tat, 2)) <= 0.01
    assert accepted["vehicle_utilization_pct"] > 100
    assert accepted["shipment_status"] == original_status
    assert any(
        event.field_name == "vehicle_utilization_pct"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
        for event in outcome.dq_events
    )


@pytest.mark.parametrize("string_storage", ["python", "pyarrow"])
def test_delay_reason_is_preserved_and_flagged(
    raw_factory, string_storage: str
) -> None:
    with pd.option_context("mode.string_storage", string_storage):
        raw = raw_factory(1)
        assert raw["delay_reason"].dtype.storage == string_storage
        raw.loc[2, "actual_delivery_date"] = raw.loc[2, "promised_delivery_date"]
        raw.loc[2, "delay_reason"] = "Carrier delay"
        outcome = run_quality(raw)

    assert outcome.accepted_dataframe.at[2, "delay_reason"] == "Carrier delay"
    assert any(
        event.field_name == "delay_reason"
        and event.rule_code == ReasonCode.DELAY_REASON_INCONSISTENT
        for event in outcome.dq_events
    )


@pytest.mark.parametrize("string_storage", ["python", "pyarrow"])
def test_consistent_delay_reason_is_preserved_without_flag(
    raw_factory, string_storage: str
) -> None:
    with pd.option_context("mode.string_storage", string_storage):
        raw = raw_factory(1)
        assert raw["delay_reason"].dtype.storage == string_storage
        promised = pd.Timestamp(raw.loc[2, "promised_delivery_date"])
        raw.loc[2, "actual_delivery_date"] = str(
            promised + pd.Timedelta(days=1)
        )[:10]
        raw.loc[2, "delay_reason"] = "Carrier delay"
        outcome = run_quality(raw)

    assert outcome.accepted_dataframe.at[2, "delay_reason"] == "Carrier delay"
    assert not any(
        event.field_name == "delay_reason"
        and event.rule_code == ReasonCode.DELAY_REASON_INCONSISTENT
        for event in outcome.dq_events
    )


def test_grouped_iqr_extreme_is_retained_and_flagged(raw_factory) -> None:
    raw = raw_factory(51)
    for offset, row in enumerate(raw.index):
        raw.loc[row, "downtime_minutes"] = str(offset * 5)
    raw.loc[raw.index[-1], "downtime_minutes"] = "10000"
    outcome = run_quality(raw)
    extreme = int(raw.index[-1])
    ordinary = int(raw.index[10])
    assert extreme in outcome.reconciliation.accepted_source_rows
    assert any(
        event.source_row_number == extreme
        and event.field_name == "downtime_minutes"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
        for event in outcome.dq_events
    )
    assert not any(
        event.source_row_number == ordinary
        and event.field_name == "downtime_minutes"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
        for event in outcome.dq_events
    )
    assert outcome.reconciliation.quarantined_rows == 0


def test_iqr_group_of_49_is_ineligible(raw_factory) -> None:
    raw = raw_factory(49)
    for offset, row in enumerate(raw.index):
        raw.loc[row, "downtime_minutes"] = str(offset)
    raw.loc[raw.index[-1], "downtime_minutes"] = "10000"
    outcome = run_quality(raw)
    assert not any(
        event.field_name == "downtime_minutes"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
        for event in outcome.dq_events
    )


def test_zero_iqr_group_is_skipped_without_artificial_variance(raw_factory) -> None:
    raw = raw_factory(50)
    raw.loc[:, "downtime_minutes"] = "10"
    raw.loc[raw.index[-1], "downtime_minutes"] = "10000"
    outcome = run_quality(raw)
    assert not any(
        event.field_name == "downtime_minutes"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
        for event in outcome.dq_events
    )


def test_freight_iqr_uses_vehicle_and_distance_peers(raw_factory) -> None:
    raw = raw_factory(100)
    first_group = raw.index[:50]
    second_group = raw.index[50:]
    for offset, row in enumerate(first_group):
        raw.loc[row, "freight_cost"] = str(100 + offset)
    raw.loc[first_group[-1], "freight_cost"] = "500"
    raw.loc[second_group, "vehicle_id"] = "VEH9001"
    raw.loc[second_group, "vehicle_type"] = "Heavy Truck"
    for offset, row in enumerate(second_group):
        raw.loc[row, "freight_cost"] = str(1000 + offset)
    outcome = run_quality(raw)
    freight_rows = {
        event.source_row_number
        for event in outcome.dq_events
        if event.field_name == "freight_cost"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
    }
    assert int(first_group[-1]) in freight_rows
    assert not freight_rows.intersection(int(row) for row in second_group)


def test_downtime_iqr_is_plant_relative(raw_factory) -> None:
    raw = raw_factory(100)
    first_group = raw.index[:50]
    second_group = raw.index[50:]
    raw.loc[first_group, "plant_id"] = "PLT901"
    raw.loc[second_group, "plant_id"] = "PLT902"
    for offset, row in enumerate(first_group):
        raw.loc[row, "downtime_minutes"] = str(offset)
    raw.loc[first_group[-1], "downtime_minutes"] = "500"
    for offset, row in enumerate(second_group):
        raw.loc[row, "downtime_minutes"] = str(1000 + offset)
    outcome = run_quality(raw)
    downtime_rows = {
        event.source_row_number
        for event in outcome.dq_events
        if event.field_name == "downtime_minutes"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
    }
    assert int(first_group[-1]) in downtime_rows
    assert not downtime_rows.intersection(int(row) for row in second_group)


def test_only_approved_iqr_rules_use_canonical_groups(
    raw_factory, monkeypatch
) -> None:
    raw = raw_factory(2)
    raw.loc[2, "on_time_flag"] = "0"
    raw.loc[3, "on_time_flag"] = "1"
    captured: dict[str, list[pd.Series]] = {}

    def capture(frame, run_id, events, column, groups, **kwargs):
        captured[column] = [group.copy() for group in groups]

    monkeypatch.setattr(quality_module, "_iqr_events", capture)
    run_quality(raw)
    assert set(captured) == {
        "freight_cost",
        "downtime_minutes",
        "ordered_quantity",
        "transit_time_hours",
    }
    assert captured["ordered_quantity"][0].equals(
        normalize_and_coerce(raw).dataframe["product_id"]
    )
    canonical_on_time = (
        normalize_and_coerce(raw).dataframe["actual_delivery_date"]
        <= normalize_and_coerce(raw).dataframe["promised_delivery_date"]
    ).astype("boolean")
    assert captured["transit_time_hours"][1].equals(canonical_on_time)


def test_transit_iqr_separates_on_time_and_late_populations(raw_factory) -> None:
    raw = raw_factory(100)
    on_time_rows = raw.index[:50]
    late_rows = raw.index[50:]
    for offset, row in enumerate(on_time_rows):
        hours = 10 + offset % 10
        raw.loc[row, "pickup_timestamp"] = "2026-01-01 00:00:00"
        raw.loc[row, "delivered_timestamp"] = (
            pd.Timestamp("2026-01-01") + pd.Timedelta(hours=hours)
        ).strftime("%Y-%m-%d %H:%M:%S")
        raw.loc[row, "promised_delivery_date"] = "2026-01-02"
        raw.loc[row, "actual_delivery_date"] = "2026-01-02"
    extreme = int(on_time_rows[-1])
    raw.loc[extreme, "delivered_timestamp"] = "2026-01-02 16:00:00"
    for offset, row in enumerate(late_rows):
        hours = 60 + offset % 10
        raw.loc[row, "pickup_timestamp"] = "2026-01-01 00:00:00"
        raw.loc[row, "delivered_timestamp"] = (
            pd.Timestamp("2026-01-01") + pd.Timedelta(hours=hours)
        ).strftime("%Y-%m-%d %H:%M:%S")
        raw.loc[row, "promised_delivery_date"] = "2026-01-02"
        raw.loc[row, "actual_delivery_date"] = "2026-01-03"
    outcome = run_quality(raw)
    transit_rows = {
        event.source_row_number
        for event in outcome.dq_events
        if event.field_name == "transit_time_hours"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
    }
    assert extreme in transit_rows
    assert not transit_rows.intersection(int(row) for row in late_rows)


def test_utilization_at_or_below_100_has_no_iqr_flag(raw_factory) -> None:
    raw = raw_factory(1)
    shipped = int(raw.loc[2, "shipped_quantity"])
    weight = float(raw.loc[2, "unit_weight_kg"])
    raw.loc[2, "vehicle_capacity_kg"] = str(round(shipped * weight / 0.95, 2))
    outcome = run_quality(raw)
    assert 94.9 <= float(outcome.accepted_dataframe.at[2, "vehicle_utilization_pct"]) <= 95.1
    assert not any(
        event.field_name == "vehicle_utilization_pct"
        and event.rule_code == ReasonCode.OUTLIER_FLAG
        for event in outcome.dq_events
    )


def test_all_deterministic_helpers_are_recomputed(raw_factory) -> None:
    raw = raw_factory(1)
    helper_columns = (
        "order_value", "total_weight_kg", "freight_cost_per_kg",
        "transit_time_hours", "turnaround_time_hours", "delivery_delay_days",
        "vehicle_utilization_pct", "damage_pct", "on_time_flag",
        "in_full_flag", "otif_flag", "stockout_flag",
    )
    for column in helper_columns:
        raw.loc[2, column] = "0"
    outcome = run_quality(raw)
    row = outcome.accepted_dataframe.loc[2]
    assert row["order_value"] == round(row["ordered_quantity"] * row["unit_price"], 2)
    assert row["total_weight_kg"] == round(row["ordered_quantity"] * row["unit_weight_kg"], 2)
    shipped_weight = row["shipped_quantity"] * row["unit_weight_kg"]
    assert row["freight_cost_per_kg"] == round(row["freight_cost"] / shipped_weight, 2)
    assert row["transit_time_hours"] == round(
        (row["delivered_timestamp"] - row["pickup_timestamp"]).total_seconds() / 3600, 2
    )
    assert row["delivery_delay_days"] == max(
        0, (row["actual_delivery_date"] - row["promised_delivery_date"]).days
    )
    assert row["damage_pct"] == round(row["damaged_quantity"] / row["shipped_quantity"] * 100, 2)
    assert row["on_time_flag"] == (row["actual_delivery_date"] <= row["promised_delivery_date"])
    assert row["in_full_flag"] == (row["delivered_quantity"] >= row["ordered_quantity"])
    assert row["otif_flag"] == (row["on_time_flag"] and row["in_full_flag"])
    assert row["stockout_flag"] == (row["available_stock"] < row["ordered_quantity"])


def test_order_id_can_have_multiple_distinct_lines(raw_factory) -> None:
    raw = raw_factory(2)
    raw.loc[3, "order_id"] = raw.loc[2, "order_id"]
    outcome = run_quality(raw)
    assert outcome.reconciliation.quarantined_rows == 0
    assert outcome.reconciliation.removed_duplicate_rows == 0
    assert outcome.reconciliation.accepted_rows == 2


def test_one_quarantine_preserves_raw_row_despite_multiple_events(raw_factory) -> None:
    raw = raw_factory(1)
    raw.loc[2, "order_id"] = ""
    raw.loc[2, "ordered_quantity"] = "0"
    outcome = run_quality(raw)
    assert len(outcome.quarantined_records) == 1
    assert outcome.quarantined_records[0].source_row_number == 2
    assert outcome.quarantined_records[0].raw_record["order_id"] == ""
    assert sum(event.source_row_number == 2 for event in outcome.dq_events) >= 2


@pytest.mark.parametrize("string_storage", ["python", "pyarrow"])
@pytest.mark.parametrize("delivery_is_late", [False, True])
def test_optional_delay_reason_missing_does_not_quarantine(
    raw_factory, string_storage: str, delivery_is_late: bool
) -> None:
    with pd.option_context("mode.string_storage", string_storage):
        raw = raw_factory(1)
        assert raw["delay_reason"].dtype.storage == string_storage
        if delivery_is_late:
            promised = pd.Timestamp(raw.loc[2, "promised_delivery_date"])
            raw.loc[2, "actual_delivery_date"] = str(
                promised + pd.Timedelta(days=1)
            )[:10]
        else:
            raw.loc[2, "actual_delivery_date"] = raw.loc[2, "promised_delivery_date"]
        raw.loc[2, "delay_reason"] = ""
        outcome = run_quality(raw)

    assert outcome.reconciliation.quarantined_rows == 0
    assert not any(
        event.field_name == "delay_reason"
        and event.rule_code == ReasonCode.DELAY_REASON_INCONSISTENT
        for event in outcome.dq_events
    )

