from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from supply_chain_analytics.ai.models import (
    GenerationRequestIdentity, GenerationStatus, InsightFinding,
    PersistedGenerationRecord, SafeErrorCode, TokenUsage, ValidatedInsight,
)
from supply_chain_analytics.ai.service import GenerationOutcome, GenerationResult
from supply_chain_analytics.dashboard import ai_adapter, queries
from supply_chain_analytics.kpi.models import AnalyticsFilters
from tests.ai_generation_support import make_snapshot


APP_PATH = Path(__file__).resolve().parents[2] / "src" / "supply_chain_analytics" / "dashboard" / "app.py"


def _record(filters=AnalyticsFilters(), *, run_id=None, status=GenerationStatus.SUCCEEDED, output=None):
    snapshot = make_snapshot(run_id, filters)
    identity = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="synthetic-test-model", prompt_version="test-prompt", schema_version="test-schema",
    )
    now = datetime(2026, 10, 14, tzinfo=timezone.utc)
    finding = InsightFinding("A delivery signal", "Review the delivery metric", ("kpi:otif_pct",))
    return PersistedGenerationRecord(
        generation_id=uuid4(), identity=identity, generation_no=1, status=status,
        evidence_snapshot=snapshot,
        validated_output=(output or ValidatedInsight(finding)) if status == GenerationStatus.SUCCEEDED else None,
        created_at=now, started_at=now, lease_expires_at=now + timedelta(minutes=2),
        finished_at=now if status != GenerationStatus.PENDING else None,
        token_usage=TokenUsage(10, 5, 15) if status == GenerationStatus.SUCCEEDED else None,
        safe_error_code=None,
    )


@pytest.fixture
def ai_page(dashboard_query_stubs, monkeypatch):
    run_id = uuid4()
    saved = []
    generated = []
    monkeypatch.setattr(ai_adapter, "eligible_run_id", lambda: run_id)
    monkeypatch.setattr(ai_adapter, "read_history", lambda given: tuple(saved))
    monkeypatch.setattr(ai_adapter, "read_generation", lambda generation_id: next(
        (record for record in saved if record.generation_id == generation_id), None))
    monkeypatch.setattr(queries, "get_customer_options", lambda: (("C-1", "Customer One"),))
    monkeypatch.setattr(queries, "get_product_category_options", lambda: ("Category One",))
    monkeypatch.setattr(queries, "get_plant_options", lambda: (("P-1", "Plant One"),))
    monkeypatch.setattr(queries, "get_warehouse_options", lambda: (("W-1", "Warehouse One"),))
    monkeypatch.setattr(queries, "get_carrier_options", lambda: (("CAR-1", "Carrier One"),))

    def fake_generate(given, filters):
        generated.append((given, filters))
        record = _record(filters, run_id=given)
        saved.insert(0, record)
        return GenerationResult(GenerationOutcome.SUCCEEDED, record)

    monkeypatch.setattr(ai_adapter, "generate", fake_generate)
    return {"run_id": run_id, "saved": saved, "generated": generated}


def _open_page():
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    app.switch_page("pages/ai_insights.py").run()
    assert not app.exception
    return app


def _texts(app):
    return " ".join(item.value for item in app.text)


def test_no_run_is_safe_and_does_not_call_generation_or_options(dashboard_query_stubs, monkeypatch):
    monkeypatch.setattr(ai_adapter, "generate", lambda *args: pytest.fail("generation on page load"))
    monkeypatch.setattr(queries, "get_customer_options", lambda: pytest.fail("options queried without run"))
    app = _open_page()
    assert app.title[0].value == "AI Insights"
    assert any("AI analysis of the available aggregate data" in item.value for item in app.info)
    assert any("No ANALYTICS_READY analytical run" in item.value for item in app.info)


def test_saved_success_is_readable_without_generation_and_shows_evidence(ai_page, monkeypatch):
    driver = InsightFinding("Potential driver", "May reflect scheduling", ("kpi:otif_pct",),
                            uncertainty="This is a hypothesis")
    base = _record(output=ValidatedInsight(
        InsightFinding("A delivery signal", "Review the delivery metric", ("kpi:otif_pct",)),
        possible_drivers=(driver,),
    ))
    # Keep the fixture's eligible run associated with the saved snapshot.
    snapshot = make_snapshot(ai_page["run_id"])
    base = replace(base, identity=GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="synthetic-test-model", prompt_version="test-prompt", schema_version="test-schema"),
        evidence_snapshot=snapshot)
    ai_page["saved"].append(base)
    monkeypatch.setattr(ai_adapter, "generate", lambda *args: pytest.fail("saved display generated"))
    app = _open_page()
    assert not ai_page["generated"]
    assert any(item.value == "Saved analytical snapshot" for item in app.subheader)
    assert any(item.value == "Possible Drivers" for item in app.subheader)
    assert not any(item.value == "Risks" for item in app.subheader)
    rendered = _texts(app)
    assert "synthetic-test-model" in rendered and "Token usage: 10 input, 5 output, 15 total" in rendered
    assert "Date basis:" in rendered and "percent" in rendered
    assert "Customers: 0 selected" in rendered
    assert any("hypotheses" in item.value for item in app.caption)


def test_generation_is_click_only_and_propagates_page_local_filters(ai_page):
    app = _open_page()
    assert not ai_page["generated"]
    app.run()
    assert not ai_page["generated"]
    app.multiselect(key="ai_customer_ids").select("C-1")
    app.multiselect(key="ai_plant_ids").select("P-1")
    app.button(key="ai_apply_filters").click().run()
    assert not app.exception
    assert not ai_page["generated"]
    assert app.session_state["filter_context"]["customer_ids"] == ()
    app.button(key="ai_generate").click().run()
    assert not app.exception
    assert len(ai_page["generated"]) == 1
    run_id, filters = ai_page["generated"][0]
    assert run_id == ai_page["run_id"]
    assert filters.customer_ids == ("C-1",) and filters.plant_ids == ("P-1",)
    assert any(item.value == "Saved analytical snapshot" for item in app.subheader)
    app.run()
    assert len(ai_page["generated"]) == 1


def test_different_filters_label_saved_result_historical(ai_page):
    old = _record(filters=AnalyticsFilters(customer_ids=("C-1",)))
    snapshot = make_snapshot(ai_page["run_id"], AnalyticsFilters(customer_ids=("C-1",)))
    old = replace(old, identity=GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="synthetic-test-model", prompt_version="test-prompt", schema_version="test-schema"),
        evidence_snapshot=snapshot)
    ai_page["saved"].append(old)
    app = _open_page()
    assert any(item.value == "Historical insight" for item in app.subheader)
    assert any("different filter selection" in item.value for item in app.warning)
    assert "C-1" not in _texts(app)


@pytest.mark.parametrize("outcome,phrase", [
    (GenerationOutcome.MISSING_KEY, "API key"),
    (GenerationOutcome.NO_EVIDENCE, "No usable analytical evidence"),
    (GenerationOutcome.FILTER_LIMIT_REACHED, "five filtered-variant limit"),
    (GenerationOutcome.PENDING, "pending"),
])
def test_safe_generation_outcomes(ai_page, monkeypatch, outcome, phrase):
    monkeypatch.setattr(ai_adapter, "generate", lambda *args: GenerationResult(outcome))
    app = _open_page()
    app.button(key="ai_generate").click().run()
    assert not app.exception
    messages = " ".join(item.value for item in (*app.info, *app.warning, *app.error))
    assert phrase in messages
    assert "postgresql://" not in messages and "sk_test" not in messages


def test_failed_and_pending_history_is_bounded(ai_page):
    failed = replace(_record(status=GenerationStatus.FAILED), safe_error_code=SafeErrorCode.TIMEOUT)
    ai_page["saved"].extend([failed, *[_record(status=GenerationStatus.PENDING) for _ in range(6)]])
    app = _open_page()
    assert not app.exception
    rendered = _texts(app)
    assert "timed out" in rendered
    assert rendered.count("attempt 1") == 5
