from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError

from supply_chain_analytics.etl.models import BatchStatus, ETLResult, Reconciliation
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.loading import loader as loader_module
from supply_chain_analytics.loading.loader import DataLoader
from supply_chain_analytics.loading.models import LoadConflictError, LoadContractError, LoadResult


def make_result(*, status: BatchStatus = BatchStatus.READY_FOR_LOADING) -> ETLResult:
    run_id = uuid4()
    frame = pd.DataFrame([{column: pd.NA for column in CANONICAL_COLUMNS}])
    frame.index = pd.Index([2], name="source_row_number")
    reconciliation = Reconciliation(
        source_rows=1,
        accepted_rows=1,
        quarantined_rows=0,
        removed_duplicate_rows=0,
        accepted_source_rows=frozenset({2}),
        quarantined_source_rows=frozenset(),
        removed_duplicate_source_rows=frozenset(),
    )
    return ETLResult(run_id, frame, (), (), reconciliation, {}, status)


class FakeEngine:
    @contextmanager
    def connect(self):
        yield object()

    @contextmanager
    def begin(self):
        yield object()


class FakeRepository:
    def __init__(self, result: ETLResult, status: str = "TRANSFORMING") -> None:
        metrics = result.reconciliation
        self.run = {
            "status": status,
            "source_row_count": metrics.source_rows,
            "accepted_row_count": metrics.accepted_rows,
            "quarantined_row_count": metrics.quarantined_rows,
            "duplicate_row_count": metrics.removed_duplicate_rows,
            "warning_count": metrics.warning_count,
            "error_count": metrics.error_count,
        }
        self.failed: list[tuple[str, str]] = []

    def get_run(self, connection, run_id, *, for_update=False):
        return self.run

    def mark_failed(self, connection, run_id, code, message):
        self.failed.append((code, message))


def success_result(result: ETLResult) -> LoadResult:
    return LoadResult(
        result.ingestion_run_id,
        "ANALYTICS_READY",
        1,
        (),
        0,
        0,
        0,
        0.01,
        True,
        False,
    )


def test_handoff_rejects_non_ready_batch() -> None:
    result = make_result(status=BatchStatus.REJECTED)
    with pytest.raises(LoadContractError) as caught:
        DataLoader(FakeEngine(), FakeRepository(result)).load(result)
    assert caught.value.code == "ETL_RESULT_NOT_READY"


def test_already_loaded_returns_before_mapping(monkeypatch) -> None:
    result = make_result()
    repository = FakeRepository(result, "ANALYTICS_READY")
    monkeypatch.setattr(
        loader_module,
        "map_accepted_dataframe",
        lambda *args: pytest.fail("already-loaded run must not be mapped"),
    )
    loaded = DataLoader(FakeEngine(), repository).load(result)
    assert loaded.already_loaded
    assert loaded.status == "ANALYTICS_READY"


def test_transient_failure_retries_complete_attempt_without_marking_failed(monkeypatch) -> None:
    result = make_result()
    repository = FakeRepository(result)
    loader = DataLoader(FakeEngine(), repository)
    monkeypatch.setattr(loader_module, "map_accepted_dataframe", lambda *args: object())
    attempts = 0

    def load_once(*args):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OperationalError("statement", {}, Exception("temporary"))
        return success_result(result)

    monkeypatch.setattr(loader, "_load_once", load_once)
    loaded = loader.load(result)
    assert loaded.status == "ANALYTICS_READY"
    assert attempts == 3
    assert repository.failed == []


def test_transient_failure_marks_failed_only_after_third_attempt(monkeypatch) -> None:
    result = make_result()
    repository = FakeRepository(result)
    loader = DataLoader(FakeEngine(), repository)
    monkeypatch.setattr(loader_module, "map_accepted_dataframe", lambda *args: object())
    attempts = 0

    def fail(*args):
        nonlocal attempts
        attempts += 1
        raise OperationalError("statement", {}, Exception("temporary"))

    monkeypatch.setattr(loader, "_load_once", fail)
    with pytest.raises(Exception) as caught:
        loader.load(result)
    assert caught.value.code == "DATABASE_RETRY_EXHAUSTED"
    assert attempts == 3
    assert [code for code, _ in repository.failed] == ["DATABASE_RETRY_EXHAUSTED"]


def test_interface_failure_is_retried(monkeypatch) -> None:
    result = make_result()
    repository = FakeRepository(result)
    loader = DataLoader(FakeEngine(), repository)
    monkeypatch.setattr(loader_module, "map_accepted_dataframe", lambda *args: object())
    attempts = 0

    def load_once(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise InterfaceError("statement", {}, Exception("temporary"))
        return success_result(result)

    monkeypatch.setattr(loader, "_load_once", load_once)
    assert loader.load(result).status == "ANALYTICS_READY"
    assert attempts == 2
    assert repository.failed == []


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (LoadConflictError("DATABASE_RECORD_CONFLICT", "conflict"), "DATABASE_RECORD_CONFLICT"),
        (IntegrityError("statement", {}, Exception("integrity")), "DATABASE_INTEGRITY_FAILURE"),
    ],
)
def test_deterministic_failures_are_not_retried(
    monkeypatch, error: Exception, expected_code: str
) -> None:
    result = make_result()
    repository = FakeRepository(result)
    loader = DataLoader(FakeEngine(), repository)
    monkeypatch.setattr(loader_module, "map_accepted_dataframe", lambda *args: object())
    attempts = 0

    def fail(*args):
        nonlocal attempts
        attempts += 1
        raise error

    monkeypatch.setattr(loader, "_load_once", fail)
    with pytest.raises(Exception) as caught:
        loader.load(result)
    assert caught.value.code == expected_code
    assert attempts == 1
    assert [code for code, _ in repository.failed] == [expected_code]


def test_run_count_mismatch_is_rejected() -> None:
    result = make_result()
    repository = FakeRepository(result)
    repository.run["accepted_row_count"] = 2
    with pytest.raises(LoadContractError) as caught:
        DataLoader(FakeEngine(), repository).load(result)
    assert caught.value.code == "INGESTION_RUN_COUNTS_INVALID"


def test_inappropriate_starting_state_is_rejected() -> None:
    result = make_result()
    repository = FakeRepository(result, "FAILED")
    with pytest.raises(LoadContractError) as caught:
        DataLoader(FakeEngine(), repository).load(result)
    assert caught.value.code == "INGESTION_RUN_STATE_INVALID"
