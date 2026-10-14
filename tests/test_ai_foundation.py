"""Offline M8-A contract and evidence tests; no provider or database needed."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from importlib import import_module

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint

from supply_chain_analytics.ai.evidence import assemble_evidence, compatible_scopes
from supply_chain_analytics.ai.models import (
    EvidenceContractError, EvidenceItem, EvidenceSnapshot, GenerationContractError,
    GenerationRequestIdentity, InsightFinding, TokenUsage, ValidatedInsight,
    canonical_json,
)
from supply_chain_analytics.kpi.models import (
    AnalyticsFilters, BreakdownDimension, KPIBreakdown, KPIBundle, KPIResult,
    KPITrendPoint, TrendInterval,
)
from supply_chain_analytics.kpi.service import META
from supply_chain_analytics.database import tables


CAPTURED = datetime(2026, 10, 14, tzinfo=timezone.utc)


class FakeM6:
    def __init__(self):
        self.received = []

    def _bundle(self, domain, filters, keys):
        self.received.append((domain, filters))
        results = tuple(KPIResult(
            key=key, label=META[key][0], value=Decimal("12.50"), unit=META[key][1],
            numerator=25, denominator=200, eligible_rows=200, excluded_rows=3,
            date_unscoped_rows=2, period_start=filters.start_date,
            period_end=filters.end_date, date_basis=META[key][2],
            comparison_value=Decimal("10.00"), absolute_change=Decimal("2.50"),
            percentage_change=Decimal("25.00"),
        ) for key in keys)
        return KPIBundle(domain, filters, results)

    def get_manufacturing_kpis(self, filters):
        return self._bundle("manufacturing", filters, list(META)[3:9])

    def get_inventory_kpis(self, filters):
        return self._bundle("inventory", filters, list(META)[9:12])

    def get_delivery_freight_kpis(self, filters):
        return self._bundle("delivery_freight", filters, list(META)[:3] + list(META)[12:])

    def get_otif_trend(self, filters, interval):
        self.received.append(("delivery_freight", filters))
        return (KPITrendPoint("otif_pct", interval, date(2026, 10, 1), Decimal("12.5"), 25, 200, 200, 3),)

    def get_production_trend(self, filters, interval):
        self.received.append(("manufacturing", filters))
        return (KPITrendPoint("production_attainment_pct", interval, date(2026, 10, 1), Decimal("12.5"), 25, 200, 200, 3),)

    def get_stockout_by_warehouse(self, filters):
        self.received.append(("inventory", filters))
        return ()

    def get_freight_by_carrier(self, filters):
        self.received.append(("delivery_freight", filters))
        return ()


def _snapshot(filters=AnalyticsFilters(), service=None, run_id=None, captured=CAPTURED):
    return assemble_evidence(run_id or uuid4(), filters, service or FakeM6(),
                             (("MISSING_FIELD", "WARNING", 2),), captured_at=captured)


def test_evidence_preserves_m6_facts_and_domain_filters():
    filters = AnalyticsFilters(
        start_date=date(2026, 10, 1), end_date=date(2026, 10, 10),
        plant_ids=("plant-secret",), warehouse_ids=("warehouse-secret",),
        carrier_ids=("carrier-secret",), customer_ids=("customer-secret",),
    )
    service = FakeM6()
    snapshot = _snapshot(filters, service)
    assert len([item for item in snapshot.items if item.kind == "kpi"]) == 20
    assert all(actual == compatible_scopes(filters)[domain] for domain, actual in service.received)
    kpi = next(item.as_dict()["facts"] for item in snapshot.items if item.evidence_id == "kpi:otif_pct")
    assert (kpi["value"], kpi["unit"], kpi["date_basis"]) == ("12.50", "percent", "promised_delivery_date")
    assert (kpi["eligible_rows"], kpi["excluded_rows"], kpi["date_unscoped_rows"]) == (200, 3, 2)
    assert (kpi["comparison_value"], kpi["absolute_change"]) == ("10.00", "2.50")
    assert kpi["filter_scope"] == "delivery_freight"
    assert snapshot.as_dict()["filter_scopes"]["delivery_freight"]["plant_ids"] == []
    provider_text = canonical_json(snapshot.provider_dict())
    for secret in ("plant-secret", "warehouse-secret", "carrier-secret", "customer-secret"):
        assert secret not in provider_text
    assert str(snapshot.associated_run_id) not in provider_text
    assert len(snapshot.canonical_bytes) <= 16_384


def test_timestamp_excluded_from_identity_but_retained_in_snapshot():
    run_id = uuid4()
    first = _snapshot(run_id=run_id)
    second = _snapshot(run_id=run_id, captured=CAPTURED + timedelta(seconds=1))
    assert first.evidence_hash == second.evidence_hash
    assert first.as_dict()["captured_at"] != second.as_dict()["captured_at"]
    assert EvidenceSnapshot.from_dict(first.as_dict()) == first
    identity = GenerationRequestIdentity.for_snapshot(first, model_id="test", prompt_version="p1", schema_version="s1")
    assert identity.request_key == GenerationRequestIdentity.for_snapshot(second, model_id="test", prompt_version="p1", schema_version="s1").request_key
    assert identity.request_key != GenerationRequestIdentity.for_snapshot(first, model_id="test2", prompt_version="p1", schema_version="s1").request_key


def test_filter_selection_order_does_not_change_request_identity():
    run_id = uuid4()
    left = _snapshot(AnalyticsFilters(customer_ids=("B", "A")), run_id=run_id)
    right = _snapshot(AnalyticsFilters(customer_ids=("A", "B")), run_id=run_id)
    assert left.filter_hash == right.filter_hash
    assert left.evidence_hash == right.evidence_hash


def test_duplicate_evidence_id_and_size_rejected():
    item = EvidenceItem.from_facts("x", "kpi", {"value": 1})
    fields = dict(associated_run_id=uuid4(), captured_at=CAPTURED,
                  requested_filters_json="{}", filter_scopes_json="{}")
    with pytest.raises(EvidenceContractError, match="unique"):
        EvidenceSnapshot(items=(item, item), **fields)
    with pytest.raises(EvidenceContractError, match="16 KiB"):
        EvidenceSnapshot(items=(EvidenceItem.from_facts("x", "kpi", {"value": "x" * 17_000}),), **fields)


def test_empty_analytical_evidence_rejected():
    class EmptyM6(FakeM6):
        def _bundle(self, domain, filters, keys):
            bundle = super()._bundle(domain, filters, keys)
            return KPIBundle(domain, filters, tuple(
                KPIResult(item.key, item.label, None, item.unit, None, None,
                          0, 0, 0, None, None, item.date_basis) for item in bundle.results
            ))
    with pytest.raises(EvidenceContractError, match="no eligible"):
        _snapshot(service=EmptyM6())


def test_output_validation_and_token_usage():
    snapshot = _snapshot()
    good = ValidatedInsight(InsightFinding("Summary", "Observed KPI", ("kpi:otif_pct",)))
    good.validate_for(snapshot)
    with pytest.raises(GenerationContractError, match="unknown"):
        ValidatedInsight(InsightFinding("Summary", "Unsupported", ("missing",))).validate_for(snapshot)
    with pytest.raises(GenerationContractError, match="uncertainty"):
        ValidatedInsight(good.executive_summary, possible_drivers=(
            InsightFinding("Driver", "Cause", ("kpi:otif_pct",)),
        )).validate_for(snapshot)
    with pytest.raises(GenerationContractError, match="total"):
        TokenUsage(1, 2, 4)


def test_m8_metadata_and_migration_contract():
    migration = import_module("migrations.versions.a91d6e4c2b8f_create_m8_ai_insight_generations")
    assert migration.down_revision == "f6a7b8c9d0e1"
    table = tables.ai_insight_generations
    assert table.fullname == "ops.ai_insight_generations"
    assert len(table.columns) == 20
    assert next(iter(table.c.ingestion_run_id.foreign_keys)).target_fullname == "ops.ingestion_runs.ingestion_run_id"
    assert any({column.name for column in item.columns} == {"request_key", "generation_no"}
               for item in table.constraints if isinstance(item, UniqueConstraint))
    check_names = {item.name for item in table.constraints if isinstance(item, CheckConstraint)}
    assert {"ck_ai_insight_generations_status_valid", "ck_ai_insight_generations_evidence_bounded",
            "ck_ai_insight_generations_outcome_consistent"} <= check_names
    assert {index.name for index in table.indexes} == {
        "ix_ai_insight_generations_pending_request", "ix_ai_insight_generations_run_created_at"
    }
