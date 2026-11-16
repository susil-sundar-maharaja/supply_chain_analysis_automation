from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pandas as pd
import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.contracts import ETLInput
from supply_chain_analytics.etl.models import ETLResult
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PATH = PROJECT_ROOT / "data/sample/manufacturing_supply_chain_100k.csv"
if not SAMPLE_PATH.exists():
    fallback = Path("/home/susil/Projects/supply_chain_analysis_automation/data/sample/manufacturing_supply_chain_100k.csv")
    if fallback.exists():
        SAMPLE_PATH = fallback


def make_raw_rows(count: int = 3) -> pd.DataFrame:
    source = pd.read_csv(
        SAMPLE_PATH,
        nrows=1,
        dtype="string",
        keep_default_na=False,
        na_filter=False,
    )
    rows = pd.concat([source] * count, ignore_index=True)
    for offset in range(count):
        sequence = 9_000_001 + offset
        rows.loc[offset, "order_id"] = f"ORD{sequence:07d}"
        rows.loc[offset, "order_line_id"] = f"ORD{sequence:07d}-01"
        rows.loc[offset, "production_order_id"] = f"PROD{sequence:07d}"
        rows.loc[offset, "shipment_id"] = f"SHP{sequence:07d}"
    rows = rows.loc[:, CANONICAL_COLUMNS]
    rows.index = pd.Index(range(2, count + 2), name="source_row_number")
    return rows


@pytest.fixture
def raw_rows() -> pd.DataFrame:
    return make_raw_rows()


@pytest.fixture
def raw_factory():
    return make_raw_rows


@pytest.fixture
def fake_repository():
    return FakeETLRepository.for_archive


@pytest.fixture
def etl_settings(tmp_path: Path) -> Settings:
    return Settings(
        input_folder=tmp_path / "inbox",
        archive_folder=tmp_path / "archive",
        rejected_folder=tmp_path / "rejected",
        log_folder=tmp_path / "logs",
        etl_max_quarantine_ratio=0.10,
    )


@dataclass
class FakeETLRepository:
    etl_input: ETLInput
    statuses: list[tuple[str, dict[str, Any]]]
    persisted: ETLResult | None = None

    @classmethod
    def for_archive(
        cls,
        archive_identity: str,
        *,
        status: str = "RECEIVED",
        run_id: UUID | None = None,
    ) -> "FakeETLRepository":
        return cls(
            ETLInput(
                ingestion_run_id=run_id or uuid4(),
                file_id=uuid4(),
                status=status,
                archived_path=archive_identity,
                checksum_sha256="a" * 64,
                file_size_bytes=1,
            ),
            [],
        )

    def load_input(self, ingestion_run_id: UUID) -> ETLInput:
        assert ingestion_run_id == self.etl_input.ingestion_run_id
        return self.etl_input

    def set_status(self, ingestion_run_id: UUID, status: str, **values: Any) -> None:
        assert ingestion_run_id == self.etl_input.ingestion_run_id
        self.statuses.append((status, values))

    def persist_result(self, result: ETLResult) -> None:
        self.persisted = result

