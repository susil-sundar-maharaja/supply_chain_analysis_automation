"""M5 public loader, state machine, atomic transaction, and bounded retry."""

from __future__ import annotations

import logging
from time import perf_counter
from uuid import UUID

import psycopg
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from supply_chain_analytics.etl.models import BatchStatus, ETLResult
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
from supply_chain_analytics.loading.mapper import map_accepted_dataframe
from supply_chain_analytics.loading.models import LoadContractError, LoadError, LoadResult, LoadTechnicalError, LoadTimings
from supply_chain_analytics.loading.repository import LoadingRepository


LOGGER = logging.getLogger(__name__)
TRANSIENT_DATABASE_ERRORS = (
    OperationalError,
    InterfaceError,
    psycopg.OperationalError,
    psycopg.InterfaceError,
)


class DataLoader:
    """Load one successful M4 result into normalized PostgreSQL tables."""

    def __init__(self, engine: Engine, repository: LoadingRepository | None = None) -> None:
        self.engine = engine
        self.repository = repository or LoadingRepository()

    def load(self, etl_result: ETLResult) -> LoadResult:
        overall_started = perf_counter()
        self._validate_handoff(etl_result)
        with self.engine.connect() as connection:
            run = self.repository.get_run(connection, etl_result.ingestion_run_id)
        self._validate_run(run, etl_result, allow_already_loaded=True)
        if run is not None and run["status"] == "ANALYTICS_READY":
            return self._already_loaded(etl_result, overall_started)

        try:
            mapped = map_accepted_dataframe(etl_result.accepted_dataframe, etl_result.ingestion_run_id)
            result = None
            retrying = Retrying(
                retry=retry_if_exception_type(TRANSIENT_DATABASE_ERRORS),
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=0.1, min=0.1, max=1.0),
                reraise=True,
                before_sleep=lambda state: self._log_retry(
                    state, etl_result.ingestion_run_id
                ),
            )
            for attempt in retrying:
                with attempt:
                    result = self._load_once(etl_result, mapped, overall_started)
            assert result is not None
            return result
        except Exception as exc:
            code, message = self._failure_details(exc)
            self._mark_failed(etl_result.ingestion_run_id, code, message)
            if isinstance(exc, LoadError):
                raise
            if isinstance(exc, (IntegrityError, psycopg.IntegrityError)):
                raise LoadContractError("DATABASE_INTEGRITY_FAILURE", "PostgreSQL rejected the M5 batch") from exc
            if isinstance(exc, TRANSIENT_DATABASE_ERRORS):
                raise LoadTechnicalError("DATABASE_RETRY_EXHAUSTED", "PostgreSQL remained unavailable after bounded M5 retries") from exc
            raise

    def _load_once(self, etl_result: ETLResult, mapped, overall_started: float) -> LoadResult:
        with self.engine.begin() as connection:
            self.repository.acquire_batch_lock(connection)
            run = self.repository.get_run(connection, etl_result.ingestion_run_id, for_update=True)
            self._validate_run(run, etl_result, allow_already_loaded=True)
            if run is not None and run["status"] == "ANALYTICS_READY":
                return self._already_loaded(etl_result, overall_started)
            self.repository.set_run_status(connection, etl_result.ingestion_run_id, "LOADING")
            outcome = self.repository.load(connection, mapped)
            self.repository.set_run_status(connection, etl_result.ingestion_run_id, "ANALYTICS_READY")

        table_results = outcome.table_results
        reconciliation_passed = all(result.is_reconciled for result in table_results)
        if not reconciliation_passed:
            raise LoadContractError("LOAD_RECONCILIATION_FAILED", "M5 table reconciliation failed")
        result = LoadResult(
            ingestion_run_id=etl_result.ingestion_run_id,
            status="ANALYTICS_READY",
            source_accepted_rows=etl_result.reconciliation.accepted_rows,
            table_results=table_results,
            inserted_total=sum(item.inserted for item in table_results),
            updated_total=sum(item.updated for item in table_results),
            existing_total=sum(item.existing for item in table_results),
            elapsed_seconds=perf_counter() - overall_started,
            reconciliation_passed=True,
            already_loaded=False,
            timings=LoadTimings(
                mapping=mapped.mapping_seconds,
                staging=outcome.staging_seconds,
                conflict_validation=outcome.conflict_validation_seconds,
                merge=outcome.merge_seconds,
                reconciliation=outcome.reconciliation_seconds,
            ),
        )
        self._log_result(result)
        return result

    @staticmethod
    def _validate_handoff(result: ETLResult) -> None:
        if result.batch_status != BatchStatus.READY_FOR_LOADING:
            raise LoadContractError("ETL_RESULT_NOT_READY", "M5 requires READY_FOR_LOADING")
        if not result.reconciliation.is_balanced:
            raise LoadContractError("ETL_RECONCILIATION_INVALID", "M5 requires balanced M4 reconciliation")
        if len(result.accepted_dataframe) != result.reconciliation.accepted_rows:
            raise LoadContractError("ETL_ACCEPTED_COUNT_MISMATCH", "M4 accepted row count does not match its DataFrame")
        if tuple(result.accepted_dataframe.columns) != tuple(CANONICAL_COLUMNS):
            raise LoadContractError("ETL_COLUMNS_INVALID", "M5 requires the exact canonical 69-column order")
        if result.accepted_dataframe.index.name != "source_row_number" or not result.accepted_dataframe.index.is_unique:
            raise LoadContractError("ETL_SOURCE_INDEX_INVALID", "M5 requires a unique source_row_number index")

    @staticmethod
    def _validate_run(run, result: ETLResult, *, allow_already_loaded: bool) -> None:
        if run is None:
            raise LoadContractError("INGESTION_RUN_NOT_FOUND", "M5 ingestion run does not exist")
        allowed = {"TRANSFORMING"}
        if allow_already_loaded:
            allowed.add("ANALYTICS_READY")
        if run["status"] not in allowed:
            raise LoadContractError("INGESTION_RUN_STATE_INVALID", f"M5 requires TRANSFORMING status; found {run['status']}")
        metrics = result.reconciliation
        expected = {
            "source_row_count": metrics.source_rows,
            "accepted_row_count": metrics.accepted_rows,
            "quarantined_row_count": metrics.quarantined_rows,
            "duplicate_row_count": metrics.removed_duplicate_rows,
            "warning_count": metrics.warning_count,
            "error_count": metrics.error_count,
        }
        mismatches = [name for name, value in expected.items() if run[name] != value]
        if mismatches:
            raise LoadContractError("INGESTION_RUN_COUNTS_INVALID", f"M5 run metadata mismatch: {', '.join(mismatches)}")

    @staticmethod
    def _already_loaded(result: ETLResult, started: float) -> LoadResult:
        return LoadResult(
            ingestion_run_id=result.ingestion_run_id,
            status="ANALYTICS_READY",
            source_accepted_rows=result.reconciliation.accepted_rows,
            table_results=(),
            inserted_total=0,
            updated_total=0,
            existing_total=0,
            elapsed_seconds=perf_counter() - started,
            reconciliation_passed=True,
            already_loaded=True,
        )

    def _mark_failed(self, run_id: UUID, code: str, message: str) -> None:
        try:
            with self.engine.begin() as connection:
                self.repository.mark_failed(connection, run_id, code, message)
            LOGGER.error(
                "stage=m5 outcome=failed failure_code=%s",
                code,
                extra={"run_id": str(run_id)},
            )
        except Exception:
            LOGGER.exception("stage=m5_status outcome=failed failure_code=STATUS_PERSIST_FAILED", extra={"run_id": str(run_id)})

    @staticmethod
    def _failure_details(exc: Exception) -> tuple[str, str]:
        if isinstance(exc, LoadError):
            return exc.code, exc.safe_message
        if isinstance(exc, (IntegrityError, psycopg.IntegrityError)):
            return "DATABASE_INTEGRITY_FAILURE", "PostgreSQL rejected the M5 batch"
        if isinstance(exc, TRANSIENT_DATABASE_ERRORS):
            return "DATABASE_RETRY_EXHAUSTED", "PostgreSQL remained unavailable after bounded M5 retries"
        return "M5_UNEXPECTED_FAILURE", "Unexpected technical M5 failure"

    @staticmethod
    def _log_retry(state, run_id: UUID) -> None:
        LOGGER.warning(
            "stage=m5_database outcome=retry retry_attempt=%s",
            state.attempt_number,
            extra={"run_id": str(run_id)},
        )

    @staticmethod
    def _log_result(result: LoadResult) -> None:
        for item in result.table_results:
            LOGGER.info(
                "stage=m5_table outcome=loaded table=%s candidate_rows=%s unique_rows=%s inserted=%s updated=%s existing=%s conflicts=%s",
                item.table_name,
                item.candidate_rows,
                item.unique_rows,
                item.inserted,
                item.updated,
                item.existing,
                item.conflicts,
                extra={"run_id": str(result.ingestion_run_id)},
            )
        LOGGER.info(
            "stage=m5 outcome=success status=%s elapsed_seconds=%.3f",
            result.status,
            result.elapsed_seconds,
            extra={"run_id": str(result.ingestion_run_id)},
        )
