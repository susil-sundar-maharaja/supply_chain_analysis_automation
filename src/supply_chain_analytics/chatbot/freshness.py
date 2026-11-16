"""Read-only data freshness inspection across SQLite views and ingestion runs.

Determines metric-specific date boundaries, dataset staleness, incomplete periods,
and ingestion metadata without confusing clock ingestion time with business event dates.
"""
from __future__ import annotations

from datetime import date
import sqlite3
from typing import Mapping

from supply_chain_analytics.chatbot.contracts import (
    DataLimitation,
    FreshnessMetadata,
    MetricFreshness,
)
from supply_chain_analytics.chatbot.periods import PeriodSpecification
from supply_chain_analytics.kpi.metadata import META
from supply_chain_analytics.sqlite_poc_kpi import SPECS


READY_STATUSES = ("ANALYTICS_READY", "AI_PENDING", "COMPLETED")


def inspect_data_freshness(db: sqlite3.Connection) -> FreshnessMetadata:
    """Inspect authoritative views and ingestion runs to build holistic freshness metadata.

    Executes within an existing read-only transaction (PRAGMA query_only=ON).
    """
    # 1. Inspect ingestion runs
    cursor = db.execute(
        "SELECT ingestion_run_id, status, received_at FROM ingestion_runs "
        "ORDER BY received_at DESC, ingestion_run_id DESC LIMIT 1"
    )
    latest_attempt_row = cursor.fetchone()
    cursor.close()

    cursor = db.execute(
        "SELECT ingestion_run_id, completed_at, received_at FROM ingestion_runs "
        "WHERE status IN (?, ?, ?) "
        "ORDER BY received_at DESC, ingestion_run_id DESC LIMIT 1",
        READY_STATUSES,
    )
    latest_success_row = cursor.fetchone()
    cursor.close()

    latest_attempt_id = latest_attempt_row["ingestion_run_id"] if latest_attempt_row else None
    latest_attempt_status = latest_attempt_row["status"] if latest_attempt_row else None
    latest_attempt_received = latest_attempt_row["received_at"] if latest_attempt_row else None

    latest_success_id = latest_success_row["ingestion_run_id"] if latest_success_row else None
    latest_success_completed = latest_success_row["completed_at"] if latest_success_row else None

    is_stale = False
    if latest_attempt_row and latest_success_row:
        success_ts = latest_success_row["completed_at"] or latest_success_row["received_at"] or ""
        attempt_ts = latest_attempt_received or ""
        if latest_attempt_status not in READY_STATUSES and attempt_ts > success_ts:
            is_stale = True

    # 2. Inspect views for metric-specific date bounds
    # Unique (view, date_column) pairs across 20 canonical KPIs
    unique_view_cols = {
        (spec.view, spec.date_column) for spec in SPECS.values()
    }

    view_col_bounds: dict[tuple[str, str], tuple[date | None, date | None, int]] = {}
    for view, date_col in unique_view_cols:
        cursor = db.execute(
            f"SELECT MIN({date_col}) AS min_date, MAX({date_col}) AS max_date, "
            f"COUNT({date_col}) AS valid_count FROM {view}"
        )
        row = cursor.fetchone()
        cursor.close()
        if row and row["min_date"] and row["max_date"] and row["valid_count"] > 0:
            d_min = date.fromisoformat(row["min_date"][:10])
            d_max = date.fromisoformat(row["max_date"][:10])
            count = int(row["valid_count"])
            view_col_bounds[(view, date_col)] = (d_min, d_max, count)
        else:
            view_col_bounds[(view, date_col)] = (None, None, 0)

    # 3. Assemble metric-specific freshness
    metrics_map: dict[str, MetricFreshness] = {}
    all_latest_dates: list[date] = []

    for kpi_key in META:
        spec = SPECS.get(kpi_key)
        if spec is None:
            continue
        d_min, d_max, count = view_col_bounds.get((spec.view, spec.date_column), (None, None, 0))
        if d_max is not None:
            all_latest_dates.append(d_max)

        metrics_map[kpi_key] = MetricFreshness(
            kpi_key=kpi_key,
            date_basis=spec.date_column,
            view_name=spec.view,
            earliest_date=d_min,
            latest_date=d_max,
            total_records=count,
            has_data=bool(count > 0 and d_min is not None and d_max is not None),
        )

    overall_latest_business_date = max(all_latest_dates) if all_latest_dates else None

    warnings: list[str] = []
    if latest_success_row is None:
        warnings.append("NO_INGESTION_DATA: No successful ingestion runs found in SQLite storage.")
    elif is_stale:
        warnings.append(
            "STALE_DATASET: The most recent ingestion run failed or is not ready. "
            "Data reflects the latest successful ingestion."
        )

    return FreshnessMetadata(
        latest_attempt_run_id=latest_attempt_id,
        latest_attempt_status=latest_attempt_status,
        latest_attempt_received_at=latest_attempt_received,
        latest_successful_run_id=latest_success_id,
        latest_successful_completed_at=latest_success_completed,
        is_stale=is_stale,
        latest_business_date=overall_latest_business_date,
        metrics=metrics_map,
        warnings=tuple(warnings),
    )


def evaluate_period_freshness_limitations(
    freshness: FreshnessMetadata,
    kpi_key: str,
    period_spec: PeriodSpecification | None,
    *,
    baseline_eligible_rows: int | None = None,
) -> tuple[DataLimitation, ...]:
    """Generate explicit structured limitations for freshness boundaries and missing data."""
    limitations: list[DataLimitation] = []

    if freshness.is_stale:
        limitations.append(
            DataLimitation(
                code="STALE_DATASET",
                description="Most recent ingestion attempt failed; active analytics reflect prior successful ingestion.",
                impact="Recent operational events may be missing.",
            )
        )

    metric = freshness.metrics.get(kpi_key)
    if metric is None or not metric.has_data or metric.latest_date is None or metric.earliest_date is None:
        limitations.append(
            DataLimitation(
                code="NO_DATA_AVAILABLE",
                description=f"Zero records found in authoritative store for {kpi_key}.",
                impact="Calculated metric value is undefined.",
            )
        )
        return tuple(limitations)

    if period_spec is not None:
        # Check incomplete recent period
        if period_spec.end_date > metric.latest_date:
            limitations.append(
                DataLimitation(
                    code="INCOMPLETE_RECENT_PERIOD",
                    description=(
                        f"Requested window end date {period_spec.end_date.isoformat()} exceeds latest "
                        f"available business date {metric.latest_date.isoformat()} for {kpi_key} ({metric.date_basis})."
                    ),
                    impact="Recent period is incomplete; trailing metrics will have missing days.",
                )
            )

        # Check historical data anchor (evaluating trailing period when dataset is old)
        if period_spec.start_date > metric.latest_date:
            limitations.append(
                DataLimitation(
                    code="HISTORICAL_DATA_ANCHOR",
                    description=(
                        f"Evaluated window ({period_spec.start_date.isoformat()} to {period_spec.end_date.isoformat()}) "
                        f"is entirely after latest recorded date {metric.latest_date.isoformat()}."
                    ),
                    impact="Zero rows match evaluated period.",
                )
            )

        # Check baseline availability
        if period_spec.baseline_end_date is not None:
            if period_spec.baseline_end_date < metric.earliest_date or baseline_eligible_rows == 0:
                limitations.append(
                    DataLimitation(
                        code="NO_BASELINE_DATA",
                        description=(
                            f"Baseline period ({period_spec.baseline_start_date.isoformat() if period_spec.baseline_start_date else 'N/A'} "
                            f"to {period_spec.baseline_end_date.isoformat()}) has zero eligible records."
                        ),
                        impact="Period-over-period comparison is unavailable.",
                    )
                )

        # Check unequal exposure limitations
        for lim in period_spec.limitations:
            limitations.append(
                DataLimitation(
                    code="UNEQUAL_PERIOD_EXPOSURE",
                    description=lim,
                    impact="Volume and count totals reflect day-count differences.",
                )
            )

    return tuple(limitations)
