"""Synthetic M6 evidence and SDK responses for offline M8-B tests."""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from supply_chain_analytics.ai.evidence_core import assemble_evidence
from supply_chain_analytics.kpi.models import AnalyticsFilters, KPIBundle, KPIResult
from supply_chain_analytics.kpi.metadata import META


class FakeM6:
    def _bundle(self, domain, filters, keys):
        return KPIBundle(domain, filters, tuple(KPIResult(
            key, META[key][0], Decimal("12.50"), META[key][1], 25, 200,
            200, 3, 2, filters.start_date, filters.end_date, META[key][2],
            Decimal("10.00"), Decimal("2.50"), Decimal("25.00"),
        ) for key in keys))

    def get_manufacturing_kpis(self, filters):
        return self._bundle("manufacturing", filters, list(META)[3:9])

    def get_inventory_kpis(self, filters):
        return self._bundle("inventory", filters, list(META)[9:12])

    def get_delivery_freight_kpis(self, filters):
        return self._bundle("delivery_freight", filters, list(META)[:3] + list(META)[12:])

    def get_otif_trend(self, filters, interval):
        return ()

    def get_production_trend(self, filters, interval):
        return ()

    def get_stockout_by_warehouse(self, filters):
        return ()

    def get_freight_by_carrier(self, filters):
        return ()


def make_snapshot(run_id=None, filters=AnalyticsFilters()):
    return assemble_evidence(
        run_id or uuid4(), filters, FakeM6(), (),
        captured_at=datetime(2026, 10, 14, tzinfo=timezone.utc),
    )


def finding(**changes):
    value = {
        "title": "Delivery signal", "observation": "The delivery KPI may warrant review",
        "evidence_ids": ["kpi:otif_pct"], "uncertainty": "",
        "suggested_check": "Check the underlying delivery records",
    }
    value.update(changes)
    return value


def insight(**changes):
    value = {
        "executive_summary": finding(), "positive_signals": [], "risks": [],
        "possible_drivers": [], "recommended_checks": [],
        "data_quality_caveats": [],
    }
    value.update(changes)
    return value


def sdk_response(content, *, finish_reason="stop", refusal=None, usage=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            finish_reason=finish_reason,
            message=SimpleNamespace(content=content, refusal=refusal, tool_calls=None),
        )],
        usage=usage,
    )
