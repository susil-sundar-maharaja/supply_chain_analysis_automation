from __future__ import annotations

from dataclasses import dataclass
from collections import Counter, defaultdict
import os
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import pandas as pd
import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.models import ETLResult, ReasonCode
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLInput


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = PROJECT_ROOT / "data/sample/manufacturing_supply_chain_100k.csv"
MANIFEST = PROJECT_ROOT / "data/sample/manufacturing_supply_chain_100k_issue_manifest.csv"


@dataclass
class ManifestRepository:
    etl_input: ETLInput
    result: ETLResult | None = None

    def load_input(self, ingestion_run_id: UUID) -> ETLInput:
        assert ingestion_run_id == self.etl_input.ingestion_run_id
        return self.etl_input

    def set_status(self, ingestion_run_id: UUID, status: str, **values) -> None:
        assert ingestion_run_id == self.etl_input.ingestion_run_id

    def persist_result(self, result: ETLResult) -> None:
        self.result = result


@pytest.mark.skipif(
    os.getenv("RUN_M4_100K") != "1",
    reason="explicit 100k verification; set RUN_M4_100K=1",
)
def test_production_etl_against_100k_manifest() -> None:
    run_id = uuid4()
    repository = ManifestRepository(
        ETLInput(
            ingestion_run_id=run_id,
            file_id=uuid4(),
            status="RECEIVED",
            archived_path=SAMPLE.name,
            checksum_sha256="a" * 64,
            file_size_bytes=SAMPLE.stat().st_size,
        )
    )
    settings = Settings(
        _env_file=None,
        archive_folder=SAMPLE.parent,
        etl_max_quarantine_ratio=0.10,
    )
    started = perf_counter()
    result = ETLPipeline(settings, repository).run(run_id)
    elapsed = perf_counter() - started
    manifest = pd.read_csv(MANIFEST)
    duplicate_oracle = set(
        manifest.loc[manifest.issue_type == "duplicate_row", "row_number"].astype(int)
    )
    missing_oracle = set(
        manifest.loc[manifest.issue_type == "missing_value", "row_number"].astype(int)
    )
    outlier_oracle = set(
        manifest.loc[manifest.issue_type == "outlier", "row_number"].astype(int)
    )
    event_rows = {
        int(event.source_row_number)
        for event in result.dq_events
        if event.source_row_number is not None
    }
    exact_rows = {
        int(event.source_row_number)
        for event in result.dq_events
        if event.rule_code == ReasonCode.EXACT_DUPLICATE
        and event.source_row_number is not None
    }
    flagged_outliers = {
        int(event.source_row_number)
        for event in result.dq_events
        if event.rule_code == ReasonCode.OUTLIER_FLAG
        and event.source_row_number is not None
    }
    outlier_events = [
        event for event in result.dq_events
        if event.rule_code == ReasonCode.OUTLIER_FLAG
    ]
    outlier_fields = Counter(event.field_name for event in outlier_events)
    flags_by_row: dict[int, int] = defaultdict(int)
    for event in outlier_events:
        if event.source_row_number is not None:
            flags_by_row[int(event.source_row_number)] += 1
    utilization_over_100 = sum(
        event.field_name == "vehicle_utilization_pct"
        and event.message is not None
        and "exceeds 100%" in event.message
        for event in outlier_events
    )
    metrics = result.reconciliation
    print(
        {
            "source": metrics.source_rows,
            "accepted": metrics.accepted_rows,
            "quarantined": metrics.quarantined_rows,
            "duplicates": metrics.removed_duplicate_rows,
            "corrections": metrics.correction_count,
            "warnings": metrics.warning_count,
            "outlier_flags": metrics.outlier_flag_count,
            "unique_outlier_rows": len(flagged_outliers),
            "multi_flag_rows": sum(count > 1 for count in flags_by_row.values()),
            "outliers_by_rule": dict(sorted(outlier_fields.items())),
            "utilization_over_100": utilization_over_100,
            "reconciled": metrics.is_balanced,
            "elapsed_seconds": round(elapsed, 3),
            "stage_timings_seconds": {
                stage: round(seconds, 3)
                for stage, seconds in result.stage_timings_seconds.items()
            },
            "accepted_dataframe_mib": round(
                result.accepted_dataframe.memory_usage(deep=True).sum() / 1024**2, 3
            ),
            "duplicate_manifest_overlap": len(exact_rows & duplicate_oracle),
            "missing_manifest_with_event": len(missing_oracle & event_rows),
            "manifest_outliers_flagged": len(outlier_oracle & flagged_outliers),
            "manifest_outlier_false_negatives": len(outlier_oracle - flagged_outliers),
            "additional_outlier_rows": len(flagged_outliers - outlier_oracle),
        }
    )
    assert metrics.source_rows == 100_000
    assert metrics.is_balanced
    assert metrics.removed_duplicate_rows == len(duplicate_oracle)
    assert len(exact_rows) == len(duplicate_oracle)
    assert missing_oracle <= event_rows
    assert len(outlier_oracle & flagged_outliers) > 0
    assert metrics.outlier_flag_count < 5_000
