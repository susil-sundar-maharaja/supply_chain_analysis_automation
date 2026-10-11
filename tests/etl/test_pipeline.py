from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.models import BatchStatus, ETLBatchError, ETLTechnicalError
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl import pipeline as pipeline_module

def write_archive(settings, raw, name: str = "input.csv") -> str:
    path = settings.archive_folder / "2026" / "10" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    raw.to_csv(path, index=False)
    return f"archive/2026/10/{name}"


@pytest.mark.parametrize("ratio", [-0.01, 1.01])
def test_quarantine_ratio_setting_rejects_out_of_range(ratio: float) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, etl_max_quarantine_ratio=ratio)


def test_pipeline_handoff_and_state_transitions(etl_settings, raw_factory, fake_repository) -> None:
    identity = write_archive(etl_settings, raw_factory(3))
    repository = fake_repository(identity)
    result = ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert result.batch_status == BatchStatus.READY_FOR_LOADING
    assert result.reconciliation.is_balanced
    assert [status for status, _ in repository.statuses] == ["VALIDATING", "TRANSFORMING"]
    assert repository.persisted is result


def test_non_received_run_is_rejected_before_processing(etl_settings, fake_repository) -> None:
    repository = fake_repository("archive/missing.csv", status="DUPLICATE")
    with pytest.raises(ETLBatchError) as caught:
        ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert caught.value.code == "INGESTION_RUN_NOT_RECEIVED"


def test_structural_error_returns_rejected_result(etl_settings, raw_factory, fake_repository) -> None:
    raw = raw_factory(1).drop(columns=["delay_reason"])
    identity = write_archive(etl_settings, raw)
    repository = fake_repository(identity)
    result = ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert result.batch_status == BatchStatus.REJECTED
    assert repository.persisted is result


@pytest.mark.parametrize(("invalid_rows", "expected"), [(1, BatchStatus.READY_FOR_LOADING), (2, BatchStatus.REJECTED)])
def test_quarantine_ratio_boundary(etl_settings, raw_factory, fake_repository, invalid_rows: int, expected: BatchStatus) -> None:
    raw = raw_factory(10)
    for row in raw.index[:invalid_rows]:
        raw.loc[row, "order_id"] = ""
    identity = write_archive(etl_settings, raw)
    repository = fake_repository(identity)
    result = ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert result.batch_status == expected


def test_missing_archive_marks_failed(etl_settings, fake_repository) -> None:
    repository = fake_repository("archive/2026/10/missing.csv")
    with pytest.raises(ETLTechnicalError):
        ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert repository.statuses[-1][0] == "FAILED"


def test_quarantine_ratio_denominator_excludes_only_exact_duplicates(
    etl_settings, raw_factory, fake_repository
) -> None:
    raw = raw_factory(10)
    raw.loc[3] = raw.loc[2]
    raw.loc[3, "customer_name"] = f"  {raw.loc[2, 'customer_name']}  "
    raw.loc[4, "order_id"] = ""
    identity = write_archive(etl_settings, raw)
    repository = fake_repository(identity)
    result = ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert result.reconciliation.removed_duplicate_rows == 1
    assert result.batch_status == BatchStatus.READY_FOR_LOADING


def test_forced_reconciliation_failure_rejects_batch(
    etl_settings, raw_factory, fake_repository, monkeypatch
) -> None:
    identity = write_archive(etl_settings, raw_factory(2))
    repository = fake_repository(identity)
    original = pipeline_module.evaluate_quality

    def broken_reconciliation(*args, **kwargs):
        outcome = original(*args, **kwargs)
        broken = replace(outcome.reconciliation, accepted_source_rows=frozenset())
        return replace(outcome, reconciliation=broken)

    monkeypatch.setattr(pipeline_module, "evaluate_quality", broken_reconciliation)
    result = ETLPipeline(etl_settings, repository).run(repository.etl_input.ingestion_run_id)
    assert result.batch_status == BatchStatus.REJECTED
    assert any(
        event.rule_code.value == "RECONCILIATION_FAILURE"
        for event in result.dq_events
    )

